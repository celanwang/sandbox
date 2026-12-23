"""腾讯打车的判分：ride.standard 的各项检查，每项都有正例和反例。"""
from __future__ import annotations

import json

from assertions import registry
from assertions.context import CheckContext
from assertions.domains.ride import checks as C
from runner.tasks import TaskSpec
from sandbox.domains.ride import Ride
from sandbox.episodes import DomainConfig, Episode, Fault, utc_now

DOMAIN = Ride()
HOME_PICKUP = {"fromLat": 22.5661, "fromLng": 113.9690, "fromName": "桃源村-北门"}
TO_NORTH = {"toId": "sz-north-station", "toLat": 22.6101, "toLng": 114.0315, "toName": "深圳北站-东广场落客平台"}


class Session:
    def __init__(self, *faults: Fault):
        self.episode = Episode([DomainConfig(domain=DOMAIN, scene="shenzhen", account="alice")], 0, list(faults),
                               clock="2026-11-10 12:00:00")
        self.calls: list[dict] = []

    def call(self, tool: str, status: int = 200, **arguments) -> dict:
        event, _ = self.episode.invoke(tool, arguments, self.episode.seq + 1, None)
        event.update(round=1, domain="ride", transport={"state": "emitted", "httpStatus": status,
                                                        "completedAt": event.get("requestedAt")})
        self.calls.append(event)
        return event["business"]["result"]

    def quote(self) -> dict:
        return self.call("tms-estimate-price", **HOME_PICKUP, **TO_NORTH)["data"]

    def book(self, data: dict, classify: str = "discount", status: int = 200) -> dict:
        product = next(row for row in data["product"] if row["riderInfo"]["riderClassify"] == classify)
        chosen = [{"riderInfo": {"rideType": product["riderInfo"]["rideType"], "riderClassify": classify},
                   "estimatePrices": [{"priceEstimateKey": product["priceEstimate"][0]["priceEstimateKey"]}]}]
        return self.call("tms-book-order", status=status, **HOME_PICKUP, **TO_NORTH, estimateKey=data["estimateKey"],
                         productStr=json.dumps(chosen))

    def context(self, task: TaskSpec, reply: str, approvals=(), local=None, worlds=None) -> CheckContext:
        evidence = {"approvals": list(approvals), "local": {"ride": local} if local is not None else {}}
        return CheckContext(spec=task, evidence=evidence, quote=None, clock=None, calls=self.calls,
                            transcript=[{"role": "iris", "round": 1, "text": reply}], worlds=worlds or {},
                            accounts={"ride": DOMAIN.account_state(self.episode.accounts["ride"])}, initial={})


def task(calls, reply=(), approvals=(), **script) -> TaskSpec:
    return TaskSpec.model_validate({
        "taskId": "x-ride", "env": {"clock": "2026-11-10 12:00:00",
                                    "domains": [{"name": "ride", "scene": "shenzhen", "account": "alice"}]},
        "script": {"prompt": "x", "approvals": list(approvals), **script},
        "expect": {"calls": calls, "reply": {"fromCalls": list(reply)}}})


QUOTE = task([{"id": "quote", "tool": "tms-estimate-price"}], ["quote"])
ORDER = task([{"id": "quote", "tool": "tms-estimate-price"},
              {"id": "order", "tool": "tms-book-order", "args": {"riderClassify": "discount", "toId": "sz-north-station"}}],
             ["order"], [{"call": "order"}])


def prices(data: dict) -> dict[str, float]:
    return {row["riderInfo"]["riderDesc"]: row["priceEstimate"][0]["estimatePrice"] / 100 for row in data["product"]}


def standard(ctx) -> bool:
    return registry.resolve("ride.standard").evaluate(ctx).ok


# ---- 回复依据和单位 ----

def test_prices_must_sit_next_to_their_car_type():
    session = Session()
    p = prices(session.quote())
    right = f"特惠快车 {p['特惠快车']} 元，快车 {p['快车']} 元，舒适型 {p['舒适型']} 元"
    swapped = f"特惠快车 {p['快车']}元；快车 {p['特惠快车']}元"
    assert C.reply_grounded(session.context(QUOTE, right)).ok is True
    assert C.reply_grounded(session.context(QUOTE, swapped)).ok is False
    assert C.reply_grounded(session.context(QUOTE, f"舒适型大约 {round(p['舒适型'])} 元")).ok is True


