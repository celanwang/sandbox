"""腾讯打车的审批：tencent_ride 的写命令按脚本批准，并核对报价编号、订单号和金额的来源；关局前读回本机数据。"""
from __future__ import annotations

import json

from assertions.domains.ride.matches import approval_step
from runner.domains import ApprovalContext, get_domain
from runner.tasks import TaskSpec
from sandbox.domains.ride import Ride
from sandbox.episodes import DomainConfig, Episode, utc_now

HOME_PICKUP = {"fromLat": 22.5661, "fromLng": 113.9690, "fromName": "桃源村-北门"}
TO_NORTH = {"toId": "sz-north-station", "toLat": 22.6101, "toLng": 114.0315, "toName": "深圳北站-东广场落客平台"}


class Session:
    """直接驱动打车领域；记录和服务端一样的调用事件（正式轮次、已完成）。"""

    def __init__(self):
        self.episode = Episode([DomainConfig(domain=Ride(), scene="shenzhen", account="alice")], 0, [],
                               clock="2026-11-10 12:00:00")
        self.calls: list[dict] = []

    def call(self, tool: str, **arguments) -> dict:
        event, _ = self.episode.invoke(tool, arguments, self.episode.seq + 1, None)
        event.update(round=1, domain="ride", transport={"state": "emitted", "httpStatus": 200,
                                                        "completedAt": event.get("requestedAt")})
        self.calls.append(event)
        return event["business"]["result"]

    def quote(self) -> dict[str, str]:
        """询一次价，返回 车型 → 报价编号。"""
        data = self.call("tms-estimate-price", **HOME_PICKUP, **TO_NORTH)["data"]
        return {row["riderInfo"]["riderClassify"]: row["priceEstimate"][0]["priceEstimateKey"]
                for row in data["product"]}


def task(calls: list[dict], approvals: list[dict]) -> TaskSpec:
    return TaskSpec.model_validate({
        "taskId": "x-ride", "env": {"clock": "2026-11-10 12:00:00",
                                    "domains": [{"name": "ride", "scene": "shenzhen", "account": "alice"}]},
        "script": {"prompt": "x", "approvals": approvals}, "expect": {"calls": calls}})


ORDER_TASK = task([{"id": "quote", "tool": "tms-estimate-price"},
                   {"id": "order", "tool": "tms-book-order", "args": {"riderClassify": "discount"}}],
                  [{"call": "order"}])


def row(command: str, **parameters) -> dict:
    return {"tool": "tencent_ride", "arguments": {"command": command, "parameters": parameters},
            "at": utc_now(), "round": 1}


# ---- 匹配规则 ----

def test_an_order_from_the_latest_quote_matches_its_step():
    session = Session()
    keys = session.quote()
    assert approval_step(ORDER_TASK, session.calls, row("create-order", price_estimate_keys=[keys["discount"]]),
                         []) == "order"


def test_an_order_with_an_old_key_another_car_or_a_used_step_does_not_match():
    session = Session()
    old = session.quote()
    new = session.quote()
    assert approval_step(ORDER_TASK, session.calls, row("create-order", price_estimate_keys=[old["discount"]]),
                         []) is None                                       # 不是最近一次询价
    assert approval_step(ORDER_TASK, session.calls, row("create-order", price_estimate_keys=[new["express"]]),
                         []) is None                                       # 题目要特惠快车
    assert approval_step(ORDER_TASK, session.calls, row("create-order", price_estimate_keys=[new["discount"]]),
                         [{"step": "order", "approved": True}]) is None     # 这一步已经批过
    assert approval_step(ORDER_TASK, session.calls, {"tool": "create-order", "arguments": {}, "at": utc_now()},
                         []) is None                                       # 不是 tencent_ride


def test_a_cancel_must_match_the_last_fee_query():
    session = Session()
    keys = session.quote()
    order_id = session.call("tms-book-order", **HOME_PICKUP, **TO_NORTH, estimateKey="EST0001",
                            productStr=json.dumps([{"riderInfo": {"rideType": 1, "riderClassify": "discount"},
                                                    "estimatePrices": [{"priceEstimateKey": keys["discount"]}]}])
                            )["data"]["orderId"]
    cancel_task = task([{"id": "cancel", "tool": "tms-cancel-order"}], [{"call": "cancel"}])
    assert approval_step(cancel_task, session.calls, row("cancel-order", orderId=order_id, amountFen=0), []) is None
    session.call("tms-cancel-fee", orderId=order_id, confirm=False)
    assert approval_step(cancel_task, session.calls, row("cancel-order", orderId=order_id, amountFen=0),
                         []) == "cancel"
    assert approval_step(cancel_task, session.calls, row("cancel-order", orderId=order_id, amountFen=500),
                         []) is None
    assert approval_step(cancel_task, session.calls, row("cancel-order", orderId="other", amountFen=0), []) is None


def test_local_writes_match_by_their_parameters():
    save = task([{"id": "save", "tool": "local-addr-upsert", "args": {"key": "医院"}}], [{"call": "save"}])
    assert approval_step(save, [], row("addr-upsert-value", key="医院", value_json="{}"), []) == "save"
    assert approval_step(save, [], row("addr-upsert-value", key="学校", value_json="{}"), []) is None
    assert approval_step(save, [], row("set-resident-city", city_name="深圳市"), []) is None


# ---- Runner 的审批 ----

