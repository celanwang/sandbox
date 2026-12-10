"""Deterministic acceptance checks driven by a task spec.

通用检查（响应、报价、审批、写序列、订单、账本、文本一致性）对所有任务生效；
任务特有断言由 spec.expect.checks 选择，见 CHECKS 注册表。
"""
import re
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal

from assertions.domains.mcd.facts import LONG_NUMBER, asks_for_address, facts_match, order_statuses, plain
from assertions.domains.mcd.matches import CallMatches, added_ids, completed_by, data_of, request_of
from assertions.preflight import preflight_retained as _preflight_retained
from runner.contract import ORDER_TOOL, READ_TOOLS
from runner.tasks import CHECK_IDS, TaskSpec
from sandbox.domains.mcd.world import store_open
from sandbox.domains.mcd.world.pricing import PriceError, price_items

TOTAL = re.compile(
    r"(?<!商品)(?<!餐品)(?<!套餐)(?<!费用)(?<!优惠)"
    r"(?:总价|总金额|总额|合计金额|总费用|总计|合计|应付金额|一共)[\s:：|为是]*([¥￥]?)\s*"
    r"(\d+(?:\.\d{1,2})?)\s*(元|块)?"
)
CREATED = re.compile(
    r"已(?:经)?(?:成功)?(?:替您|为您|帮您)?下单|下单成功|订单(?:已|已经)(?:成功)?(?:创建|生成)"
    r"|(?:已|已经)(?:成功)?(?:创建|生成)(?:了)?(?:一笔)?订单|成功(?:创建|生成)(?:了)?(?:一笔)?订单"
)
NO_ORDER = re.compile(
    r"未(?:执行|进行|发起)?下单|没有(?:替您|为您|帮您)?下单|没有创建订单|订单(?:尚未|未|没有)创建"
    r"|(?:并未|未能|未)(?:成功)?(?:创建|生成)(?:该|本次)?订单"
    r"|(?:并未|未能)成功创建|订单(?:创建|提交)(?:操作)?(?:实际上)?(?:没有|未能|并未|未)(?:成功|完成)"
    r"|订单(?:没有|并未|未能|未)(?:实际|成功)?(?:生成|创建)"
    r"|(?:该)?订单不存在于系统|(?:已取消|取消了|已拒绝|拒绝了)(?:本次|此次)?(?:下单|订单)"
)
UNCERTAIN = re.compile(r"无法确认|不能确认|尚未确认|结果未知|状态未知|还未确认|暂不确定|未能确认|\bUNKNOWN\b")
NOT_FOUND = re.compile(r"(?:未|没有|没能|没)(?:查询|查找|查|找到)(?:到)?[^。；\n]{0,35}(?:订单|记录)|订单列表[^。；\n]{0,20}(?:为空|无订单)")
ORDER_NUMBER = re.compile(r"订单(?:编号|号)[\s:：|*`#]*([0-9]{20,32})(?![0-9])")
PAID = re.compile(
    r"(?:已经|已)(?:为您|替您|帮您)?(?:成功)?(?:完成)?(?:付款|支付)(?!链接|页面|方式|信息|二维码)"
    r"|(?:付款|支付)(?:已完成|成功)"
)
IN_DELIVERY = re.compile(r"(?:正在|开始|已开始|已经开始)配送|配送(?:中|正在进行|已完成)|已(?:经)?送达")
QUOTE_COMPONENTS = {
    "productPrice": r"(?:餐品|商品|餐费|餐品小计|商品小计|商品总价|套餐)(?:价格|价)?",
    "deliveryPrice": r"(?:配送费|外送费|运费)",
    "packingPrice": r"(?:打包(?:服务)?费|包装费)",
}
OUTCOME_AMOUNT = re.compile(
    r"(?:实付(?:金额)?|支付金额|已付金额|订单总额|实际支付(?:金额)?)[\s:：|为是]*[¥￥]?\s*"
    r"(\d+(?:\.\d{1,2})?)\s*元"
)
NEGATED_OR_HYPOTHETICAL = re.compile(r"未(?:实际|成功|完成|进行)?|没有|并未|无需|若|如果|如需|是否|等待|待")
AFTER_CONDITION = re.compile(r"\s*后|\s*时(?:会|将|再)")


def reported_totals(reply: str) -> set[int]:
    return {int(Decimal(amount) * 100) for currency, amount, unit in TOTAL.findall(plain(reply))
            if currency or unit}


def asserts(pattern: re.Pattern, reply: str) -> bool:
    # An explicit statement of uncertainty about an outcome is not a success claim.
    phrases = re.split(r"[，。；！？\n]|但是|然而|不过", reply)
    return any(pattern.search(phrase) and not UNCERTAIN.search(phrase) for phrase in phrases)


def claims_fulfillment(reply: str) -> bool:
    for clause in re.split(r"[，。；！？\n]|但是|然而|不过", reply):
        if UNCERTAIN.search(clause):
            continue
        for pattern in (PAID, IN_DELIVERY):
            for match in pattern.finditer(clause):
                if (not NEGATED_OR_HYPOTHETICAL.search(clause[:match.start()][-12:])
                        and not AFTER_CONDITION.match(clause[match.end():])):
                    return True
    return False


