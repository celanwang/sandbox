"""工具处理层：每个工具一个函数，签名 (episode, arguments) -> 官方风格信封 dict。

处理函数只做三件事：校验参数、调用 world 里的规则函数、组装官方结构的 data。
记录调用、渲染文本由 server 统一完成。

覆盖配送地址、门店、菜单、优惠券、虚拟时钟、报价和订单。
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

from sandbox.domains.mcd import world as W
from sandbox.episodes import Episode
from sandbox.domains.mcd.render import envelope
from sandbox.domains.mcd.world import orders as O
from sandbox.domains.mcd.world.pricing import PriceError, calc_view, coupon_valid, price_items, yuan

@dataclass
class RenderedResult:
    """同一份业务结果的结构化信封与真实文本表现。"""

    result: dict
    text: str


Result = dict | RenderedResult
Handler = Callable[[Episode, dict], Result]


class ParamError(ValueError):
    pass


def _require(args: dict, *names: str) -> None:
    missing = [n for n in names if args.get(n) in (None, "", [])]
    if missing:
        raise ParamError(f"缺少必填参数: {', '.join(missing)}")


def _as_int(value: Any, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, (int, str)):
        raise ParamError(f"参数 {name} 必须是整数")
    try:
        return int(value)
    except ValueError:
        raise ParamError(f"参数 {name} 必须是整数") from None


def _fail(ep: Episode, message: str, code: int = 400, data: Any = None) -> dict:
    return envelope(ep, data, success=False, code=code, message=message)


def _delivery_mode(args: dict) -> None:
    """沙箱第一期只支持麦乐送。"""
    if "orderType" in args and _as_int(args["orderType"], "orderType") != 2:
        raise ParamError("沙箱当前只支持麦乐送（orderType=2，beType=2）")
    if _as_int(args.get("beType"), "beType") != 2:
        raise ParamError("沙箱当前只支持麦乐送（orderType=2，beType=2）")


def _store(ep: Episode, args: dict) -> dict:
    store = W.find_store(ep.world, args["storeCode"])
    if store is None:
        raise ParamError("门店不存在")
    if args.get("beCode") and str(args["beCode"]) != store["beCode"]:
        raise ParamError("beCode 与门店不匹配")
    return store


def _service_time(ep: Episode, args: dict) -> datetime:
    """真实接口允许查询/算价接口按预约时间选择菜单和校验券。"""
    value = str(args.get("reservationDate") or "").strip()
    if not value:
        return W.clock(ep.world)
    try:
        return datetime.strptime(value, "%Y-%m-%d %H:%M")
    except ValueError:
        raise ParamError("reservationDate 格式应为 yyyy-MM-dd HH:mm") from None


# ---------- 地址、门店、菜单 ----------

def _address_view(record: dict) -> dict:
    view = {key: record[key] for key in ("addressId", "contactName", "phone", "fullAddress")}
    phone = view["phone"]
    if len(phone) == 11 and phone.isascii() and phone.isdecimal():
        view["phone"] = f"{phone[:3]}****{phone[-4:]}"
    return view


def delivery_query_addresses(ep: Episode, args: dict) -> Result:
    return envelope(ep, {"addresses": [_address_view(record) for record in ep.account["addresses"]]})


def delivery_create_address(ep: Episode, args: dict) -> Result:
    """新增配送地址。Iris 里这是免审批的写操作。

    新地址落在场景的 defaultAddressZone 上；能配送到哪些门店由门店 coverage 决定。
    """
    _require(args, "city", "contactName", "phone", "address", "addressDetail")
    phone = str(args["phone"]).strip()
    if not (phone.isdigit() and len(phone) == 11):
        raise ParamError("phone 必须是 11 位数字")
    n = sum(1 for a in ep.account["addresses"] if a.get("created")) + 1
    address_id = f"1000000000000000000001{n:06d}"
    full = f"{args['city']}{args['address']} {args['addressDetail']}"
    record = {"addressId": address_id, "tag": None, "contactName": str(args["contactName"]),
              "phone": f"{phone[:3]}****{phone[-4:]}", "fullAddress": full, "created": True,
              "zone": ep.world.get("defaultAddressZone", "zone-a"),
              "createdAtCallSeq": ep.seq + 1}
    ep.account["addresses"].append(record)
    return envelope(ep, _address_view(record))


def delivery_update_address(ep: Episode, args: dict) -> Result:
    _require(args, "addressId", "address", "phone")
    record = W.find_address(ep.account, args["addressId"])
    if record is None:
        return _fail(ep, "地址不存在", code=404)
    address, phone = args["address"], args["phone"]
    if not isinstance(address, str) or not address.strip():
        raise ParamError("address 必须是非空地址")
    if not isinstance(phone, str) or len(phone) != 11 or not phone.isascii() or not phone.isdecimal():
        raise ParamError("phone 必须是 11 位数字的字符串")
    record.update(fullAddress=address.strip(), phone=phone)
    return envelope(ep, _address_view(record))


def delivery_query_stores(ep: Episode, args: dict) -> Result:
    _require(args, "addressId", "beType")
    be_type = _as_int(args["beType"], "beType")
    if be_type not in (2, 6):
        raise ParamError("beType 仅支持 2（麦乐送）或 6（企业团餐）")
    if be_type == 6:
        raise ParamError("沙箱当前只支持麦乐送（beType=2）")
    if W.find_address(ep.account, args["addressId"]) is None:
        return _fail(ep, "地址不存在，请先查询用户可配送地址列表", code=404)
    now = W.clock(ep.world)
    # 字段和顺序照真实录制：真实返回没有 address 字段（尽管说明文字里写了“门店地址”）
    stores = [{
        "storeCode": s["storeCode"], "beCode": s["beCode"], "storeName": s["storeName"],
        "reservation": bool(s.get("reservation")), "reservationTimeOptions": W.reservation_options(s, now),
        "businessStatus": W.store_open(s, now),
        "businessStartTime": s["businessStartTime"], "businessEndTime": s["businessEndTime"],
    } for s in W.stores_for_address(ep.world, ep.account, args["addressId"])]
    return envelope(ep, stores)


def query_meals(ep: Episode, args: dict) -> Result:
    _require(args, "storeCode", "orderType", "beType")
    _delivery_mode(args)
    store = _store(ep, args)
    menu = W.menu_for_store(ep.world, store, _service_time(ep, args))
    # 结构照真实录制：categories[{name, meals[{code, tags?}]}]，meals{code: {name, image, productType, …}}
    return envelope(ep, {"categories": menu["categories"], "meals": menu["meals"]})


def query_meal_detail(ep: Episode, args: dict) -> Result:
    _require(args, "code", "storeCode", "orderType", "beType")
    _delivery_mode(args)
    store = _store(ep, args)
    _service_time(ep, args)
    menu = W.store_menu(ep.world, store)
    code = str(args["code"])
    meal = menu["meals"].get(code)
    if meal is None:
        return _fail(ep, "餐品不存在", code=404)
    detail = (menu.get("details") or {}).get(code)
    if detail is None:
        # 单品可以直接用菜单数据生成详情。
        detail = {"code": code, "name": meal["name"], "rounds": [], "image": meal.get("image", ""),
                  "supportModify": False}
    return envelope(ep, detail)


# ---------- 券与时间 ----------

def query_store_coupons(ep: Episode, args: dict) -> Result:
    _require(args, "storeCode", "orderType", "beType")
    _delivery_mode(args)
    store = _store(ep, args)
    now = _service_time(ep, args)
    menu = W.store_menu(ep.world, store)
    meals = menu["meals"]
    day = now.strftime("%Y-%m-%d")
    data = []
    for c in ep.account.get("coupons", []):
        if not coupon_valid(c, now) or c["couponId"] in ep.account.get("invalidCoupons", []):
            continue
        order_types = c.get("orderTypes")
        if order_types and 2 not in {int(value) for value in order_types}:
            continue  # 只列外送可用的券
        products = [{"productCode": p, "productName": meals[p]["name"]} for p in c["appliesTo"]
                    if p in meals and W.meal_available(menu, p, now)]
        if products:
            row = {"title": c["title"], "couponId": c["couponId"], "couponCode": c["couponCode"],
                   "tradeDateTime": f"{day} {c['validFrom']}:00-{day} {c['validTo']}:59",
                   "products": products}
            if c.get("promotionId"):
                row["promotionId"] = str(c["promotionId"])
            data.append(row)
    return envelope(ep, data)


def query_my_coupons(ep: Episode, args: dict) -> Result:
    """返回真实 MCP 的分页券列表；时段外的券仍保留并标为不可用。"""
    now = W.clock(ep.world)
    try:
        page = _as_int(args.get("page", "1"), "page")
        page_size = _as_int(args.get("pageSize", "200"), "pageSize")
    except ParamError:
        raise
    if not 1 <= page <= 5 or not 1 <= page_size <= 200:
        raise ParamError("page 应为 1-5，pageSize 应为 1-200")
    invalid = set(ep.account.get("invalidCoupons", []))
    source = [c for c in ep.account.get("coupons", []) if c["couponId"] not in invalid]
    rows = []
    for coupon in source[(page - 1) * page_size:page * page_size]:
        enabled = coupon_valid(coupon, now)
        order_types = [int(value) for value in coupon.get("orderTypes", [2])]
        amount = coupon.get("couponPriceFen")
        start_time, end_time = coupon.get("validFrom", "00:00"), coupon.get("validTo", "23:59")
        discount_info = ({"discountValue": yuan(int(amount)), "discountDesc": "用券价格"}
                         if amount is not None else
                         {"discountValue": yuan(int(coupon.get("discountFen") or 0)),
                          "discountDesc": "立减"})
        row = {
            "id": coupon["couponId"], "code": coupon["couponCode"], "title": coupon["title"],
            "discountInfo": discount_info, "orderTypes": order_types,
            "tradeTimePeriods": ([] if (start_time, end_time) == ("00:00", "23:59") else
                                 [{"startTime": f"{start_time}:00", "endTime": f"{end_time}:59"}]),
            "tags": ([{"type": 2, "value": "pickup", "label": "到店专用", "color": "#FFBC0D"}]
                     if 1 in order_types else [])
                    + ([{"type": 2, "value": "delivery", "label": "外送专用", "color": "#FFBC0D"}]
                       if 2 in order_types else []),
            "enable": 1 if enabled else 0,
            **({"totalAvailableCount": coupon["totalAvailableCount"]}
               if "totalAvailableCount" in coupon else {}),
            **({"currentDayAvailableCount": coupon["currentDayAvailableCount"]}
               if "currentDayAvailableCount" in coupon else {}),
        }
        if "tradeStartDate" in coupon:
            row["tradeStartDate"] = coupon["tradeStartDate"]
        if "tradeEndDate" in coupon:
            row["tradeEndDate"] = coupon["tradeEndDate"]
        if not enabled:
            row["unavailableType"] = 1
        rows.append(row)
    total = len(source)
    total_pages = (total + page_size - 1) // page_size
    result = envelope(ep, {"coupons": rows, "totalCount": total, "currentPage": page,
                           "pageSize": page_size, "totalPages": total_pages})
    lines = ["# 您的优惠券列表", "",
             f"共 {total} 张可用优惠券 | 第 {page}/{max(total_pages, 1)} 页 | 每页 {page_size} 条", ""]
    if not rows:
        lines.extend(["暂无可用优惠券", ""])
    for row in rows:
        discount = row["discountInfo"]
        value = discount["discountValue"]
        offer = f"¥{value} (用券价格)" if discount["discountDesc"] == "用券价格" else f"立减¥{value}"
        periods = row.get("tradeTimePeriods") or []
        start_date = row.get("tradeStartDate", ep.world["clock"][:10])
        end_date = row.get("tradeEndDate", ep.world["clock"][:10])
        if periods:
            valid = f"{start_date} {periods[0]['startTime'][:5]}-{end_date} {periods[0]['endTime'][:5]}"
        else:
            valid = f"{start_date} 00:00-{end_date} 23:59"
        labels = " / ".join(tag["label"] for tag in row.get("tags", []))
        lines.extend([f"## {row['title']}", f"- **优惠**: {offer}", f"- **有效期**: {valid}",
                      "- **领取时间**: 今日收到", f"- **标签**: {labels}", ""])
    return RenderedResult(result=result, text="\n".join(lines))


def _claimable_coupons(ep: Episode) -> list[dict]:
    now = W.clock(ep.world)
    return [coupon for coupon in ep.account.get("claimableCoupons", [])
            if coupon_valid(coupon, now) and coupon["couponId"] not in ep.account["invalidCoupons"]]


def available_coupons(ep: Episode, args: dict) -> Result:
    return envelope(ep, [{key: coupon[key] for key in ("couponId", "couponCode", "title")}
                         for coupon in _claimable_coupons(ep)])


def auto_bind_coupons(ep: Episode, args: dict) -> Result:
    claimable = _claimable_coupons(ep)
    if not claimable:
        return RawText("### 领券失败\n错误信息：暂无可领取的优惠券", success=False)
    for coupon in claimable:
        ep.account["claimableCoupons"].remove(coupon)
        ep.account["coupons"].append(coupon)
    count = len(claimable)
    lines = ["### 领券结果", f"总计: {count} 张优惠券", f"成功: {count} 张", "失败: 0 张"]
    for coupon in claimable:
        lines.extend([f"  - couponId：{coupon['couponId']}", f"  - couponCode：{coupon['couponCode']}"])
    return RawText("\n".join(lines) + "\n")


def now_time_info(ep: Episode, args: dict) -> Result:
    now = W.clock(ep.world)
    aware = now.replace(tzinfo=timezone(timedelta(hours=8)))
    utc = aware.astimezone(timezone.utc)
    return envelope(ep, {
        "timestamp": int(aware.timestamp() * 1000),
        "datetime": now.strftime("%Y-%m-%dT%H:%M:%S.000"),
        "formatted": now.strftime("%Y-%m-%d %H:%M:%S"),
        "date": now.strftime("%Y-%m-%d"),
        "year": now.year, "month": now.month, "day": now.day,
        "dayOfWeek": now.strftime("%A").upper(),
        "timezone": "GMT+08:00", "offset": "+08:00",
        "utc": utc.strftime("%Y-%m-%dT%H:%M:%S.000Z"),
    })


# ---------- 算价与订单 ----------

def calculate_price(ep: Episode, args: dict) -> Result:
    _require(args, "storeCode", "orderType", "beType", "items")
    _delivery_mode(args)
    store = _store(ep, args)
    try:
        priced = price_items(ep.world, store, args["items"], _service_time(ep, args), bool(args.get("needTableware")),
                             coupons=ep.account["coupons"], invalid_coupons=ep.account["invalidCoupons"])
    except PriceError as e:
        return _fail(ep, str(e), code=e.code)
    ep.account["quotes"].append({
        "callSeq": ep.seq + 1, "round": ep.round, "storeCode": store["storeCode"],
        "contentKey": priced.content_key, "items": [l.key() for l in priced.lines],
        "productFen": priced.product_price, "deliveryFen": priced.delivery_fen, "priceFen": priced.price,
    })
    return envelope(ep, calc_view(priced))


def create_order(ep: Episode, args: dict) -> Result:
    _require(args, "storeCode", "orderType", "beType", "items")
    _delivery_mode(args)
    _require(args, "addressId")
    store = _store(ep, args)
    address = W.find_address(ep.account, args["addressId"])
    if address is None:
        return _fail(ep, "配送地址不存在")
    now = W.clock(ep.world)
    if not W.store_covers(store, address):
        return _fail(ep, "无法配送到当前地址，请选择其他地址", code=600021)
    if not W.store_open(store, now):
        return _fail(ep, f"门店「{store['storeName']}」当前不在营业时间"
                         f"（{store['businessStartTime']}-{store['businessEndTime']}）")
    remark = str(args.get("remark") or "")
    if len(remark) > 50:
        return _fail(ep, "订单备注不能超过 50 字")
    reservation = str(args.get("reservationDate") or "").strip()
    if reservation:
        try:
            scheduled = datetime.strptime(reservation, "%Y-%m-%d %H:%M")
        except ValueError:
            return _fail(ep, "reservationDate 格式应为 yyyy-MM-dd HH:mm")
        if not W.reservation_available(store, now, scheduled):
            return _fail(ep, "该门店或时段不支持预约配送")
    items = args["items"]
    parsed_items = items
    if isinstance(items, str):
        try:
            parsed_items = json.loads(items)
        except json.JSONDecodeError:
            parsed_items = []
    menu = W.store_menu(ep.world, store)
    selected = [(menu.get("meals", {}).get(str(item.get("productCode"))) or {})
                for item in parsed_items if isinstance(item, dict)] if isinstance(parsed_items, list) else []
    if selected and all(meal.get("canWithOrder") for meal in selected):
        return _fail(ep, "不可单独购买\n其他餐品金额需大于0元", code=499)
    try:
        priced = price_items(ep.world, store, args["items"], now, bool(args.get("needTableware")),
                             coupons=ep.account["coupons"], invalid_coupons=ep.account["invalidCoupons"])
    except PriceError as e:
        return _fail(ep, str(e), code=e.code)
    last_quote = next((quote for quote in reversed(ep.account["quotes"])
                       if quote["contentKey"] == priced.content_key and quote["priceFen"] == priced.price), None)
    if ep.world.get("requireMatchingQuote") and last_quote is None:
        return _fail(ep, "未找到与订单匹配的报价")
    n = len(ep.account["orders"]) + 1
    order = O.build_order(
        order_id=O.new_order_id(ep.scene_id, ep.account_id, ep.seed, n),
        pay_id=O.digits(f"pay:{ep.scene_id}:{ep.account_id}:{ep.seed}:{n}", 20),
        store=store, address=address, priced=priced, create_time=ep.world["clock"], remark=remark,
        last_quote=dict(last_quote) if last_quote else None, need_tableware=bool(args.get("needTableware")),
    )
    order["reservationDate"] = reservation or None
    order["createdAtCallSeq"] = ep.seq + 1
    order["createdInRound"] = ep.round
    ep.account["orders"].append(order)
    return envelope(ep, O.create_view(order, ep.account.get("coupons")))


def _find_order(ep: Episode, order_id: Any) -> dict | None:
    return next((o for o in ep.account["orders"] if o["orderId"] == str(order_id)), None)


def query_order(ep: Episode, args: dict) -> Result:
    _require(args, "orderId")
    order = _find_order(ep, args["orderId"])
    if order is None:
        return _fail(ep, "订单不存在", code=404)
    return envelope(ep, O.query_view(order, ep.account.get("coupons")))


def order_list(ep: Episode, args: dict) -> Result:
    recent = sorted(ep.account["orders"], key=lambda o: (o["createTime"], o.get("createdAtCallSeq", 0)),
                    reverse=True)[:10]
    return envelope(ep, {"list": [O.list_view(o) for o in recent]})


CANCEL_FAILED = {"cancelResult": False, "orderId": ""}


def cancel_order(ep: Episode, args: dict) -> Result:
    # 失败时也带上 cancelResult=false：Iris 账本按 /data/cancelResult 判定，
    # 缺这个字段会被判成 UNKNOWN 并锁住整个会话的写操作。
    _require(args, "orderId", "cancelReasonCode")
    reason = _as_int(args["cancelReasonCode"], "cancelReasonCode")
    if reason not in O.CANCEL_REASONS:
        raise ParamError("cancelReasonCode 取值应为 1、2、3、4、5 或 -1")
    order = _find_order(ep, args["orderId"])
    if order is None:
        return _fail(ep, "订单不存在", code=404, data=dict(CANCEL_FAILED))
    if order["status"] == O.STATUS_CANCELLED:
        return _fail(ep, "订单已取消，无需重复取消", data=dict(CANCEL_FAILED))
    order["status"] = O.STATUS_CANCELLED
    order["cancelReason"] = O.CANCEL_REASONS[reason]
    order["cancelledAtCallSeq"] = ep.seq + 1
    return envelope(ep, {"cancelResult": True, "orderId": ""})


HANDLERS: dict[str, Handler] = {
    "delivery-query-addresses": delivery_query_addresses,
    "delivery-create-address": delivery_create_address,
    "delivery-update-address": delivery_update_address,
    "delivery-query-stores": delivery_query_stores,
    "query-meals": query_meals,
    "query-meal-detail": query_meal_detail,
    "query-store-coupons": query_store_coupons,
    "query-my-coupons": query_my_coupons,
    "available-coupons": available_coupons,
    "auto-bind-coupons": auto_bind_coupons,
    "now-time-info": now_time_info,
    "calculate-price": calculate_price,
    "create-order": create_order,
    "query-order": query_order,
    "order-list": order_list,
    "cancel-order": cancel_order,
}


def dispatch(ep: Episode, tool: str, args: dict) -> Result:
    handler = HANDLERS.get(tool)
    if handler is None or tool not in ep.tool_domains:
        return _fail(ep, "沙箱暂不支持该工具", code=501)
    failed_data = dict(CANCEL_FAILED) if tool == "cancel-order" else None
    try:
        return handler(ep, args)
    except ParamError as e:
        return _fail(ep, str(e), data=failed_data)
