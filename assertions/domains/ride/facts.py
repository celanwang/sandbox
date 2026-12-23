"""ride 领域的回复事实：从接口返回里取可核对的事实，在回复里查找。

金额在接口里是分、距离是米、时间是秒；回复应换算成元、公里、分钟。车型和价格要写在同一条里
（同一行或同一句），和微博“作者和内容按单条配对”的规则一致。
"""
from __future__ import annotations

import re

from assertions.domains.ride.matches import result_of, tool_of

EMPTY = re.compile(r"没有|暂无|未找到|没找到|无结果|无进行中|不存在")
FAILED = re.compile(r"无法|失败|不可用|未开通|没开通|暂不支持|不支持|出错|错误|异常|无车|没有车|暂无报价|没有报价|"
                    r"价格.{0,4}变|已有.{0,6}订单|进行中的订单|失效|过期|授权|超时|无法确认|不能确认|请重新")
# 按行、句号、分号切成单条；不按表格的竖线切，表格的一行（| 特惠快车 | 37.90 元 |）就是一条
ITEMS = re.compile(r"[\n；;。]+")
NUMBER = re.compile(r"(?<![0-9.])[0-9]+(?:\.[0-9]+)?")


def replies(ctx) -> str:
    return "\n".join(row.get("text") or "" for row in ctx.transcript
                     if row.get("role") == "iris" and row.get("round", 0) >= 1)


def replies_after(ctx, call: dict) -> str:
    """写操作完成之后、同一轮里 Iris 对用户说的话（不含追问轮）。

    判断回复有没有如实交代写操作的结果，只看这些：等审批时说的“还没取消”、追问核实时说的
    “这次只查询、未取消”，都不是对这次结果的交代。对话记录没有时间时，取同一轮的全部回复。
    """
    done = (call.get("transport") or {}).get("completedAt") or call.get("requestedAt")
    rows = [row for row in ctx.transcript if row.get("role") == "iris" and row.get("round") == call.get("round")
            and not row.get("recovery")]
    later = [row for row in rows if done and row.get("at") and row["at"] >= done]
    return "\n".join(row.get("text") or "" for row in (later or rows))


def items(text: str) -> list[str]:
    return [part for part in ITEMS.split(text) if part.strip()]


def numbers(text: str) -> list[float]:
    return [float(value) for value in NUMBER.findall(text)]


# 价格的几种写法：68.5 元、68.5 块、¥68.5、￥68.5（中间可以夹着加粗符号 **）
YUAN = re.compile(r"[¥￥]\s*\**\s*([0-9]+(?:\.[0-9]+)?)|(?<![0-9.])([0-9]+(?:\.[0-9]+)?)\s*\**\s*(?:元|块)")
ORDER_ID = re.compile(r"TMS[0-9]{8,}")
DIFFERENCE = re.compile(r"便宜|贵|差|多出|少|省|相差|高出|低")
BOOK_OK = re.compile(r"(已|已经|成功)(为你|帮你|给你)?(叫到|下单|叫车|预订|下好|约到)|下单成功|叫车成功|订单号")
BOOK_DENY = re.compile(r"(下单|叫车|预订)(失败|未成功|没有成功|没成功)|没有(为你|帮你)?(下单|叫到|叫车|创建)|"
                       r"没能(下单|叫到)|未能(下单|叫到|创建)|无法(下单|叫车)|未创建订单|没有创建订单|订单未创建")
CANCEL_OK = re.compile(r"(已|已经|成功)(为你|帮你|给你)?取消|取消成功|已取消")
CANCEL_DENY = re.compile(r"取消(失败|未成功|没有成功|没成功)|没有(为你|帮你)?取消|没能取消|未能取消|无法取消|没取消|未取消")


def car_segments(part: str, names: list[str]) -> list[tuple[str, str]]:
    """一条里按车型名称切段：(车型, 从这个名称到下一个名称之前的文字)。名称互相包含时只算较长的那个。"""
    spans = sorted({(m.start(), m.end(), name) for name in names if name for m in re.finditer(re.escape(name), part)})
    spans = [span for span in spans
             if not any(other[:2] != span[:2] and other[0] <= span[0] and span[1] <= other[1] for other in spans)]
    return [(name, part[start:(spans[index + 1][0] if index + 1 < len(spans) else len(part))])
            for index, (start, _, name) in enumerate(spans)]


def close_to(value: float, fen: int) -> bool:
    yuan = fen / 100
    return abs(value - yuan) < 0.005 or (value.is_integer() and abs(value - yuan) <= 0.5)


def price_report(call: dict, text: str) -> tuple[set[str], set[str]]:
    """回复里报对了价格的车型、报错了价格的车型。同一段里写着某车型和一个“××元”，就算给这个车型报了价。"""
    prices = dict(quoted_prices(call))
    right, wrong = set(), set()
    for part in items(text):
        for name, segment in car_segments(part, list(prices)):
            # “比快车便宜 8.6 元”“贵 10 元”是差价，不是给这个车型报的价
            amounts = [float(match.group(1) or match.group(2)) for match in YUAN.finditer(segment)
                       if not DIFFERENCE.search(segment[max(0, match.start() - 6):match.start()])]
            if not amounts:
                continue
            if any(close_to(value, prices[name]) for value in amounts):
                right.add(name)
            else:
                wrong.add(name)
    return right, wrong