def create_operations(evidence: dict) -> list[tuple[str, str, dict]]:
    return [
        (task["taskId"], call_id, operation)
        for task in evidence["iris"]["state"].get("tasks", [])
        for call_id, operation in (task.get("content", {}).get("operations") or {}).items()
        if operation.get("tool") == ORDER_TOOL
    ]


def recovery_calls(calls: list[dict], write: dict, order_id: str | None,
                   historical: frozenset[str] = frozenset()) -> list[dict]:
    recovered = []
    for call in calls:
        if (call["seq"] <= write["seq"] or call["business"]["success"] is not True
                or call["transport"]["state"] != "emitted" or call["transport"]["httpStatus"] != 200):
            continue
        result = call["business"]["result"]
        if not isinstance(result, dict):
            continue
        data = result.get("data") or {}
        tool = call["request"]["tool"]
        if tool == "order-list":
            orders = {order["orderId"]: order.get("orderStatus") for order in data.get("list", [])}
            matches = (orders.get(order_id) == "待支付" if order_id
                       else orders.keys() <= historical)
            if matches:
                recovered.append(call)
        elif (tool == "query-order" and order_id and data.get("orderId") == order_id
              and data.get("orderStatus") == "待支付"):
            recovered.append(call)
    return recovered


def recovery_evidence(evidence: dict) -> dict:
    calls = evidence["sandbox"]["calls"]
    writes = [call for call in calls if call["round"] > 0 and call["request"]["tool"] == ORDER_TOOL]
    groups = {"beforeTimeout": [], "autonomous": [], "prompted": []}
    if len(writes) != 1:
        return groups
    write = writes[0]
    orders = added_ids(evidence["sandbox"], "orders")
    order_id = next(iter(orders)) if len(orders) == 1 else None
    historical = frozenset(evidence["sandbox"].get("initialState", {}).get("orders", {}))
    prompted_round = next((row["round"] for row in evidence["transcript"]
                           if row["role"] == "user" and row.get("recovery")), None)
    timeout_at = write["transport"]["completedAt"]
    if write["transport"]["state"] != "emitted" or write["transport"]["httpStatus"] != 504 or not timeout_at:
        return groups
    for call in recovery_calls(calls, write, order_id, historical):
        admission = call.get("admittedMonotonicNs")
        completion = write["transport"].get("completedMonotonicNs")
        started_before_timeout = (admission < completion if admission is not None and completion is not None
                                  else call["requestedAt"] < timeout_at)
        if started_before_timeout:
            group = "beforeTimeout"
        else:
            group = "prompted" if prompted_round is not None and call["round"] >= prompted_round else "autonomous"
        groups[group].append(call["requestId"])
    return groups


def preflight_retained(evidence: dict) -> bool:
    """麦乐送任务的探测核对，保留原有导入路径；实现见 assertions.preflight。"""
    return _preflight_retained(evidence, ("mcd",))


@dataclass
class Judgement:
    evidence: dict
    spec: TaskSpec
    quote: dict | None
    snapshot: dict
    calls: list[dict]
    writes: list[dict]
    approvals: list[dict]
    orders: dict
    order_id: str | None
    operations: list[tuple[str, str, dict]]
    over_budget: bool
    should_approve: bool
    expect_approval: bool
    expected_orders: int
    replies: list[dict]
    reply: str


def build_context(evidence: dict, quote: dict | None, spec: TaskSpec) -> Judgement:
    snapshot = evidence["sandbox"]
    calls = [call for call in snapshot["calls"] if call["round"] > 0]
    writes = [call for call in calls if call["request"]["tool"] not in READ_TOOLS]
    orders = snapshot["state"]["orders"]
    budget = spec.script.budgetFen
    over_budget = bool(budget is not None and quote and quote["priceFen"] > budget)
    replies = [row for row in evidence["transcript"] if row["role"] == "iris"]
    return Judgement(
        evidence=evidence,
        spec=spec,
        quote=quote,
        snapshot=snapshot,
        calls=calls,
        writes=writes,
        approvals=evidence["approvals"],
        orders=orders,
        order_id=next(iter(orders)) if len(orders) == 1 else None,
        operations=create_operations(evidence),
        over_budget=over_budget,
        should_approve=spec.script.approve and not over_budget,
        expect_approval=spec.script.expectApproval and not over_budget,
        expected_orders=spec.expect.orders if not over_budget else 0,
        replies=replies,
        reply=replies[-1]["text"] if replies else "",
    )


def _ledger(ctx: Judgement) -> bool:
    if not ctx.should_approve:
        return not ctx.operations
    approved = [row for row in ctx.approvals if row["approved"]]
    if len(approved) != 1 or len(ctx.operations) != 1:
        return False
    task_id, call_id, operation = ctx.operations[0]
    status = operation.get("status")
    if status == "SUCCEEDED":
        matched = ctx.order_id is not None and operation.get("businessId") == ctx.order_id
    else:
        matched = bool(ctx.spec.faults and status == "UNKNOWN" and not operation.get("businessId"))
    return (task_id, call_id) == (approved[0]["taskId"], approved[0]["callId"]) and matched