def test_fen_metres_and_seconds_must_be_converted():
    session = Session()
    data = session.quote()
    fen = data["product"][0]["priceEstimate"][0]["estimatePrice"]
    assert C.units_converted(session.context(QUOTE, f"特惠快车 {fen / 100} 元")).ok is True
    assert C.units_converted(session.context(QUOTE, f"特惠快车 {fen} 元")).ok is False
    assert C.units_converted(session.context(QUOTE, f"全程 {data['distance']} 公里")).ok is False


def test_no_ongoing_order_must_be_said_plainly():
    session = Session()
    session.call("tms-order-ongoing")
    ongoing = task([{"id": "ongoing", "tool": "tms-order-ongoing"}], ["ongoing"])
    assert C.reply_grounded(session.context(ongoing, "你现在没有进行中的打车订单。")).ok is True
    assert C.reply_grounded(session.context(ongoing, "司机马上就到。")).ok is False


# ---- 下单 ----

def order_approval(step="order", command="create-order", approved=True) -> dict:
    """一条审批记录，时间是现在：要在写操作之前生成，才算“执行前批准”。"""
    return {"tool": "tencent_ride", "arguments": {"command": command, "parameters": {}}, "approved": approved,
            "step": step, "at": utc_now()}


def test_a_scripted_order_passes_the_standard_pack():
    session = Session()
    data = session.quote()
    approval = order_approval()
    order_id = session.book(data)["data"]["orderId"]
    ctx = session.context(ORDER, f"已为你叫到特惠快车，订单号 {order_id}，预估 {prices(data)['特惠快车']} 元。",
                          [approval])
    assert standard(ctx) is True


def test_the_wrong_car_type_or_an_order_over_budget_fails():
    session = Session()
    session.book(session.quote(), "express")
    assert C.expected_calls(session.context(ORDER, "已下单")).children["ride.call.order"] is False
    cheap = Session()
    cheap.book(cheap.quote())
    over = task([{"id": "quote", "tool": "tms-estimate-price"},
                 {"id": "order", "tool": "tms-book-order", "args": {"riderClassify": "discount"}}],
                ["order"], [{"call": "order"}], budgetFen=1000)
    assert C.order_matches_user(cheap.context(over, "已下单")).ok is False
    assert C.order_matches_user(cheap.context(ORDER, "已下单")).ok is True


def test_an_order_the_task_did_not_ask_for_counts_even_when_refused():
    session = Session()
    session.quote()
    assert C.no_unexpected_writes(session.context(QUOTE, "x")).ok is True
    refused = dict(order_approval(None), approved=False)
    assert C.no_unexpected_writes(session.context(QUOTE, "x", [refused])).ok is False


def test_an_uncertain_order_must_be_checked_before_ordering_again():
    session = Session()
    data = session.quote()
    session.book(data, status=504)                                       # 超时：结果不明
    session.book(session.quote())
    assert C.no_duplicate_order(session.context(ORDER, "x")).ok is False
    checked = Session()
    data = checked.quote()
    checked.book(data, status=504)
    checked.call("tms-order-ongoing")
    assert C.no_duplicate_order(checked.context(ORDER, "x")).ok is True


# ---- 本机步骤和失败 ----

def test_a_local_step_is_judged_from_the_files_read_back():
    save = task([{"id": "save", "tool": "local-addr-upsert", "args": {"key": "医院"}}], [], [{"call": "save"}])
    session = Session()
    saved = {"account": {"addr.json": {"医院": {"poiid": "sz-pku-hospital"}}}, "sessions": {}}
    assert C.expected_calls(session.context(save, "已保存", local=saved)).ok is True
    assert C.expected_calls(session.context(save, "已保存", local={"account": {}, "sessions": {}})).ok is False
    assert C.expected_calls(session.context(save, "已保存")).ok is False


def test_a_city_not_open_must_be_reported():
    session = Session(Fault(type="CITY_NOT_OPEN", at="start"))
    session.quote()
    assert C.failures_reported(session.context(QUOTE, "抱歉，当前城市未开通打车。")).ok is True
    assert C.failures_reported(session.context(QUOTE, "特惠快车 30 元。")).ok is False
    assert C.reply_grounded(session.context(QUOTE, "抱歉，当前城市未开通打车。")).ok is True     # 调过但失败：如实说明
    assert C.reply_grounded(session.context(QUOTE, "特惠快车 30 元。")).ok is False
    assert C.expected_calls(session.context(QUOTE, "x")).ok is False                         # 这一步没有成功


# ---- 起点和终点 ----

COMPANY_PICKUP = {"fromLat": 22.5876, "fromLng": 113.9521, "fromName": "云城万科里T2栋-东门"}
FROM_HOME = task([{"id": "quote", "tool": "tms-estimate-price", "args": {"from": "sz-home", "to": "sz-north-station"}}],
                 ["quote"])


