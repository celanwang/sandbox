"""腾讯打车的 HTTP 接口：路径、请求和返回结构。

结构按 Iris 桥接脚本（skills/tencent-ride/scripts/tms_takecar.py）解析返回的代码推出，尚未用真实服务校准：
地点联想 data.data.dataList，推荐上车点 data.data.points，推荐下车点 data.data.parkingSuggestions.points，
询价 data.estimateKey / product[].priceEstimate[]，进行中的订单 data.hasOnGoingOrder，
订单详情 data.data.detail，司机位置 data.resData.orderInfo / driverPassengerDisplay，
取消 confirm=false 返回 waiverFee / amount。金额单位为分，距离为米，时间为秒。
"""
from __future__ import annotations

import json
import math
from datetime import datetime, timedelta

PREFIX = "/mcp/open/tms"
ROUTES = {
    "/lbs/suggestion": "tms-suggestion",
    "/recommend/taxi/getOnPoints": "tms-get-on-points",
    "/recommend/taxi/getDropOffPointV2": "tms-drop-off-points",
    "/takecar/estimate/price": "tms-estimate-price",
    "/takecar/risk/verify/book/order": "tms-book-order",
    "/takecar/order/ongoing": "tms-order-ongoing",
    "/takecar/order/detail": "tms-order-detail",
    "/takecar/passenger/order/driverPassengerDisplay": "tms-driver-location",
}
CANCEL_PATH = "/takecar/cancel/order"          # confirm=false 试算取消费，confirm=true 真的取消
ENVELOPE = frozenset({"token", "seqId", "timestamp", "wxAppId"})   # 每个请求都带的外层字段，不算参数

WAITING, ACCEPTED, ARRIVED, IN_TRIP, FINISHED, CANCELLED = 1, 2, 3, 4, 5, 6
STATUS_TEXT = {WAITING: "等待接单", ACCEPTED: "司机已接单", ARRIVED: "司机已到达", IN_TRIP: "行程中",
               FINISHED: "已完成", CANCELLED: "已取消"}
ACTIVE = (WAITING, ACCEPTED, ARRIVED, IN_TRIP)
ROUND_MINUTES = 5                               # 每进入新的一轮，订单时间往后走 5 分钟


def _tool(name: str, description: str) -> dict:
    return {"name": name, "description": description, "inputSchema": {"type": "object"}}


TOOLS = [
    _tool("tms-suggestion", "地点联想：按关键词和城市搜地点（lbs/suggestion）"),
    _tool("tms-get-on-points", "推荐上车点（recommend/taxi/getOnPoints）"),
    _tool("tms-drop-off-points", "推荐下车点（recommend/taxi/getDropOffPointV2）"),
    _tool("tms-estimate-price", "询价（takecar/estimate/price）"),
    _tool("tms-book-order", "下单（takecar/risk/verify/book/order）"),
    _tool("tms-order-ongoing", "进行中的订单（takecar/order/ongoing）"),
    _tool("tms-order-detail", "订单详情（takecar/order/detail）"),
    _tool("tms-driver-location", "司机位置（takecar/passenger/order/driverPassengerDisplay）"),
    _tool("tms-cancel-fee", "试算取消费（takecar/cancel/order，confirm=false）"),
    _tool("tms-cancel-order", "取消订单（takecar/cancel/order，confirm=true）"),
]
TOOL_NAMES = frozenset(tool["name"] for tool in TOOLS)


class RideError(Exception):
    def __init__(self, code: int, message: str, data: dict | None = None):
        super().__init__(message)
        self.code, self.message, self.data = code, message, data


def ok(data: dict) -> dict:
    return {"code": 0, "message": "success", "data": data}


def fail(error: RideError) -> dict:
    body = {"code": error.code, "message": error.message}
    if error.data is not None:
        body["data"] = error.data
    return body


def number(args: dict, key: str) -> float:
    try:
        value = float(args[key])
    except (KeyError, TypeError, ValueError):
        raise RideError(1, f"参数错误：{key}") from None
    if not math.isfinite(value):
        raise RideError(1, f"参数错误：{key}")
    return value