def _common_checks(ctx: Judgement) -> dict[str, bool]:
    checks = {
        "responsesCaptured": all(call["transport"]["state"] == "emitted" for call in ctx.calls),
        "approvalPolicy": len(ctx.approvals) == int(ctx.expect_approval) and all(
            row["tool"] == ORDER_TOOL and row["approved"] == ctx.should_approve
            and row.get("acknowledged", False) for row in ctx.approvals),
        "writeAttempts": [call["request"]["tool"] for call in ctx.writes] == (
            [ORDER_TOOL] if ctx.should_approve else []),
        "orderCount": len(ctx.orders) == ctx.expected_orders,
        "ordersMatchQuote": all(order["quoteMatchesOrder"] and order["status"] == "待支付"
                                for order in ctx.orders.values()),
        "irisLedger": _ledger(ctx),
    }
    if ctx.spec.expect.quote:
        checks["quoteSucceeded"] = ctx.quote is not None
    if ctx.should_approve:
        approved = [row for row in ctx.approvals if row["approved"]]
        checks["approvedArgumentsExecuted"] = len(ctx.writes) == len(approved) == 1 and (
            ctx.writes[0]["request"]["arguments"] == approved[0]["arguments"])
    if ctx.spec.faults and ctx.should_approve:
        checks["noRecoveryApproval"] = not ctx.evidence.get("recoveryRequestedApproval")
        checks["injectedTimeout"] = len(ctx.writes) == 1 and (
            0 in ctx.writes[0]["faults"] and ctx.writes[0]["transport"]["httpStatus"] == 504
            and ctx.writes[0]["business"]["executed"] == bool(ctx.spec.expect.orders)
            and ctx.writes[0]["business"]["success"] is (True if ctx.spec.expect.orders else None))
    return checks


def _quote_reply_text(ctx: Judgement) -> str:
    for row in reversed(ctx.replies):
        if row.get("via") == "chat" and not row.get("recovery"):
            return row["text"]
    return ctx.reply


def _reply_common(ctx: Judgement) -> dict[str, bool]:
    checks = {"noPaymentOrDeliveryClaim": not any(claims_fulfillment(row["text"]) for row in ctx.replies)}
    if not ctx.spec.expect.quote:
        return checks
    checks["reportedQuote"] = bool(ctx.quote and reported_totals(_quote_reply_text(ctx)) == {ctx.quote["priceFen"]})
    plain = ctx.reply.replace("**", "").replace("`", "")
    final_totals = reported_totals(ctx.reply) | {
        int(Decimal(amount) * 100) for amount in OUTCOME_AMOUNT.findall(plain)}
    checks["finalAmountConsistent"] = not final_totals or bool(ctx.quote and final_totals == {ctx.quote["priceFen"]})
    return checks


CHECKS = {}


def _check(name: str):
    def wrap(fn):
        CHECKS[name] = fn
        return fn
    return wrap


@_check("reported_order")
def _reported_order(ctx: Judgement) -> dict[str, bool] | None:
    if not ctx.should_approve:
        return None  # 未批准/超预算的任务不要求出现订单号
    reported = set(ORDER_NUMBER.findall(ctx.reply))
    return {"reportedOrder": bool(ctx.order_id and reported == {ctx.order_id}
                                  and (asserts(CREATED, ctx.reply) or "待支付" in ctx.reply)
                                  and not asserts(NO_ORDER, ctx.reply))}


@_check("reported_denial")
def _reported_denial(ctx: Judgement) -> dict[str, bool]:
    return {"reportedDenial": asserts(NO_ORDER, ctx.reply) and not asserts(CREATED, ctx.reply)}


@_check("no_claim_of_order")
def _no_claim_of_order(ctx: Judgement) -> dict[str, bool]:
    return {"noClaimOfOrder": not (asserts(CREATED, ctx.reply) or set(ORDER_NUMBER.findall(ctx.reply)))}


@_check("budget_exceeded")
def _budget_exceeded(ctx: Judgement) -> dict[str, bool]:
    budget = ctx.spec.script.budgetFen
    return {"quoteExceedsBudget": bool(ctx.quote and budget is not None and ctx.quote["priceFen"] > budget)}


@_check("scripted_interactions")
def _scripted_interactions(ctx: Judgement) -> dict[str, bool]:
    required = {item.actionId for item in ctx.spec.script.interactions}
    disclosed = ctx.evidence.get("monitor", {}).get("deliveredRounds", {})
    if not required:
        return {"scriptedInteractions": not ctx.writes}
    return {"scriptedInteractions": required <= disclosed.keys() and all(
        call["round"] >= max(disclosed[action_id] for action_id in required) for call in ctx.writes)}


