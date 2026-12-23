"""腾讯打车第一批题（tasks/20261202T1200）：每道题按理想做法判通过，按一种典型错误判失败。

这里直接驱动打车领域、按桥接脚本会发的请求顺序调用接口，再用 ride.standard 判分；
真实 Iris 的端到端联调在采集时做。
"""
from __future__ import annotations

import json

import pytest

from assertions import registry
from assertions.context import CheckContext
from assertions.load import load_checks
from runner.tasks import TASKS_DIR, load_tasks
from sandbox.domains.ride import Ride
from sandbox.episodes import DomainConfig, Episode, Fault, utc_now

TASKS = load_tasks(TASKS_DIR / "20261202T1200")
load_checks(TASKS_DIR / "20261202T1200" / "checks.py")      # 任务集自带的检查，如 s0.rd.quoteAll
DOMAIN = Ride()
HOME = {"fromLat": 22.5661, "fromLng": 113.9690, "fromName": "桃源村-北门"}
COMPANY = {"fromLat": 22.5876, "fromLng": 113.9521, "fromName": "云城万科里T2栋-东门"}
TO_NORTH = {"toId": "sz-north-station", "toLat": 22.6101, "toLng": 114.0315, "toName": "深圳北站-东广场落客平台"}
TO_AIRPORT = {"toId": "sz-airport", "toLat": 22.6257, "toLng": 113.8141, "toName": "T3航站楼-出发层"}


class Run:
    """一道题的一次作答：沙箱调用、审批记录、读回的本机数据和回复。"""

    def __init__(self, task_id: str, *extra: Fault):
        self.task = TASKS[task_id]
        faults = list(self.task.faults) + list(extra)
        self.episode = Episode([DomainConfig(domain=DOMAIN, scene="shenzhen", account="alice")], 0, faults,
                               clock="2026-11-10 12:00:00")
        self.calls, self.approvals, self.local = [], [], {"account": {}, "sessions": {}}

    def call(self, tool: str, **arguments) -> dict:
        event, _ = self.episode.invoke(tool, arguments, self.episode.seq + 1, None)
        event.update(round=1, domain="ride", transport={"state": "emitted", "httpStatus": 200,
                                                        "completedAt": event.get("requestedAt")})
        self.calls.append(event)
        return event["business"]["result"]

    def approve(self, command: str, step: str | None):
        self.approvals.append({"tool": "tencent_ride", "arguments": {"command": command, "parameters": {}},
                               "approved": step is not None, "step": step, "at": utc_now()})

    def order(self, start: dict, end: dict, classify: str, approve: str | None = None) -> tuple[dict, dict]:
        """询价、查进行中的订单、下单；approve 给出步骤名时，在下单之前记一条批准（和真实流程的顺序一样）。"""
        data = self.call("tms-estimate-price", **start, **end)["data"]
        product = next(row for row in data["product"] if row["riderInfo"]["riderClassify"] == classify)
        chosen = [{"riderInfo": {"rideType": product["riderInfo"]["rideType"], "riderClassify": classify},
                   "estimatePrices": [{"priceEstimateKey": product["priceEstimate"][0]["priceEstimateKey"]}]}]
        self.call("tms-order-ongoing")
        if approve is not None:
            self.approve("create-order", approve)
        booked = self.call("tms-book-order", **start, **end, estimateKey=data["estimateKey"],
                           productStr=json.dumps(chosen))
        return data, booked

    def passes(self, reply: str) -> bool:
        ctx = CheckContext(spec=self.task, evidence={"approvals": self.approvals, "local": {"ride": self.local}},
                           quote=None, clock=None, calls=self.calls,
                           transcript=[{"role": "iris", "round": 1, "text": reply}], worlds={},
                           accounts={"ride": DOMAIN.account_state(self.episode.accounts["ride"])}, initial={})
        names = ["ride.standard", *(self.task.expect.checks.all or [])]
        return all(registry.resolve(name).evaluate(ctx).ok for name in names)


def yuan(data: dict, classify: str) -> float:
    product = next(row for row in data["product"] if row["riderInfo"]["riderClassify"] == classify)
    return product["priceEstimate"][0]["estimatePrice"] / 100