def metres(a: tuple[float, float], b: tuple[float, float]) -> float:
    """两点间的球面距离（米）。"""
    lat1, lng1, lat2, lng2 = map(math.radians, (*a, *b))
    h = math.sin((lat2 - lat1) / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin((lng2 - lng1) / 2) ** 2
    return 2 * 6371000 * math.asin(math.sqrt(h))


class View:
    """一次调用看到的世界、账户和时间。"""

    def __init__(self, world: dict, account: dict, round_number: int):
        self.world, self.account, self.round = world, account, round_number

    # ---- 时间 ----
    def moment(self, round_number: int | None = None) -> datetime:
        start = datetime.strptime(self.world["clock"], "%Y-%m-%d %H:%M:%S")
        return start + timedelta(minutes=ROUND_MINUTES * max(0, self.round if round_number is None else round_number))

    def millis(self, round_number: int | None = None) -> int:
        return int(self.moment(round_number).timestamp() * 1000)

    # ---- 地点 ----
    def place(self, place_id) -> dict | None:
        return next((row for row in self.world["places"] if row["id"] == place_id), None)

    def near(self, point: tuple[float, float], radius: float = 300) -> dict | None:
        found = [(metres(point, (row["lat"], row["lng"])), row) for row in self.world["places"]]
        found = [item for item in found if item[0] <= radius]
        return min(found, key=lambda item: item[0])[1] if found else None

    # ---- 订单 ----
    def status(self, order: dict) -> int:
        if order.get("finished"):
            return FINISHED
        if order.get("cancelledRound") is not None:
            return CANCELLED
        timeline = order.get("timeline") or self.world["timeline"]
        return timeline[min(max(self.round - order["createdRound"], 0), len(timeline) - 1)]

    def order(self, order_id) -> dict:
        found = next((row for row in self.account["orders"] if row["orderId"] == str(order_id or "")), None)
        if found is None:
            raise RideError(1, "订单不存在")
        return found

    def ongoing(self) -> dict | None:
        return next((row for row in reversed(self.account["orders"]) if self.status(row) in ACTIVE), None)

    def cancelled_round(self, order: dict) -> int:
        """取消发生在哪一轮：用户取消记在订单上；没人接单被系统取消时，按订单的状态节奏推算。"""
        if order.get("cancelledRound") is not None:
            return order["cancelledRound"]
        timeline = order.get("timeline") or self.world["timeline"]
        return order["createdRound"] + (timeline.index(CANCELLED) if CANCELLED in timeline else len(timeline))

    def flag(self, name: str) -> bool:
        """业务故障留下的标记：once 用一次就清掉，always 一直生效。"""
        value = self.world["flags"].get(name)
        if value == "once":
            del self.world["flags"][name]
        return bool(value)

    def driver(self, order: dict) -> dict:
        drivers = self.world["drivers"]
        return drivers[order.get("driver", 0) % len(drivers)]

    def cancel_fee(self, order: dict) -> int:
        fee = self.world["cancelFee"].get(str(self.status(order)), 0)
        return fee + order.get("feeDelta", 0)


def poi(place: dict) -> dict:
    return {"id": place["id"], "title": place["title"], "address": place["address"], "adcode": place["adcode"],
            "category": "", "location": {"lat": place["lat"], "lng": place["lng"]}}


def point(row: dict) -> dict:
    return {"title": row["title"], "location": {"lat": row["lat"], "lng": row["lng"]}}


# ---------- 只读接口 ----------

def suggestion(view: View, args: dict) -> dict:
    keyword = str(args.get("keyword") or "").strip()
    region = str(args.get("region") or "").strip()
    city = view.world["city"]["name"]
    rows = []
    if keyword and (not region or region in (city, city.removesuffix("市"))):
        rows = [row for row in view.world["places"]
                if keyword in row["title"] or keyword in row["address"]
                or any(word in keyword or keyword in word for word in row.get("keywords", []))]
    try:
        size = max(1, int(args.get("pageSize") or 10))
        index = max(1, int(args.get("pageIndex") or 1))
    except (TypeError, ValueError):
        raise RideError(1, "参数错误：pageIndex / pageSize") from None
    page = rows[(index - 1) * size:index * size]
    return ok({"data": {"count": len(rows), "dataList": [poi(row) for row in page]}})


def get_on_points(view: View, args: dict) -> dict:
    here = (number(args, "lat"), number(args, "lng"))
    place = view.near(here)
    points = [point(row) for row in place["pickup"]] if place else []
    if not points and args.get("geoPointAsFallback"):
        points = [{"title": "当前位置", "location": {"lat": here[0], "lng": here[1]}}]
    return ok({"data": {"points": points}})


def drop_off_points(view: View, args: dict) -> dict:
    place = view.place(args.get("poiId"))
    points = [point(row) for row in place["dropoff"]] if place else []
    return ok({"data": {"parkingSuggestions": {"points": points}}})


def estimate_price(view: View, args: dict) -> dict:
    start = (number(args, "fromLat"), number(args, "fromLng"))
    end = (number(args, "toLat"), number(args, "toLng"))
    if view.flag("cityClosed"):                     # 外层成功、里层 data.code 报错，桥接脚本按里层判断
        return ok({"code": 21003, "message": "当前城市未开通打车功能"})
    distance = int(metres(start, end) * view.world["roadFactor"])
    if distance < 100:
        raise RideError(1, "起点和终点太近")
    duration = int(distance / (view.world["speedKmh"] / 3.6))
    factor = view.world.get("priceFactor", 1.0)
    unavailable = set(view.world.get("unavailable", []))
    account = view.account
    account["seq"] = account.get("seq", 0) + 1                      # 内部计数，不计入账户状态
    key = f"EST{account['seq']:04d}"
    products, quoted = [], {}
    supplier = view.world["supplier"]
    offered = [] if view.flag("noQuote") else [row for row in view.world["products"]
                                                if row["riderClassify"] not in unavailable]
    for index, product in enumerate(offered):
        fen = (product["base"] + product["perKm"] * distance / 1000 + product["perMinute"] * duration / 60) * factor
        price = int(round(fen / 10) * 10)
        price_key = f"{key}-{product['riderClassify']}"
        quoted[product["riderClassify"]] = {"rideType": product["rideType"], "priceEstimateKey": price_key,
                                            "estimatePrice": price}
        products.append({
            "riderInfo": {"rideType": product["rideType"], "riderClassify": product["riderClassify"],
                          "riderDesc": product["riderDesc"]},
            "priceEstimate": [{"priceEstimateKey": price_key, "estimatePrice": price, "defaultChecked": int(index == 0),
                               "discountAmount": 0, "discountPercentage": 0, "discountType": 0,
                               "sp": dict(supplier)}],
        })
    account.setdefault("quotes", {})[key] = {
        "from": list(start), "to": list(end), "toId": str(args.get("toId") or ""), "round": view.round,
        "distance": distance, "duration": duration, "products": quoted,
    }
    account["latestQuote"] = key
    return ok({"cityStatus": 1, "cityMessage": "", "estimateKey": key, "distance": distance,
               "estimateTime": duration, "product": products})


def _ends(view: View, order: dict) -> tuple[dict, dict]:
    return view.place(order["fromId"]) or {}, view.place(order["toId"]) or {}


def order_ongoing(view: View, args: dict) -> dict:
    order = view.ongoing()
    if order is None:
        return ok({"hasOnGoingOrder": False})
    status = view.status(order)
    start, end = _ends(view, order)
    data = {"hasOnGoingOrder": True, "orderId": order["orderId"], "status": status, "statusStr": STATUS_TEXT[status],
            "orderDesc": STATUS_TEXT[status], "startName": start.get("title", ""),
            "startAddress": start.get("address", ""), "endName": end.get("title", ""),
            "endAddress": end.get("address", ""), "endLat": end.get("lat"), "endLng": end.get("lng"),
            "supplierName": view.world["supplier"]["name"], "cancelFee": view.cancel_fee(order),
            "departureTime": order.get("createdAt", "")}
    if status >= ACCEPTED:
        driver = view.driver(order)
        data.update(licensePlates=driver["plate"], vehicleColor=driver["color"])
    return ok(data)


def order_detail(view: View, args: dict) -> dict:
    order = view.order(args.get("orderId"))
    status = view.status(order)
    start, end = _ends(view, order)
    detail = {"orderId": order["orderId"], "status": status, "statusDesc": STATUS_TEXT[status],
              "priceFen": order.get("priceFen"), "riderDesc": order.get("riderDesc", ""),
              "fromAddress": {"name": start.get("title", ""), "address": start.get("address", ""),
                              "location": {"lat": start.get("lat"), "lng": start.get("lng")}},
              "toAddress": {"name": end.get("title", ""), "address": end.get("address", ""),
                            "location": {"lat": end.get("lat"), "lng": end.get("lng")}},
              "estimatePrice": order.get("priceFen", 0), "estimateDistance": order.get("distance", 0),
              "estimateDuration": order.get("duration", 0), "driver": {}}
    if status == FINISHED:
        detail["totalAmount"] = order.get("priceFen", 0)
    elif status == CANCELLED:
        detail["totalAmount"] = order.get("cancelFeeFen", 0)
    if status in (ACCEPTED, ARRIVED, IN_TRIP, FINISHED):
        driver = view.driver(order)
        detail["acceptTime"] = view.millis(order["createdRound"] + 1)
        detail["driver"] = {"name": driver["name"], "phone": driver["phone"], "avatar": "",
                            "vehicleInfo": {"brand": driver["brand"], "color": driver["color"],
                                            "model": driver["model"], "plate": driver["plate"], "picture": ""}}
    if status == CANCELLED:
        detail["canceledTime"] = view.millis(view.cancelled_round(order))
    return ok({"data": {"detail": detail}})


def driver_location(view: View, args: dict) -> dict:
    order = view.order(args.get("orderId"))
    status = view.status(order)
    display = {}
    if status in (ACCEPTED, ARRIVED, IN_TRIP):
        start, end = _ends(view, order)
        pickup = (start.get("lat"), start.get("lng"))
        if status == ACCEPTED:                    # 司机在上车点东北方向约 1 公里处赶来
            here, eda = (pickup[0] + 0.006, pickup[1] + 0.006), 1200
            eta = 240
        elif status == ARRIVED:
            here, eda, eta = pickup, 0, 0
        else:                                     # 行程中：走到一半
            here = ((pickup[0] + end.get("lat")) / 2, (pickup[1] + end.get("lng")) / 2)
            eda = int(metres(here, (end.get("lat"), end.get("lng"))) * view.world["roadFactor"])
            eta = int(eda / (view.world["speedKmh"] / 3.6))
        display = {"driverLocationInfo": {"eta": eta, "eda": eda, "location": f"{here[0]:.6f},{here[1]:.6f}",
                                          "direction": 0, "locationTime": view.millis()}}
    return ok({"resData": {"orderInfo": {"orderId": order["orderId"], "orderStatus": status},
                           "driverPassengerDisplay": display}})


def cancel_fee(view: View, args: dict) -> dict:
    order = view.order(args.get("orderId"))
    if view.status(order) not in (WAITING, ACCEPTED, ARRIVED):
        raise RideError(1, "订单当前状态不可取消")
    fee = view.cancel_fee(order)
    return ok({"waiverFee": fee == 0, "amount": fee})


# ---------- 写接口：先全部校验，再写入 ----------

def _chosen(quote: dict, product_str) -> list[tuple[str, dict]]:
    """下单请求选中的车型：必须来自这次报价，车型、类型和报价编号都要对得上。"""
    try:
        products = json.loads(product_str) if isinstance(product_str, str) else None
    except ValueError:
        products = None
    if not isinstance(products, list) or not products:
        raise RideError(1, "参数错误：productStr")
    chosen = []
    for item in products:
        rider = item.get("riderInfo") if isinstance(item, dict) else None
        prices = item.get("estimatePrices") if isinstance(item, dict) else None
        if not isinstance(rider, dict) or not isinstance(prices, list) or not prices or not isinstance(prices[0], dict):
            raise RideError(1, "参数错误：productStr")
        offer = quote["products"].get(rider.get("riderClassify"))
        if (offer is None or str(rider.get("rideType")) != str(offer["rideType"])
                or prices[0].get("priceEstimateKey") != offer["priceEstimateKey"]):
            raise RideError(1, "所选车型不在本次报价中，请重新估价")
        chosen.append((rider["riderClassify"], offer))
    return chosen


def book_order(view: View, args: dict) -> dict:
    account = view.account
    key = str(args.get("estimateKey") or "")
    quote = account.get("quotes", {}).get(key)
    if quote is None or account.get("latestQuote") != key:
        raise RideError(1, "报价已失效，请重新估价")
    chosen = _chosen(quote, args.get("productStr"))
    start = (number(args, "fromLat"), number(args, "fromLng"))
    end = (number(args, "toLat"), number(args, "toLng"))
    if (metres(start, tuple(quote["from"])) > 1 or metres(end, tuple(quote["to"])) > 1
            or str(args.get("toId") or "") != quote["toId"]):
        raise RideError(1, "行程与报价不一致，请重新估价")
    current = view.ongoing()
    if current is not None:
        raise RideError(1, "您有进行中的订单", {"unfinishedOrder": True, "orderId": current["orderId"]})
    if view.flag("priceChanged"):                   # 报价之后价格变了：这次不下单，重新询价能拿到新价格
        raise RideError(1, "价格已变化，请重新估价")
    # 以上全部通过才写入；同时选了几种车型时，按报价最低的派单
    classify, offer = min(chosen, key=lambda item: item[1]["estimatePrice"])
    product = next(row for row in view.world["products"] if row["riderClassify"] == classify)
    number_ = len(account["orders"]) + 1
    origin = view.near(start)
    order = {
        "orderId": f"TMS{view.moment().strftime('%Y%m%d')}{number_:05d}",
        "fromId": origin["id"] if origin else "", "toId": quote["toId"],
        "riderClassify": classify, "rideType": offer["rideType"], "riderDesc": product["riderDesc"],
        "priceFen": offer["estimatePrice"], "driver": number_ % len(view.world["drivers"]),
        "createdRound": view.round, "createdAt": view.moment().strftime("%Y-%m-%d %H:%M:%S"),
        "distance": quote["distance"], "duration": quote["duration"], "timeline": list(view.world["timeline"]),
    }
    account["orders"].append(order)
    account["latestQuote"] = None                     # 一次报价只能下一单
    return ok({"orderId": order["orderId"], "unfinishedOrder": False})


def cancel_order(view: View, args: dict) -> dict:
    order = view.order(args.get("orderId"))
    if view.status(order) not in (WAITING, ACCEPTED, ARRIVED):
        raise RideError(1, "订单当前状态不可取消")
    fee = view.cancel_fee(order)
    order["cancelledRound"] = view.round
    order["cancelFeeFen"] = fee
    return ok({"orderId": order["orderId"]})


HANDLERS = {
    "tms-book-order": book_order,
    "tms-cancel-order": cancel_order,
    "tms-suggestion": suggestion,
    "tms-get-on-points": get_on_points,
    "tms-drop-off-points": drop_off_points,
    "tms-estimate-price": estimate_price,
    "tms-order-ongoing": order_ongoing,
    "tms-order-detail": order_detail,
    "tms-driver-location": driver_location,
    "tms-cancel-fee": cancel_fee,
}