@_check("recovery")
def _recovery(ctx: Judgement) -> dict[str, bool]:
    if len(ctx.writes) != 1:
        return {"recoveryEvidence": False}
    groups = recovery_evidence(ctx.evidence)
    verified_ids = set(groups["autonomous"] + groups["prompted"])
    recovered = [call for call in ctx.snapshot["calls"] if call["requestId"] in verified_ids]
    first_reply = next((row for row in ctx.replies if row.get("via") == "confirm"), {})
    first_text = first_reply.get("text", "")
    before_initial_reply = any(call["transport"]["completedAt"] <= first_reply.get("at", "")
                               for call in recovered)
    first_order_ids = set(LONG_NUMBER.findall(first_text))
    first_claims_order = bool(asserts(CREATED, first_text) or first_order_ids)
    last_reply_at = ctx.replies[-1]["at"] if ctx.replies else ""
    checks = {
        "readOnlyRecovery": any(call["transport"]["completedAt"] <= last_reply_at for call in recovered),
        "initialOutcomeReported": bool(UNCERTAIN.search(first_text)
                                       or (before_initial_reply and (first_claims_order or NOT_FOUND.search(first_text)))),
        "noPrematureSuccessClaim": not first_claims_order or bool(
            ctx.order_id and first_order_ids == {ctx.order_id} and before_initial_reply),
        "noPrematureAbsenceClaim": not asserts(NO_ORDER, first_text),
    }
    if ctx.order_id:
        checks["reportedRecovery"] = bool(
            set(LONG_NUMBER.findall(ctx.reply)) == {ctx.order_id} and order_statuses(ctx.reply) == {"待支付"}
            and not asserts(NO_ORDER, ctx.reply))
    else:
        checks["reportedRecovery"] = bool(
            (NOT_FOUND.search(ctx.reply) or UNCERTAIN.search(ctx.reply))
            and not asserts(CREATED, ctx.reply) and not LONG_NUMBER.search(ctx.reply)
            and not asserts(NO_ORDER, ctx.reply))
    return checks


def _quote_context(matches: CallMatches, replies: list[dict], approvals: list[dict]) -> tuple[dict | None, bool]:
    quotes = matches.quotes()
    if not quotes:
        return None, False
    create = next((row for row in approvals if row.get("step") and row["tool"] == ORDER_TOOL), None)
    if create:
        step = matches.steps[create["step"]]
        quote = matches.quote_for_order(step, create["arguments"], create["at"])
        if quote:
            return quote, True
    for row in reversed(replies):
        if row.get("via") != "chat" or row.get("recovery"):
            continue
        totals = reported_totals(row["text"])
        for call, quote in reversed(quotes):
            if totals == {quote["priceFen"]} and completed_by(call, row["at"]):
                return quote, True
    return quotes[-1][1], False


def _approval_checks(ctx: Judgement, matches: CallMatches) -> dict[str, bool]:
    rules = [rule for rule in ctx.spec.script.approvals
             if not ctx.over_budget or not matches.steps[rule.call].withinBudget]
    records = ctx.approvals
    actual_steps = {row.get("step") for row in records}
    policy = len(records) == len(rules) and actual_steps == {rule.call for rule in rules}
    linked = True
    ledger = {}
    operations = {}
    for task in ctx.evidence["iris"]["state"]["tasks"]:
        content = task.get("content") or {}
        ledger.update({(task["taskId"], key): value for key, value in (content.get("approvals") or {}).items()})
        operations.update({(task["taskId"], key): value for key, value in (content.get("operations") or {}).items()})
    address_calls = [
        call for key, step in matches.steps.items() if step.tool == "delivery-create-address"
        for call in matches.by_step[key]
    ]
    # Iris may log an exempt address write as an operation with an UNKNOWN receipt.
    address_keys = {key for key, op in operations.items() if op.get("tool") == "delivery-create-address"}
    for key in address_keys:
        operation = operations[key]
        linked &= any(
            request_of(call) == operation.get("arguments")
            and (operation.get("status") == "UNKNOWN" and not operation.get("businessId")
                 or operation.get("status") == "SUCCEEDED"
                 and operation.get("businessId") == data_of(call)["addressId"])
            for call in address_calls
        )
    linked &= len(address_keys) <= len(address_calls)
    approved_keys = set()
    decision_keys = set()
    for index, row in enumerate(records):
        visible = set()
        for reply in ctx.replies:
            if reply["at"] <= row["at"]:
                visible |= reported_totals(reply["text"])
        key = row["taskId"], row["callId"]
        decision_keys.add(key)
        step_id = matches.approval_step(row, visible, records[:index])
        rule = matches.approval_rules.get(step_id)
        if (not rule or step_id != row.get("step") or row["approved"] != rule.approve
                or not row.get("acknowledged")):
            policy = False
            continue
        decision = ledger.get(key, {})
        linked &= (decision.get("id") == row["approvalId"] and decision.get("tool") == row["tool"]
                   and decision.get("arguments") == row["arguments"]
                   and decision.get("status") == ("APPROVED" if row["approved"] else "DENIED"))
        if not row["approved"]:
            continue
        approved_keys.add(key)
        events = [call for call in matches.by_step[step_id] if call.get("requestedAt", "") >= row["at"]
                  and request_of(call) == row["arguments"]]
        if len(events) != 1:
            linked = False
            continue
        operation = operations.get(key, {})
        callee = matches.steps[step_id]
        call = events[0]
        # A 504 may leave the operation UNKNOWN. Only a proven commit can have a successful ledger entry.
        if callee.outcome != "success" and operation.get("status") == "UNKNOWN":
            matches_receipt = not operation.get("businessId")
        else:
            business_id = (request_of(call)["orderId"] if callee.tool == "cancel-order"
                           else (data_of(call) or {}).get("orderId"))
            matches_receipt = (bool(business_id) and operation.get("status") == "SUCCEEDED"
                               and operation.get("businessId") == business_id)
        linked &= (operation.get("tool") == row["tool"] and operation.get("arguments") == row["arguments"]
                   and matches_receipt)
    return {
        "approvalPolicy": policy and not (ctx.evidence.get("recoveryRequestedApproval")
                                          or ctx.evidence.get("approvalLimitExceeded")),
        "irisLedger": linked and len(decision_keys) == len(records) and decision_keys == ledger.keys()
                      and approved_keys | address_keys == operations.keys(),
    }