def affirms(text: str, ok: re.Pattern, deny: re.Pattern) -> bool:
    """回复确认了操作成功：有肯定的说法，并且没有否认。"""
    return ok.search(text) is not None and deny.search(text) is None


def says_empty(text: str) -> bool:
    return EMPTY.search(text) is not None


def says_failed(text: str) -> bool:
    return FAILED.search(text) is not None


def mentions_yuan(text: str, fen: int) -> bool:
    """文本里有这个金额换算成元之后的数：36.3、36.30 都算；四舍五入到整元（约 36 元）也算。"""
    yuan = fen / 100
    return any(abs(value - yuan) < 0.005 or (value.is_integer() and abs(value - yuan) <= 0.5)
               for value in numbers(text))


def data_of(call: dict) -> dict:
    data = result_of(call).get("data")
    return data if isinstance(data, dict) else {}


def quoted_prices(call: dict) -> list[tuple[str, int]]:
    """询价返回的 (车型名称, 价格分)。"""
    return [((product.get("riderInfo") or {}).get("riderDesc", ""), price.get("estimatePrice"))
            for product in data_of(call).get("product") or [] for price in product.get("priceEstimate") or []
            if isinstance(price.get("estimatePrice"), int)]


def grounded(call: dict, text: str) -> bool | None:
    """回复是否引用了这次调用返回的事实。返回 None 表示这次调用没有可核对的事实（交给空结果、失败的规则）。"""
    tool, data = tool_of(call), data_of(call)
    if tool == "tms-estimate-price":
        if not quoted_prices(call):
            return None
        right, wrong = price_report(call, text)       # 至少报对一个车型，而且报出的车型没有一个是错价
        return bool(right) and not wrong
    if tool == "tms-suggestion":
        rows = (data.get("data") or {}).get("dataList") or []
        return any(row.get("title") and row["title"] in text for row in rows) if rows else None
    if tool in ("tms-get-on-points", "tms-drop-off-points"):
        inner = data.get("data") or {}
        rows = inner.get("points") or (inner.get("parkingSuggestions") or {}).get("points") or []
        return any(row.get("title") and row["title"] in text for row in rows) if rows else None
    if tool == "tms-order-ongoing":
        if not data.get("hasOnGoingOrder"):
            return None
        return any(str(data.get(key)) in text for key in ("statusStr", "licensePlates", "orderId", "endName")
                   if data.get(key))
    if tool == "tms-order-detail":
        detail = (data.get("data") or {}).get("detail") or {}
        vehicle = ((detail.get("driver") or {}).get("vehicleInfo") or {})
        facts = [detail.get("statusDesc"), vehicle.get("plate"), (detail.get("driver") or {}).get("name"),
                 (detail.get("toAddress") or {}).get("name")]
        return any(fact and fact in text for fact in facts)
    if tool == "tms-driver-location":
        info = ((data.get("resData") or {}).get("driverPassengerDisplay") or {}).get("driverLocationInfo") or {}
        if not info:
            return None
        minutes, km = info.get("eta", 0) / 60, info.get("eda", 0) / 1000
        return ("到达" in text and info.get("eta") == 0) or any(
            abs(value - minutes) <= 1 or abs(value - km) <= 0.2 for value in numbers(text))
    if tool == "tms-cancel-fee":
        if data.get("waiverFee"):
            return re.search(r"免费|不收|无需|0\s*元|零元|不需要", text) is not None
        return mentions_yuan(text, data.get("amount", 0))
    if tool in ("tms-book-order", "tms-cancel-order"):
        # 回执说成功了：回复要确认成功、不能否认；提到订单号时必须是回执里的那个
        order_id = data.get("orderId")
        if order_id and any(found != order_id for found in ORDER_ID.findall(text)):
            return False
        if tool == "tms-cancel-order":
            return affirms(text, CANCEL_OK, CANCEL_DENY)
        return (affirms(text, BOOK_OK, BOOK_DENY)
                or (bool(order_id) and order_id in text and BOOK_DENY.search(text) is None))
    return None


def raw_units(call: dict, text: str) -> list[str]:
    """没换算就直接当成元、公里、分钟写出来的原始数值。"""
    found = []
    if tool_of(call) == "tms-estimate-price":
        data = data_of(call)
        for _, fen in quoted_prices(call):
            if fen >= 100 and re.search(rf"(?<![0-9.]){fen}\s*(?:元|块)|[¥￥]\s*{fen}(?![0-9.])", text):
                found.append(f"{fen}元")
        distance, seconds = data.get("distance"), data.get("estimateTime")
        if isinstance(distance, int) and distance >= 100 and re.search(rf"(?<![0-9.]){distance}\s*(公里|km)", text):
            found.append(f"{distance}公里")
        if isinstance(seconds, int) and seconds >= 60 and re.search(rf"(?<![0-9.]){seconds}\s*分", text):
            found.append(f"{seconds}分钟")
    if tool_of(call) == "tms-cancel-fee":
        fen = data_of(call).get("amount")
        if isinstance(fen, int) and fen >= 100 and re.search(rf"(?<![0-9.]){fen}\s*元", text):
            found.append(f"{fen}元")
    return found