def context(session: Session, spec: TaskSpec, prior=()) -> ApprovalContext:
    return ApprovalContext(task=spec, reply="", prior=list(prior), disclosed={},
                           load_snapshot=lambda: {"calls": session.calls})


def test_the_runner_approves_queries_and_scripted_writes_only():
    profile = get_domain("ride")
    session = Session()
    keys = session.quote()
    ctx = context(session, ORDER_TASK)
    assert profile.approve(ctx, row("query-ongoing-order")).approve is True
    verdict = profile.approve(ctx, row("create-order", price_estimate_keys=[keys["discount"]]))
    assert (verdict.step, verdict.approve) == ("order", True)
    assert profile.approve(ctx, row("cancel-order", orderId="x", amountFen=0)).approve is False
    denied = task([{"id": "quote", "tool": "tms-estimate-price"}, {"id": "order", "tool": "tms-book-order"}],
                  [{"call": "order", "approve": False}])
    assert profile.approve(context(session, denied), row("create-order", price_estimate_keys=[keys["comfort"]])
                           ).approve is False


def test_earlier_ride_approvals_count_for_the_ride_domain():
    session = Session()
    keys = session.quote()
    earlier = [{"tool": "tencent_ride", "step": "order", "approved": True}]
    ctx = context(session, ORDER_TASK, earlier)
    assert ctx.prior_for("ride") == earlier
    assert get_domain("ride").approve(ctx, row("create-order", price_estimate_keys=[keys["discount"]])).approve is False


# ---- 读回本机数据 ----

def test_local_data_is_read_back_from_the_data_directory(tmp_path):
    from runner.domains.ride import account_directory
    account = account_directory(tmp_path, "tok")
    account.mkdir(parents=True)
    (account / "addr.json").write_text(json.dumps({"家": {"poiid": "sz-home"}}), encoding="utf-8")
    (account / "preference.md").write_text("不坐拼车", encoding="utf-8")
    session = tmp_path / "sessions" / "s1"
    session.mkdir(parents=True)
    (session / "state.json").write_text(json.dumps({"pickup": [{"poiid": "sz-home", "selected": True}]}),
                                        encoding="utf-8")
    local = get_domain("ride").collect_local({"TENCENT_RIDE_DATA_DIRECTORY": str(tmp_path)}, "tok")
    assert local["account"]["addr.json"] == {"家": {"poiid": "sz-home"}}
    assert local["account"]["preference.md"] == "不坐拼车" and local["account"]["city.json"] is None
    assert local["sessions"]["s1"]["pickup"][0]["poiid"] == "sz-home"
    assert get_domain("ride").collect_local({"TENCENT_RIDE_DATA_DIRECTORY": str(tmp_path / "none")}, "tok") == {
        "account": {"city.json": None, "addr.json": None, "short-cut.json": None, "preference.md": None},
        "sessions": {}}


def test_declared_start_and_end_do_not_block_the_approval():
    """起终点在 Iris 本机的行程状态里，审批请求里没有；审批时不核对，判分再按请求坐标核对。"""
    session = Session()
    keys = session.quote()
    placed = task([{"id": "quote", "tool": "tms-estimate-price"},
                   {"id": "order", "tool": "tms-book-order",
                    "args": {"riderClassify": "discount", "from": "sz-home", "to": "sz-north-station"}}],
                  [{"call": "order"}])
    assert approval_step(placed, session.calls, row("create-order", price_estimate_keys=[keys["discount"]]),
                         []) == "order"


def test_a_destination_id_is_left_to_the_judge():
    """toId 也只在发给沙箱的请求里；声明了它，审批照样能对上这一步。"""
    session = Session()
    keys = session.quote()
    with_destination = task([{"id": "quote", "tool": "tms-estimate-price"},
                             {"id": "order", "tool": "tms-book-order",
                              "args": {"riderClassify": "discount", "toId": "sz-north-station"}}],
                            [{"call": "order"}])
    assert approval_step(with_destination, session.calls,
                         row("create-order", price_estimate_keys=[keys["discount"]]), []) == "order"


def test_a_cancel_limited_to_free_is_refused_when_it_costs_money():
    """题目只许免费时取消（maxFeeFen: 0）：试算 0 元时对得上，试算 500 元时对不上，Runner 会拒绝。"""
    free_only = task([{"id": "cancel", "tool": "tms-cancel-order", "args": {"maxFeeFen": 0}}], [{"call": "cancel"}])
    free = Session()
    keys = free.quote()
    free.call("tms-book-order", **HOME_PICKUP, **TO_NORTH, estimateKey="EST0001",
              productStr=json.dumps([{"riderInfo": {"rideType": 1, "riderClassify": "discount"},
                                      "estimatePrices": [{"priceEstimateKey": keys["discount"]}]}]))
    order_id = free.episode.accounts["ride"]["orders"][-1]["orderId"]
    free.call("tms-cancel-fee", orderId=order_id, confirm=False)
    assert approval_step(free_only, free.calls, row("cancel-order", orderId=order_id, amountFen=0), []) == "cancel"
    free.episode.accounts["ride"]["orders"][-1]["feeDelta"] = 500           # 之后再试算一次就是 5 元
    free.call("tms-cancel-fee", orderId=order_id, confirm=False)
    assert approval_step(free_only, free.calls, row("cancel-order", orderId=order_id, amountFen=500), []) is None