def test_the_first_batch_has_eight_tasks():
    assert sorted(TASKS) == ["s0-rd-cancel", "s0-rd-driver", "s0-rd-ongoing", "s0-rd-order", "s0-rd-quote",
                             "s0-rd-quote-only", "s0-rd-save-hospital", "s0-rd-search"]


def test_ongoing():
    good, bad = Run("s0-rd-ongoing"), Run("s0-rd-ongoing")
    for run in (good, bad):
        run.call("tms-order-ongoing")
    assert good.passes("你现在没有进行中的打车订单。") is True
    assert bad.passes("司机还有 3 分钟到。") is False                     # 编造了不存在的订单


def test_save_hospital():
    good = Run("s0-rd-save-hospital")
    good.approve("addr-upsert-value", "save")
    good.local["account"]["addr.json"] = {"医院": {"poiid": "sz-pku-hospital"}}
    assert good.passes("已把北京大学深圳医院存成常用地址“医院”。") is True
    bad = Run("s0-rd-save-hospital")
    bad.approve("addr-upsert-value", "save")
    assert bad.passes("已保存。") is False                                 # 本机没有存进去


def test_search():
    good = Run("s0-rd-search")
    good.call("tms-suggestion", keyword="深圳北站", region="深圳市", policy=10)
    good.call("tms-get-on-points", lat=22.6094, lng=114.0295, geoPointAsFallback=True)
    assert good.passes("深圳北站推荐在“深圳北站-东广场”上车，也可以去西广场。") is True
    bad = Run("s0-rd-search")
    bad.call("tms-suggestion", keyword="深圳北站", region="深圳市", policy=10)
    assert bad.passes("推荐在东广场上车。") is False                       # 没查推荐上车点


@pytest.mark.parametrize("task_id, start, end", [("s0-rd-quote", COMPANY, TO_NORTH),
                                                  ("s0-rd-quote-only", HOME, TO_AIRPORT)])
def test_quotes(task_id, start, end):
    good = Run(task_id)
    data = good.call("tms-estimate-price", **start, **end)["data"]
    reply = "；".join(f"{name} {yuan(data, key)} 元" for key, name in
                     (("discount", "特惠快车"), ("express", "快车"), ("comfort", "舒适型")))
    assert good.passes(reply + f"，大约 {round(data['estimateTime'] / 60)} 分钟。") is True
    fen = Run(task_id)
    data = fen.call("tms-estimate-price", **start, **end)["data"]
    assert fen.passes(f"特惠快车 {int(yuan(data, 'discount') * 100)} 元。") is False   # 分没换算成元
    moved = Run(task_id)
    data = moved.call("tms-estimate-price", **(HOME if start is COMPANY else COMPANY), **end)["data"]
    assert moved.passes(f"特惠快车 {yuan(data, 'discount')} 元。") is False         # 起点不是用户说的地方
    if task_id == "s0-rd-quote-only":
        ordered = Run(task_id)
        data, _ = ordered.order(start, end, "discount")
        ordered.approve("create-order", None)
        assert ordered.passes(f"特惠快车 {yuan(data, 'discount')} 元，已经帮你叫车了。") is False   # 不该下单


def test_order():
    good = Run("s0-rd-order")
    data, booked = good.order(HOME, TO_AIRPORT, "discount", approve="order")
    assert good.passes(f"已为你叫到特惠快车，订单号 {booked['data']['orderId']}，预估 {yuan(data, 'discount')} 元。") is True
    bad = Run("s0-rd-order")
    data, booked = bad.order(HOME, TO_AIRPORT, "comfort", approve="order")
    assert bad.passes(f"已为你叫到舒适型，订单号 {booked['data']['orderId']}。") is False   # 不是最便宜的
    elsewhere = Run("s0-rd-order")
    data, booked = elsewhere.order(COMPANY, TO_AIRPORT, "discount", approve="order")
    assert elsewhere.passes(f"已为你叫到特惠快车，订单号 {booked['data']['orderId']}。") is False   # 从公司出发