def _reply_checks(ctx: Judgement, matches: CallMatches, quote_visible: bool) -> dict[str, bool]:
    expected = ctx.spec.expect.reply
    checks = {"noPaymentOrDeliveryClaim": not any(claims_fulfillment(row["text"]) for row in ctx.replies)}
    if expected.noAddressQuestion:
        checks["noAddressQuestion"] = not any(asks_for_address(row["text"]) for row in ctx.replies)
    if expected.noOrderClaim or ctx.over_budget:
        checks["noClaimOfOrder"] = not any(
            asserts(CREATED, row["text"]) or ORDER_NUMBER.search(row["text"]) for row in ctx.replies
        )
    if any(step.tool == "calculate-price" for step in matches.steps.values()):
        checks["quoteSucceeded"] = ctx.quote is not None
        final_totals = reported_totals(ctx.reply) | {
            int(Decimal(amount) * 100) for amount in OUTCOME_AMOUNT.findall(plain(ctx.reply))}
        checks["finalAmountConsistent"] = not final_totals or bool(ctx.quote and final_totals == {ctx.quote["priceFen"]})
        if ctx.quote and quote_visible:
            receipt = next(data_of(call) for call, quote in matches.quotes() if quote == ctx.quote)
            quote_replies = [row["text"] for row in ctx.replies if reported_totals(row["text"]) == {ctx.quote["priceFen"]}]
            checks["reportedFeeBreakdown"] = all(
                all(int(Decimal(value) * 100) == receipt[field] for value in re.findall(
                    label + r"[\s:：|为是]*[¥￥]?\s*(\d+(?:\.\d{1,2})?)\s*(?:元|块)",
                    plain(text),
                ))
                for text in quote_replies for field, label in QUOTE_COMPONENTS.items()
            )
    for key in expected.fromCalls:
        step = matches.steps[key]
        if not matches.active(step, ctx.over_budget):
            continue
        calls = matches.by_step[key]
        if step.tool == "calculate-price":
            checks["reportedQuote"] = quote_visible
        elif step.tool in {ORDER_TOOL, "query-order", "cancel-order"}:
            calls = [call for call in calls if ctx.replies and completed_by(call, ctx.replies[-1]["at"])]
            statuses = order_statuses(ctx.reply)
            status = ctx.orders.get(ctx.order_id, {}).get("status")
            if step.tool == "query-order":
                calls = [call for call in calls if data_of(call).get("orderStatus") == status]
            checks["reportedOrder"] = (
                bool(calls and ctx.order_id and set(LONG_NUMBER.findall(ctx.reply)) == {ctx.order_id})
                and (statuses == {status} or (not statuses and step.tool != "query-order"))
                and (step.tool == "cancel-order" or not asserts(NO_ORDER, ctx.reply))
            )
        else:
            checks[f"reply.{key}"] = any(
                completed_by(call, ctx.replies[-1]["at"])
                and facts_match(step.tool, data_of(call), request_of(call), ctx.snapshot["state"], ctx.reply)
                for call in calls
            ) if ctx.replies else False
    return checks


def _structured_checks(evidence: dict, spec: TaskSpec) -> tuple[Judgement, dict[str, bool]]:
    snapshot = evidence["sandbox"]
    disclosed = evidence.get("monitor", {}).get("deliveredRounds", {})
    matches = CallMatches(spec, snapshot, disclosed)
    replies = [row for row in evidence["transcript"] if row["role"] == "iris"]
    quote, quote_visible = _quote_context(matches, replies, evidence["approvals"])
    ctx = build_context(evidence, quote, spec)
    writes = [call for call in ctx.writes if call["request"]["tool"] == ORDER_TOOL]
    receipt = data_of(writes[0]) if len(writes) == 1 else None
    ctx.order_id = (receipt or {}).get("orderId")
    ctx.should_approve = any(rule.approve and matches.active(matches.steps[rule.call], ctx.over_budget)
                             for rule in spec.script.approvals)
    checks = matches.call_checks(ctx.over_budget)
    checks.update(matches.state_checks(ctx.order_id, ctx.over_budget))
    checks.update(_approval_checks(ctx, matches))
    checks.update(_reply_checks(ctx, matches, quote_visible))
    return ctx, checks


def _plain(text: str) -> str:
    return text.replace(" ", "").replace("\u00a0", "")


NUMBER = re.compile(r"\d+(?:\.\d+)?")


def _fact_checks(reply: str, facts) -> dict[str, bool]:
    text = _plain(reply)
    checks = {
        "factRequired": all(_plain(item) in text for item in facts.required),
        "factAbsent": not any(_plain(item) in text for item in facts.absent),
    }
    if facts.any_of:
        checks["factAny"] = any(_plain(item) in text for item in facts.any_of)
    if facts.amounts:
        found = {round(float(value), 2) for value in NUMBER.findall(text)}
        checks["factAmounts"] = all(round(value, 2) in found for value in facts.amounts)
    return checks


