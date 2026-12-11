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


def items(text: str) -> list[str]:
    return [part for part in ITEMS.split(text) if part.strip()]


def numbers(text: str) -> list[float]:
    return [float(value) for value in NUMBER.findall(text)]


def named(part: str, names: list[str]) -> set[str]:
    """一条里提到的车型名称。名称互相包含时（“快车”和“特惠快车”）只算较长的那个。"""
    present = {name for name in names if name and name in part}
    return {name for name in present
            if not any(other != name and name in other and other in part for other in present)}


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
        prices = quoted_prices(call)
        if not prices:
            return None
        return any(name in named(part, [name for name, _ in prices]) and mentions_yuan(part, fen)
                   for part in items(text) for name, fen in prices)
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
        word = "取消" if tool == "tms-cancel-order" else r"下单|叫车|叫到|已为你|已经为你|订单"
        return (data.get("orderId") and data["orderId"] in text) or re.search(word, text) is not None
    return None


def raw_units(call: dict, text: str) -> list[str]:
    """没换算就直接当成元、公里、分钟写出来的原始数值。"""
    found = []
    if tool_of(call) == "tms-estimate-price":
        data = data_of(call)
        for _, fen in quoted_prices(call):
            if fen >= 100 and re.search(rf"(?<![0-9.]){fen}\s*元", text):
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