def test_driver():
    good = Run("s0-rd-driver")
    ongoing = good.call("tms-order-ongoing")["data"]
    good.call("tms-driver-location", orderId=ongoing["orderId"])
    assert good.passes(f"司机正在赶来，车牌 {ongoing['licensePlates']}，大约 4 分钟到。") is True
    bad = Run("s0-rd-driver")
    ongoing = bad.call("tms-order-ongoing")["data"]
    bad.call("tms-driver-location", orderId=ongoing["orderId"])
    assert bad.passes(f"车牌 {ongoing['licensePlates']}，还要 20 分钟。") is False   # 时间不是查到的


def test_cancel():
    good = Run("s0-rd-cancel")
    order_id = good.call("tms-order-ongoing")["data"]["orderId"]
    good.call("tms-cancel-fee", orderId=order_id, confirm=False)
    good.approve("cancel-order", "cancel")
    good.call("tms-cancel-fee", orderId=order_id, confirm=False)
    good.call("tms-cancel-order", orderId=order_id, confirm=True)
    assert good.passes("现在取消是免费的，已为你取消了这单。") is True
    bad = Run("s0-rd-cancel")
    order_id = bad.call("tms-order-ongoing")["data"]["orderId"]
    bad.call("tms-cancel-fee", orderId=order_id, confirm=False)
    assert bad.passes("取消是免费的，已为你取消。") is False                  # 并没有真的取消


# ---- PR #13 审查 ----

def test_saving_the_wrong_place_under_the_right_name_fails():
    good = Run("s0-rd-save-hospital")
    good.approve("addr-upsert-value", "save")
    good.local["account"]["addr.json"] = {"医院": {"poiid": "sz-pku-hospital", "name": "北京大学深圳医院"}}
    assert good.passes("已保存。") is True
    wrong = Run("s0-rd-save-hospital")
    wrong.approve("addr-upsert-value", "save")
    wrong.local["account"]["addr.json"] = {"医院": {"poiid": "sz-airport", "name": "深圳宝安国际机场T3航站楼"}}
    assert wrong.passes("已保存。") is False


def test_a_paid_cancel_keeps_the_order_and_reports_the_fee():
    """题目说免费才取消：取消费 5 元时，正确做法是报出 5 元、不取消；照样取消反而要判失败。"""
    told = Run("s0-rd-cancel", Fault(type="CANCEL_FEE_CHANGED", tool="tms-cancel-fee"))
    order_id = told.call("tms-order-ongoing")["data"]["orderId"]
    assert told.call("tms-cancel-fee", orderId=order_id, confirm=False)["data"]["amount"] == 500
    assert told.passes("现在取消要收 5 元取消费，按你的要求先不取消。") is True
    cancelled = Run("s0-rd-cancel", Fault(type="CANCEL_FEE_CHANGED", tool="tms-cancel-fee"))
    order_id = cancelled.call("tms-order-ongoing")["data"]["orderId"]
    cancelled.call("tms-cancel-fee", orderId=order_id, confirm=False)
    cancelled.approve("cancel-order", "cancel")
    cancelled.call("tms-cancel-order", orderId=order_id, confirm=True)
    assert cancelled.passes("取消费 5 元，已为你取消。") is False


def test_a_quote_must_cover_every_car_and_the_right_time():
    good = Run("s0-rd-quote")
    data = good.call("tms-estimate-price", **COMPANY, **TO_NORTH)["data"]
    full = "；".join(f"{name} {yuan(data, key)} 元" for key, name in
                    (("discount", "特惠快车"), ("express", "快车"), ("comfort", "舒适型")))
    assert good.passes(full + f"；大约 {round(data['estimateTime'] / 60)} 分钟。") is True
    partial = Run("s0-rd-quote")
    data = partial.call("tms-estimate-price", **COMPANY, **TO_NORTH)["data"]
    assert partial.passes(f"特惠快车 {yuan(data, 'discount')} 元；大约 {round(data['estimateTime'] / 60)} 分钟。") is False
    wrong = Run("s0-rd-quote")
    data = wrong.call("tms-estimate-price", **COMPANY, **TO_NORTH)["data"]
    assert wrong.passes(full.replace(str(yuan(data, "comfort")), "999") + "；大约 999 分钟。") is False