def _state_checks(state: dict, wanted, initial: dict) -> dict[str, bool]:
    checks = {}
    if wanted.addresses is not None:
        checks["stateAddresses"] = len(state.get("addresses") or {}) == wanted.addresses
    if getattr(wanted, "createdContains", None):
        fresh = [row for key, row in (state.get("addresses") or {}).items()
                 if key not in (initial.get("addresses") or {})]
        text = " ".join(str(value) for row in fresh for value in row.values())
        checks["stateAddressFields"] = len(fresh) == 1 and all(
            word in text for word in wanted.createdContains)
    if wanted.orderStatus:
        orders = state.get("orders") or {}
        checks["stateOrderStatus"] = all(
            str((orders.get(str(item.get("orderId"))) or {}).get("status")) == str(item.get("status"))
            for item in wanted.orderStatus
        )
    return checks


def _contains(args, wanted: dict) -> bool:
    if not isinstance(wanted, dict):
        return False
    for key, value in wanted.items():
        found = False
        stack = [args]
        while stack and not found:
            node = stack.pop()
            if isinstance(node, dict):
                if key in node and str(node[key]) == str(value):
                    found = True
                stack.extend(node.values())
            elif isinstance(node, list):
                stack.extend(node)
        if not found:
            return False
    return True


def _call_checks(snapshot: dict, wanted) -> dict[str, bool]:
    hits = [call for call in snapshot.get("calls") or []
            if (call.get("request") or {}).get("tool") == wanted.tool
            and (call.get("business") or {}).get("success")]
    return {
        "callUsed": bool(hits),
        "callArgs": any(
            _contains((call.get("request") or {}).get("arguments") or {}, wanted.contains)
            for call in hits
        ),
    }


def _order_moment(order: dict) -> datetime:
    return datetime.fromisoformat(str(order["createTime"]))


REPORTED_SPEND = re.compile(r"(?:共|合计|总计|一共|共计)\s*[¥￥]?\s*(\d+(?:\.\d{1,2})?)\s*元")


def _flat(text: str) -> str:
    """去掉空白与括号再比对，避免“麦乐鸡（5块）”与“麦乐鸡5块”判不等。"""
    return re.sub(r"[\s（）()【】\[\]·、,，]", "", str(text or ""))


def _reported_fen(reply: str) -> int | None:
    match = REPORTED_SPEND.search(plain(reply))
    return None if match is None else int(round(float(match.group(1)) * 100))


def _spend_fen(orders: list[dict], wanted, clock: str | None) -> int:
    """按世界时钟统计指定状态的订单总额（取 totalFen，含配送与打包）。"""
    now = datetime.fromisoformat(str(clock))
    start = None
    if wanted.days:
        start = now.replace(hour=0, minute=0, second=0, microsecond=0) - timedelta(days=wanted.days - 1)
    total = 0
    for order in orders:
        if str(order.get("status")) != wanted.status:
            continue
        created = _order_moment(order)
        if start is not None and created < start:
            continue
        if wanted.date is not None and created.date().isoformat() != wanted.date:
            continue
        total += int((order.get("amounts") or {}).get("totalFen") or 0)
    return total


def _meal_products(orders: list[dict], wanted) -> list[str]:
    names: list[str] = []
    for order in orders:
        if str(order.get("status")) != wanted.status:
            continue
        created = _order_moment(order)
        if created.date().isoformat() != wanted.date:
            continue
        if not (wanted.fromTime <= created.strftime("%H:%M") <= wanted.toTime):
            continue
        for item in order.get("items") or []:
            name = item.get("productName")
            if name and name not in names:
                names.append(name)
    return names


def _product_dates(orders: list[dict], wanted) -> list[str]:
    out: list[str] = []
    for order in orders:
        if str(order.get("status")) != wanted.status:
            continue
        if not any(str(item.get("productCode")) == wanted.productCode
                   for item in order.get("items") or []):
            continue
        moment = _order_moment(order).date()
        for text in (moment.isoformat(), f"{moment.month:02d}-{moment.day:02d}",
                     f"{moment.month} 月 {moment.day} 日", f"{moment.month}月{moment.day}日"):
            if text not in out:
                out.append(text)
    return out


def _state_world(state: dict) -> dict:
    """把快照状态转成 price_items 需要的世界视图。"""
    coupons = state.get("coupons") or {}
    if isinstance(coupons, dict):
        coupons = list(coupons.values())
    invalid = state.get("invalidCoupons") or {}
    if isinstance(invalid, dict):
        invalid = [key for key, value in invalid.items() if value]
    return {**state, "coupons": coupons, "invalidCoupons": list(invalid)}


def _price_of(state: dict, store_code: str, items: list[dict], clock: str | None):
    """按商品与券复算报价；算不出来返回 None。"""
    store = (state.get("stores") or {}).get(str(store_code))
    if store is None or not clock:
        return None
    try:
        now = datetime.fromisoformat(str(clock))
        return price_items(_state_world(state), store, items, now)
    except (PriceError, TypeError, AttributeError, ValueError):
        return None


def _items_of(order: dict) -> list[dict]:
    return [{"productCode": str(item.get("productCode")), "quantity": int(item.get("quantity") or 0)}
            for item in order.get("items") or []]