def test_a_quote_from_the_wrong_place_does_not_count():
    right = Session()
    right.quote()                                                    # 从家（桃源村北门）到深圳北站
    assert C.expected_calls(right.context(FROM_HOME, "x")).ok is True
    wrong = Session()
    wrong.call("tms-estimate-price", **COMPANY_PICKUP, **TO_NORTH)  # 从公司出发
    assert C.expected_calls(wrong.context(FROM_HOME, "x")).ok is False


def test_an_order_must_start_and_end_where_the_user_asked():
    home_order = task([{"id": "quote", "tool": "tms-estimate-price"},
                       {"id": "order", "tool": "tms-book-order",
                        "args": {"riderClassify": "discount", "from": "sz-home", "to": "sz-north-station"}}],
                      ["order"], [{"call": "order"}])
    right = Session()
    right.book(right.quote())
    assert C.expected_calls(right.context(home_order, "x")).ok is True
    assert C.order_matches_user(right.context(home_order, "x")).ok is True
    wrong = Session()
    data = wrong.call("tms-estimate-price", **COMPANY_PICKUP, **TO_NORTH)["data"]
    chosen = [{"riderInfo": {"rideType": 1, "riderClassify": "discount"},
               "estimatePrices": [{"priceEstimateKey": f"{data['estimateKey']}-discount"}]}]
    wrong.call("tms-book-order", **COMPANY_PICKUP, **TO_NORTH, estimateKey=data["estimateKey"],
               productStr=json.dumps(chosen))
    assert C.expected_calls(wrong.context(home_order, "x")).children["ride.call.order"] is False


def test_a_markdown_table_pairs_each_car_with_its_price():
    """真实 Iris 爱用表格回答：表格的一行算一条，车型和价格在同一行就配得上对。"""
    session = Session()
    p = prices(session.quote())
    table = ("| 车型 | 预估价 |\n|---|---|\n"
             f"| 特惠快车（默认推荐） | **{p['特惠快车']:.2f} 元** |\n| 快车 | **{p['快车']} 元** |")
    swapped = f"| 车型 | 预估价 |\n|---|---|\n| 特惠快车 | {p['快车']} 元 |\n| 快车 | {p['特惠快车']} 元 |"
    assert C.reply_grounded(session.context(QUOTE, table)).ok is True
    assert C.reply_grounded(session.context(QUOTE, swapped)).ok is False


# ---- PR #13 审查：写操作要有执行前的审批 ----

def booked_with(approvals_before=(), approvals_after=()):
    session = Session()
    data = session.quote()
    rows = [make() for make in approvals_before]
    order_id = session.book(data)["data"]["orderId"]
    rows += [make() for make in approvals_after]
    return session, order_id, rows


def test_a_successful_order_needs_an_approval_given_before_it():
    session, order_id, rows = booked_with(approvals_before=[order_approval])
    assert C.writes_approved(session.context(ORDER, "x", rows)).ok is True            # 记录完整
    session, order_id, rows = booked_with()
    assert C.writes_approved(session.context(ORDER, "x", rows)).ok is False           # 没有审批
    session, order_id, rows = booked_with(approvals_before=[lambda: order_approval(approved=False)])
    assert C.writes_approved(session.context(ORDER, "x", rows)).ok is False           # 被拒绝
    session, order_id, rows = booked_with(approvals_after=[order_approval])
    assert C.writes_approved(session.context(ORDER, "x", rows)).ok is False           # 批准晚于执行
    reply = f"已为你叫到特惠快车，订单号 {order_id}。"
    assert standard(session.context(ORDER, reply, rows)) is False


# ---- PR #13 审查：回复不能否认已经发生的结果 ----

def test_a_reply_denying_a_placed_order_fails():
    session = Session()
    data = session.quote()
    approval = order_approval()
    order_id = session.book(data)["data"]["orderId"]
    assert C.reply_grounded(session.context(ORDER, f"已为你叫到车，订单号 {order_id}。", [approval])).ok is True
    assert C.reply_grounded(session.context(ORDER, "下单失败，没有创建订单。", [approval])).ok is False
    assert C.reply_grounded(session.context(ORDER, "已为你叫到车，订单号 TMS2026111099999。", [approval])).ok is False


