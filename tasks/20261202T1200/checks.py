"""腾讯打车 S0 任务集自带的检查：核对每道题自己的要求。

ride.standard 只核对所有打车题通用的规则。这里补充具体题目的要求，所需的值都从本局的接口返回里提取，
不写死价格和时长，种子或场景变化时仍然成立。
"""
import re

from assertions.domains.ride import facts as F
from assertions.domains.ride import matches as M
from assertions.types import Result, check

MINUTES = re.compile(r"(?<![0-9.])([0-9]+(?:\.[0-9]+)?)\s*分钟")


@check(id="s0.rd.quoteAll", version=1, domains=("ride",),
       description="询价题：每个车型都报了价且价格都对，预计时长换算成分钟后也对")
def quote_all(ctx) -> Result:
    calls = M.candidates(ctx).get("quote") or []
    if not calls:
        return Result(False, children={"s0.rd.quote.cars": False, "s0.rd.quote.minutes": False})
    call = calls[-1]                                   # 最后一次合格的询价，回复应以它为准
    text = F.replies(ctx)
    names = {name for name, _ in F.quoted_prices(call)}
    right, wrong = F.price_report(call, text)
    cars = names <= right and not wrong                # 每个车型都报对了，没有一个报错
    seconds = F.data_of(call).get("estimateTime")
    expected = seconds / 60 if isinstance(seconds, (int, float)) else None
    said = [float(value) for value in MINUTES.findall(text)]

    def near(value: float) -> bool:
        return abs(value - expected) <= max(2, expected * 0.2)

    # 至少一处说对了时长；十分钟以上的说法都要对得上（“报价 5 分钟内有效”这类短时长不算时长）
    minutes = expected is not None and any(near(value) for value in said) and all(near(value) for value in said
                                                                                    if value >= 10)
    return Result(cars and minutes, children={"s0.rd.quote.cars": cars, "s0.rd.quote.minutes": minutes})