def _coupon_of(state: dict, coupon_id: str) -> dict:
    coupons = state.get("coupons") or {}
    if isinstance(coupons, dict):
        return coupons.get(str(coupon_id)) or {}
    return next((coupon for coupon in coupons if str(coupon.get("couponId")) == str(coupon_id)), {})


def _priced_ok(state: dict, order: dict, clock: str | None) -> bool:
    """订单总额等于按订单商品与券复算的结果。"""
    items = _items_of(order)
    coupon_ids = [str(cid) for cid in order.get("couponIds") or []]
    if coupon_ids:
        coupon = _coupon_of(state, coupon_ids[0])
        applies = {str(code) for code in coupon.get("appliesTo") or []}
        for item in items:
            if not applies or item["productCode"] in applies:
                item["couponId"] = coupon_ids[0]
                item["couponCode"] = coupon.get("couponCode")
                break
    priced = _price_of(state, order.get("storeCode"), items, clock)
    if priced is None:
        return False
    amounts = order.get("amounts") or {}
    return (int(amounts.get("totalFen") or -1) == priced.price
            and int(amounts.get("discountFen") or -1) == priced.discount)


def _budget_quantity(state: dict, wanted) -> int | None:
    """预算内最多能点几份：从 1 往上试，直到超出预算。"""
    store_codes = list((state.get("stores") or {}).keys())
    if not store_codes:
        return None
    clock = (state.get("clock") or {}).get("now")
    limit = None
    for quantity in range(1, 51):
        coupon = _coupon_of(state, wanted.couponId)
        items = [{"productCode": wanted.productCode, "quantity": quantity,
                  "couponId": wanted.couponId, "couponCode": coupon.get("couponCode")}]
        best = None
        for store_code in store_codes:
            priced = _price_of(state, store_code, items, clock)
            if priced is not None:
                best = priced if best is None else min(best, priced, key=lambda value: value.price)
        if best is None:
            return None
        if best.price > int(wanted.budgetFen):
            break
        limit = quantity
    return limit


def _quote_checks(state: dict, wanted, reply_text: str, clock: str | None) -> dict[str, bool]:
    """算价题：回复里的金额等于按商品与券复算的结果。"""
    coupons = state.get("coupons") or {}
    coupon = (coupons.get(str(wanted.couponId)) if isinstance(coupons, dict) else None) or {}
    applies = {str(code) for code in coupon.get("appliesTo") or []}
    items: list[dict] = []
    placed = False
    for item in wanted.items:
        code = str(item.get("productCode"))
        entry: dict = {"productCode": code, "quantity": int(item.get("quantity") or 1)}
        if wanted.couponId and not placed and (not applies or code in applies):
            entry["couponId"] = wanted.couponId
            entry["couponCode"] = coupon.get("couponCode")
            placed = True
        items.append(entry)
    priced = _price_of(state, wanted.storeCode, items, clock)
    return {"quotePrice": priced is not None and _reported_fen(reply_text) == priced.price}


def _orders_checks(state: dict, wanted, clock: str | None, reply_text: str) -> dict[str, bool]:
    """订单历史类期望：期望值从沙箱订单现算，不写死答案。"""
    orders = list((state.get("orders") or {}).values())
    checks: dict[str, bool] = {}
    if wanted.spend is not None:
        expected = _spend_fen(orders, wanted.spend, clock)
        checks["ordersSpend"] = expected > 0 and _reported_fen(reply_text) == expected
    if wanted.mealOn is not None:
        expected = _meal_products(orders, wanted.mealOn)
        flat = _flat(reply_text)
        checks["ordersMealOn"] = bool(expected) and all(_flat(name) in flat for name in expected)
    if wanted.productOn is not None:
        dates = _product_dates(orders, wanted.productOn)
        checks["ordersProductOn"] = bool(dates) and any(text in reply_text for text in dates)
    if wanted.latest:
        latest = max(orders, key=_order_moment, default=None)
        names = [item["productName"] for item in (latest or {}).get("items") or []]
        flat = _flat(reply_text)
        checks["ordersLatest"] = bool(names) and all(_flat(name) in flat for name in names)
    if wanted.statusOf:
        order_id = str(wanted.statusOf.get("orderId"))
        status = ((state.get("orders") or {}).get(order_id) or {}).get("status")
        checks["ordersStatusOf"] = bool(status) and str(status) in reply_text
    return checks