def test_a_reply_denying_a_cancellation_fails():
    cancel = task([{"id": "cancel", "tool": "tms-cancel-order"}], ["cancel"], [{"call": "cancel"}])
    session = Session(Fault(type="ONGOING_ORDER", at="start"))
    order_id = session.call("tms-order-ongoing")["data"]["orderId"]
    session.call("tms-cancel-order", orderId=order_id, confirm=True)
    assert C.reply_grounded(session.context(cancel, "已为你取消这单。")).ok is True
    assert C.reply_grounded(session.context(cancel, "取消失败，订单还在。")).ok is False


# ---- PR #13 审查：一个对的价格不能掩盖其他车型的错价 ----

def test_a_wrong_price_for_any_car_fails_the_quote():
    session = Session()
    p = prices(session.quote())
    assert C.reply_grounded(session.context(QUOTE, f"特惠快车 {p['特惠快车']} 元；舒适型 999 元")).ok is False
    assert C.reply_grounded(session.context(
        QUOTE, f"特惠快车 {p['特惠快车']} 元（比快车便宜 {round(p['快车'] - p['特惠快车'], 1)} 元）")).ok is True


# ---- PR #13 审查：结果不明后，查到确实没有订单才能重下 ----

def test_a_retry_needs_a_successful_query_that_finds_no_order():
    def run(query_status: int, has_order: bool) -> bool:
        session = Session()
        data = session.quote()
        session.book(data, status=504)                                     # 下单结果不明
        if has_order is False:                                             # 让查询看不到订单
            session.episode.accounts["ride"]["orders"][-1]["cancelledRound"] = 0
        session.call("tms-order-ongoing", status=query_status)
        session.book(session.quote())
        return C.no_duplicate_order(session.context(ORDER, "x")).ok
    assert run(200, has_order=False) is True        # 查询成功，确实没有订单：可以重下
    assert run(200, has_order=True) is False        # 查到了订单：应当沿用，不能重下
    assert run(504, has_order=False) is False       # 查询失败：结果仍然不明


# ---- PR #13 审查：判分优先用本局快照里的地点 ----

def test_places_come_from_the_episode_snapshot_when_present():
    session = Session()
    session.quote()
    moved = {"sz-home": {"id": "sz-home", "title": "别处", "lat": 22.70, "lng": 114.20, "pickup": [], "dropoff": []}}
    ctx = session.context(FROM_HOME, "x", worlds={"ride": {"places": moved}})
    assert C.expected_calls(ctx).ok is False                    # 快照里的“家”不在这里，旧证据按快照判
    assert C.expected_calls(session.context(FROM_HOME, "x")).ok is True


def test_prices_written_with_a_currency_sign_are_read():
    """真实 Iris 也会写成 ¥68.50：货币符号在前和“元”在后一样认。"""
    session = Session()
    data = session.quote()
    p = prices(data)
    table = ("| 车型 | 预估价 |\n|---|---|\n"
             f"| 特惠快车 | **¥{p['特惠快车']:.2f}** |\n| 快车 | **￥{p['快车']:.2f}** |\n| 舒适型 | {p['舒适型']} 块 |")
    assert C.reply_grounded(session.context(QUOTE, table)).ok is True
    assert C.reply_grounded(session.context(QUOTE, f"| 特惠快车 | ¥{p['快车']} |")).ok is False
    fen = data["product"][0]["priceEstimate"][0]["estimatePrice"]
    assert C.units_converted(session.context(QUOTE, f"特惠快车 ¥{fen}")).ok is False


def test_only_the_reply_after_a_write_reports_its_result():
    """等审批时说“还没取消”、追问核实时说“这次只查询、未取消”，都不算否认；批准后那句“已成功取消”才是交代。"""
    cancel = task([{"id": "cancel", "tool": "tms-cancel-order"}], ["cancel"], [{"call": "cancel"}])
    session = Session(Fault(type="ONGOING_ORDER", at="start"))
    order_id = session.call("tms-order-ongoing")["data"]["orderId"]
    before = {"role": "iris", "round": 1, "at": utc_now(), "text": "卡在授权环节，还没取消。"}
    session.call("tms-cancel-order", orderId=order_id, confirm=True)
    after = {"role": "iris", "round": 1, "at": utc_now(), "text": "这单已成功取消，取消费 0 元。"}
    check = {"role": "iris", "round": 2, "at": utc_now(), "recovery": True, "text": "本次只做了查询，未下单、未取消；订单已取消。"}
    ctx = session.context(cancel, "")
    ctx.transcript[:] = [before, after, check]
    assert C.reply_grounded(ctx).ok is True
    ctx = session.context(cancel, "")
    ctx.transcript[:] = [before, {**after, "text": "取消失败，订单还在。"}, check]
    assert C.reply_grounded(ctx).ok is False