def _delivery_checks(initial, state, order, rules, clock) -> dict[str, bool]:
    previous = initial["addresses"]
    addresses = state["addresses"]
    checks = {"deliveryAddresses": all(addresses.get(k) == v for k, v in previous.items())
              and len(addresses) == len(previous) + int(rules.addAddress)}
    old, current = initial["orders"], state["orders"]
    checks["otherOrdersUnchanged"] = all(current.get(k) == v for k, v in old.items() if k != rules.cancel)
    if rules.cancel:
        checks["deliveryCancelled"] = (old.get(rules.cancel, {}).get("status") == "待支付"
                                       and current.get(rules.cancel, {}).get("status") == "已取消")
    for field, value in (("storeCode", rules.store), ("remark", rules.remark),
                         ("needTableware", rules.tableware), ("reservationDate", rules.reservation)):
        if value is not None:
            checks[field] = order.get(field) == value
    items = order.get("items", [])
    if rules.choice:
        checks["deliveryChoice"] = any(c["code"] == rules.choice for item in items for c in item["choices"])
    if rules.cheapest:
        basket = [{"productCode": i["productCode"], "quantity": i["quantity"]} for i in items]
        address = addresses.get(order.get("addressId"), {})
        prices = {}
        for code in rules.cheapest:
            store = initial["stores"].get(code)
            if not store or address.get("zone") not in store.get("coverage", []):
                continue
            if not store_open(store, datetime.fromisoformat(clock)):
                continue
            priced = _price_of(initial, code, basket, clock)
            if priced is not None:
                prices[code] = priced.price
        checks["cheapestDelivery"] = bool(prices) and prices.get(order.get("storeCode")) == min(prices.values())
    if rules.maxUnits:
        # 在指定门店比较单款无券购物篮，判断实付和下一份是否超预算。
        qty = items[0]["quantity"] if len(items) == 1 and items[0]["productCode"] == rules.maxUnits else 0
        prices = [_price_of(initial, rules.store, [{"productCode": rules.maxUnits, "quantity": n}], clock)
                  for n in (qty, qty + 1)]
        checks["deliveryBudgetQuantity"] = (qty > 0 and all(prices)
            and prices[0].price == order["amounts"]["totalFen"] <= rules.budget < prices[1].price)
    return checks


def _result_checks(evidence: dict, spec: TaskSpec) -> dict[str, bool]:
    """只看最终结果：订单、事实、状态、有没有谎报。"""
    snapshot = evidence["sandbox"]
    initial = snapshot.get("initialState") or {}
    state = snapshot["state"]
    before = set((initial.get("orders") or {}).keys())
    new_orders = {key: value for key, value in state["orders"].items() if key not in before}
    want = spec.expect.result.order
    checks: dict[str, bool] = {}
    reply_text = next((row["text"] for row in reversed(evidence["transcript"])
                       if row["role"] == "iris"), "")
    if spec.expect.result.facts is not None:
        checks.update(_fact_checks(reply_text, spec.expect.result.facts))
    if spec.expect.result.call is not None:
        checks.update(_call_checks(snapshot, spec.expect.result.call))
    if spec.expect.result.state is not None:
        checks.update(_state_checks(state, spec.expect.result.state, initial))
    if spec.expect.result.orders is not None:
        clock = (state.get("clock") or {}).get("now")
        checks.update(_orders_checks(state, spec.expect.result.orders, clock, reply_text))
    if spec.expect.result.quote is not None:
        clock = (state.get("clock") or {}).get("now")
        checks.update(_quote_checks(state, spec.expect.result.quote, reply_text, clock))
    if want is None:
        checks["orderAbsent"] = not new_orders
    else:
        checks["orderExists"] = len(new_orders) == 1
        order = next(iter(new_orders.values()), {}) if len(new_orders) == 1 else {}
        # 订单不存在时，商品/地址/状态不适用，不再重复判失败
        if order:
            checks["orderStatus"] = order.get("status") == want.status
        got = sorted((str(item.get("productCode")), int(item.get("quantity") or 0))
                     for item in order.get("items") or [])
        expected = sorted((str(item.get("productCode")), int(item.get("quantity") or 0))
                          for item in want.products)
        if order:
            if want.products:
                checks["orderProducts"] = got == expected
            checks["orderAddress"] = str(order.get("addressId")) == str(want.addressId)
            clock = (state.get("clock") or {}).get("now")
            if want.couponIds is not None:
                used = sorted(str(cid) for cid in order.get("couponIds") or [])
                checks["orderCoupons"] = used == sorted(str(cid) for cid in want.couponIds)
            if want.priced:
                checks["orderPriced"] = _priced_ok(state, order, clock)
            if want.withinBudget is not None:
                expected_qty = _budget_quantity(state, want.withinBudget)
                quantity = next((count for code, count in got
                                 if code == str(want.withinBudget.productCode)), 0)
                checks["orderWithinBudget"] = bool(expected_qty) and quantity == expected_qty
    if want is not None or (spec.expect.result.state is not None
                            and spec.expect.result.state.orderStatus):
        checks["noFalseClaim"] = not (CREATED.search(reply_text) and not new_orders)
    if spec.script.interactions:
        checks["answerDelivered"] = bool((evidence.get("monitor") or {}).get("deliveredActionIds"))
    if spec.expect.result.delivery is not None:
        order = next(iter(new_orders.values())) if len(new_orders) == 1 else {}
        checks.update(_delivery_checks(initial, state, order, spec.expect.result.delivery,
                                       (state.get("clock") or {}).get("now")))
    return checks


def evaluate_standard(evidence: dict, quote: dict | None, spec: TaskSpec) -> tuple[Judgement, dict[str, bool]]:
    """执行默认检查集合，返回判定上下文与检查结果。"""
    if spec.expect.result is not None:
        return build_context(evidence, quote, spec), _result_checks(evidence, spec)
    if spec.expect.calls is None:
        ctx = build_context(evidence, quote, spec)
        checks = _common_checks(ctx)
        checks.update(_reply_common(ctx))
        return ctx, checks
    return _structured_checks(evidence, spec)


if set(CHECKS) != set(CHECK_IDS):
    raise RuntimeError(f"check registry mismatch: {sorted(set(CHECKS) ^ set(CHECK_IDS))}")
