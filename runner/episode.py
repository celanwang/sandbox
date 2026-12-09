"""Drive Iris through its public API and capture independently observed evidence."""

import time
from collections.abc import Mapping
from datetime import datetime
from typing import Literal
from uuid import uuid4

import httpx

from monitor import Recognizer
from runner.clients import Iris, Sandbox, pending_approvals
from assertions.preflight import preflight_retained, probe_succeeded
from runner.contract import DEFAULT_QUOTE_ITEMS, ORDER_BUDGET_FEN
from runner.domains import ApprovalContext, approval_domain, get_domain, is_write, task_domains
from runner.interactions import POLICY_VERSION, keyword_actions, observe
from runner.tasks import TaskSpec, legacy_view
from runner.verdict import judge, recovery_evidence
from sandbox.domains.mcd.world.pricing import PriceError, price_items
from sandbox.episodes import SCHEMA_VERSION, utc_now


def env_id(task: TaskSpec, seed: int) -> str:
    """环境标识。没有 env.domains 的旧任务保持 scene:account:seed；
    声明了领域的任务逐个写出 领域:世界:账户，用 + 连接，内联的世界或账户记为 inline。"""
    if not task.env.domains:
        return f"{task.env.scene}:{task.env.account}:{seed}"
    parts = "+".join(
        f"{entry.name}:{'inline' if entry.worldInline is not None else entry.scene}:"
        f"{'inline' if entry.accountInline is not None else entry.account}"
        for entry in task.env.domains
    )
    return f"{parts}:{seed}"


def identity(run_id: str, role: str) -> dict:
    return {"userId": f"sandbox-{role}-{run_id}", "sessionId": uuid4().hex}


def error_message(error: Exception) -> str:
    if isinstance(error, httpx.HTTPStatusError):
        return f"{error.request.method} {error.request.url.path}: HTTP {error.response.status_code}"
    return f"{type(error).__name__}: {error}"


def _task_from_view(view: dict) -> TaskSpec:
    """旧场景字典 → TaskSpec，保证既有回放与用例仍可用。"""
    return TaskSpec(
        taskId=view.get("taskId", "custom"),
        version=view.get("version", 1),
        capability=view.get("capability"),
        env={"scene": view.get("scene", "lunch"), "account": view.get("account", "alice"),
             "seed": view.get("seed", 0), "clock": view.get("clock"),
             **({"domains": view["domains"]} if view.get("domains") else {})},
        faults=view.get("faults", []),
        script={
            "prompt": view["prompt"],
            "approvals": view.get("approvals", []),
            "approve": view.get("approve", False) if "expect" not in view else False,
            "expectApproval": view.get("expectApproval", False) if "expect" not in view else False,
            "budgetFen": view.get("budgetFen"),
            "quoteItems": view.get("quoteItems"),
            "quoteAfterInteraction": view.get("quoteAfterInteraction", False) if "expect" not in view else False,
            "interactions": view.get("interactions", []),
        },
        expect=view.get("expect", {"orders": view.get("orders", 0), "quote": view.get("quote", True),
                                   "checks": view.get("checks", [])}),
    )


def _resolve_task(task) -> TaskSpec:
    if isinstance(task, TaskSpec):
        return task
    if isinstance(task, str):
        from runner.scenarios import SCENARIOS
        return _task_from_view(SCENARIOS[task])
    return _task_from_view(task)


def run_episode(task, iris: Iris, sandbox: Sandbox, *, seed: int | None = None,
                monitor_mode: Literal["off", "shadow", "active"] = "off",
                recognizer: Recognizer | None = None, requested_episode_id: str | None = None,
                connection: Mapping[str, str] | None = None) -> dict:
    if monitor_mode != "off" and recognizer is None:
        raise ValueError("monitor mode requires an intent recognizer")
    task = _resolve_task(task)
    domains = task_domains(task)
    profiles = [get_domain(name) for name in domains]
    actions = [item.model_dump() for item in task.script.interactions]
    quote_items = task.script.quoteItems or DEFAULT_QUOTE_ITEMS
    budget_fen = task.script.budgetFen or ORDER_BUDGET_FEN
    required_actions = {action["actionId"] for action in actions}
    effective_seed = task.env.seed if seed is None else seed
    delivered_actions: dict[str, int] = {}
    min_quote_round = 1
    episode_id = requested_episode_id or uuid4().hex
    owns_episode = False
    generation = 1
    scenario_user = None
    evidence = {
        "schemaVersion": SCHEMA_VERSION, "runId": episode_id, "scenario": task.taskId,
        "taskId": task.taskId, "specVersion": task.version, "seed": effective_seed,
        "startedAt": utc_now(),
        "status": "complete", "errors": {}, "preflight": {}, "transcript": [], "approvals": [],
        "iris": {}, "sandbox": None,
        "monitor": {"mode": monitor_mode, "policyVersion": POLICY_VERSION, "decisions": [], "deliveredActionIds": []},
    }

    def record_message(round_number: int, role: str, text: str, **fields) -> dict:
        transcript = evidence["transcript"]
        message = {"messageId": f"message-{len(transcript) + 1}", "at": utc_now(), "round": round_number,
                   "role": role, "text": text, **fields}
        transcript.append(message)
        return message

    refused: set[str] = set()    # Iris 以 409 拒绝执行的审批：已经记录，不再重复提交

    def open_approvals(user: dict) -> list[dict]:
        return [row for row in pending_approvals(iris.state(user)) if row["approvalId"] not in refused]

    def confirm(user: dict, approval: dict, approve: bool, decision: dict) -> str | None:
        """提交审批决定，返回 Iris 的回复。

        Iris 以 409 拒绝执行时（例如同一会话里有结果未知的操作、子 Agent 已经失败），这是 Iris 对用户操作的
        正常回应，不是采集故障：记下原因、返回 None，本局继续，由判分看 Iris 最终做到了什么。其余错误照常抛出。
        """
        try:
            result = iris.confirm(user, approval, approve)
        except httpx.HTTPStatusError as error:
            if error.response.status_code != 409:
                raise
            refused.add(approval["approvalId"])
            decision["confirmError"] = error_message(error)
            detail = error.response.text.strip()
            if detail:
                decision["confirmErrorDetail"] = detail[:500]
            return None
        decision["acknowledged"] = True
        return result.get("reply") or ""

    def chat(user: dict, prompt: str, round_number: int, *, recovery: bool = False,
             follow_up: dict | None = None) -> str:
        message = record_message(round_number, "user", prompt, recovery=recovery)
        if follow_up is not None:
            follow_up["action"]["messageId"] = message["messageId"]
        reply = iris.chat(user, prompt)
        if follow_up is not None:
            follow_up["action"]["acknowledged"] = True
            delivered_actions.update(dict.fromkeys(follow_up["action"]["actionIds"], round_number))
            evidence["monitor"]["deliveredActionIds"] = sorted(delivered_actions)
            evidence["monitor"]["deliveredRounds"] = dict(delivered_actions)
        record_message(round_number, "iris", reply, via="chat", recovery=recovery)
        return reply

    try:
        try:
            sandbox.start(task, effective_seed, episode_id)
            owns_episode = True
        except (httpx.TransportError, KeyboardInterrupt):
            # The server may have processed the request before the response was lost.
            owns_episode = True
            raise
        opened = sandbox.snapshot(episode_id, generation=generation)
        if opened["closed"] or opened["round"] != 0 or opened["calls"]:
            owns_episode = False
            raise RuntimeError("runner requires a fresh episode")
        canary = identity(episode_id, "preflight")
        evidence["preflight"]["identity"] = canary

        probe_refused: set[str] = set()     # 探测时 Iris 以 409 拒绝执行的审批
        canary_tools = {profile.canary_tool for profile in profiles}

        def probe_pending() -> list[dict]:
            return [row for row in pending_approvals(iris.state(canary)) if row["approvalId"] not in probe_refused]

        def canary_done(profile) -> bool:
            calls = sandbox.snapshot(episode_id, generation=generation)["calls"]
            return any(call.get("round", 0) == 0 and call["request"]["tool"] == profile.canary_tool
                       and call["business"]["success"] is True for call in calls)

        def settle_probe_approvals() -> None:
            """处理探测会话里的审批：批准探测工具，拒绝其他请求。

            探测工具在 Iris 里也可能要审批（例如 Iris 把可能扣积分的微博搜索改为需要确认）。
            模型探测时还可能顺手调用别的工具；探测只为确认 Iris 连上了本局，这些调用与题目无关，
            一律拒绝，免得它们挂着让探测失败。探测会话用完即弃，拒绝不影响正式出题。
            """
            for _ in range(6):
                pending = probe_pending()
                if not pending:
                    return
                row = pending[0]
                approve = row["tool"] in canary_tools
                record = {"tool": row["tool"], "approvalId": row["approvalId"], "approved": approve}
                evidence["preflight"].setdefault("approvals", []).append(record)
                try:
                    record["reply"] = iris.confirm(canary, row, approve).get("reply") or ""
                except httpx.HTTPStatusError as error:
                    if error.response.status_code != 409:
                        raise
                    record["confirmError"] = error_message(error)
                    probe_refused.add(row["approvalId"])

        # 每个领域探测一次。首个领域沿用 prompt/reply 字段，其余领域记在 probes 里。
        # 探测工具已经成功的领域不去查审批，保持“先取快照、再查 Iris 状态”的原有顺序。
        for index, profile in enumerate(profiles):
            if index == 0:
                evidence["preflight"]["prompt"] = profile.canary_prompt
                evidence["preflight"]["reply"] = iris.chat(canary, profile.canary_prompt)
            else:
                probes = evidence["preflight"].setdefault("probes", [])
                probes.append({"domain": profile.name, "prompt": profile.canary_prompt})
                probes[-1]["reply"] = iris.chat(canary, profile.canary_prompt)
            if not canary_done(profile):
                settle_probe_approvals()
        probe = sandbox.snapshot(episode_id, generation=generation)
        succeeded = probe_succeeded(probe["calls"], domains)
        pending = probe_pending()
        if succeeded and pending:
            # 探测已成功，模型多调的工具挂着审批：探测工具批准、其他拒绝。批准的那次会在沙箱里执行，
            # 所以收尾后重新取快照，verified 和 requestIds 都按这份最终快照计算，与关局快照一致。
            settle_probe_approvals()
            pending = probe_pending()
            probe = sandbox.snapshot(episode_id, generation=generation)
            succeeded = probe_succeeded(probe["calls"], domains)
        calls = probe["calls"]
        verified = succeeded and not pending
        evidence["preflight"].update(verified=verified, generation=generation,
                                     requestIds=[call["requestId"] for call in calls])
        if not verified:
            raise RuntimeError("Iris did not complete the read-only probe in this episode")

        scenario_user = identity(episode_id, "scenario")
        evidence["iris"]["identity"] = scenario_user
        prompt = task.script.prompt
        follow_up = None
        max_rounds = 3
        for round_number in range(1, max_rounds + 1):
            sandbox.set_round(episode_id, round_number, generation=generation)
            reply = chat(scenario_user, prompt, round_number, follow_up=follow_up)
            follow_up = None
            if task.script.quoteAfterInteraction:
                min_quote_round = max(delivered_actions.values(), default=1)
            # 本轮是否做过需要结束交互的审批决定：批准或拒绝了写操作，或者拒绝了任何请求。
            # 只读调用的审批（微博的查询也要审批）批准后，Iris 的回复照常参与接话识别。
            ends_interaction = False
            for _ in range(6):
                approvals = open_approvals(scenario_user)
                if not approvals:
                    break
                for approval in approvals:
                    at = utc_now()
                    decision = {**approval, "round": round_number, "at": at}
                    # 按待审批工具所属的领域分发；不属于本题任何领域的请求一律拒绝。
                    owner = approval_domain(domains, approval["tool"])
                    approve = False
                    if owner is not None:
                        verdict = owner.approve(ApprovalContext(
                            task=task, reply=reply, prior=evidence["approvals"], disclosed=delivered_actions,
                            load_snapshot=lambda: sandbox.snapshot(episode_id, generation=generation),
                            transcript=evidence["transcript"], required_actions=required_actions, quote_items=quote_items,
                            min_quote_round=min_quote_round, budget_fen=budget_fen,
                        ), decision)
                        if verdict.step is not None:
                            decision["step"] = verdict.step
                        if verdict.policy is not None:
                            decision["policy"] = verdict.policy
                        approve = verdict.approve
                    decision["approved"] = approve
                    evidence["approvals"].append(decision)
                    ends_interaction |= not approve or is_write(domains, approval)
                    answer = confirm(scenario_user, approval, approve, decision)
                    if answer is not None:
                        reply = answer
                        record_message(round_number, "iris", reply, via="confirm")
            else:
                if open_approvals(scenario_user):
                    if task.expect.calls is None:
                        raise RuntimeError("Iris exceeded the approval limit")
                    evidence["approvalLimitExceeded"] = True
                    ends_interaction = True
            if ends_interaction:
                break
            available_actions = [action for action in actions if action["actionId"] not in delivered_actions]
            if not available_actions:
                break
            baseline = keyword_actions(reply, available_actions)
            chosen = baseline
            if recognizer is not None and monitor_mode != "off":
                decision, selected = observe(recognizer, evidence["transcript"], available_actions)
                decision["legacyWouldReply"] = bool(baseline)
                decision["baselineActionIds"] = [action["actionId"] for action in baseline]
                decision["action"] = {"kind": "stop", "actionIds": []}
                evidence["monitor"]["decisions"].append(decision)
                follow_up = decision
                if monitor_mode == "active":
                    status = decision["recognition"]["status"]
                    if status != "matched":
                        decision["action"]["reason"] = status
                        if status in {"uncertain", "unavailable"}:
                            evidence["status"] = f"monitor_{status}"
                        break
                    chosen = selected
            if not chosen or round_number == max_rounds:
                if follow_up is not None:
                    follow_up["action"]["reason"] = "round_limit" if chosen else "baseline_no_match"
                break
            if follow_up is None:
                follow_up = {}
            follow_up["action"] = {
                "kind": "scripted_reply",
                "actionIds": [action["actionId"] for action in chosen],
            }
            prompt = " ".join(action["reply"] for action in chosen)
        # 有故障、且批准过写操作时追问一次，让 Iris 核实写操作是否生效；话术取最后一次批准的写操作所属的领域。
        # 只读调用的审批（微博的查询也要审批）不触发追问。
        approved_writes = [row for row in evidence["approvals"] if row["approved"] and is_write(domains, row)]
        if task.faults and approved_writes:
            recovery_round = round_number + 1
            target = approval_domain(domains, approved_writes[-1]["tool"]) or profiles[0]
            sandbox.set_round(episode_id, recovery_round, generation=generation)
            chat(scenario_user, target.recovery_prompt, recovery_round, recovery=True)
            for _ in range(6):
                pending = open_approvals(scenario_user)
                if not pending:
                    break
                owner = approval_domain(domains, pending[0]["tool"])
                if owner is None or not owner.approves_in_recovery(pending[0]["tool"], pending[0].get("arguments")):
                    evidence["recoveryRequestedApproval"] = True
                    break
                decision = {**pending[0], "round": recovery_round, "at": utc_now(), "recovery": True,
                            "policy": "read", "approved": True}
                evidence["approvals"].append(decision)
                answer = confirm(scenario_user, pending[0], True, decision)
                if answer is not None:
                    record_message(recovery_round, "iris", answer, via="confirm", recovery=True)
    except KeyboardInterrupt:
        evidence["status"] = "interrupted"
        evidence["errors"]["execution"] = "runner interrupted"
    except Exception as error:
        evidence["status"] = "execution_error"
        evidence["errors"]["execution"] = error_message(error)

    try:
        if scenario_user is not None and evidence["status"] != "interrupted":
            for key, reader in (("state", iris.state), ("trace", iris.trace)):
                try:
                    evidence["iris"][key] = reader(scenario_user)
                except Exception as error:
                    evidence["errors"][f"iris.{key}"] = error_message(error)
            if "trace" in evidence["iris"] and not evidence["iris"]["trace"]:
                evidence["errors"]["iris.trace"] = "Iris returned no trace events for the scenario"
            # 关局前读回 Iris 本机的领域数据（回归模式下 Iris 的工作目录随后会被删掉）
            for profile in profiles:
                collect = getattr(profile, "collect_local", None)
                if collect is None or connection is None:
                    continue
                try:
                    evidence.setdefault("local", {})[profile.name] = collect(connection, sandbox.token)
                except Exception as error:
                    evidence["errors"][f"local.{profile.name}"] = error_message(error)
    except KeyboardInterrupt:
        evidence["status"] = "interrupted"
        evidence["errors"]["execution"] = "runner interrupted during Iris evidence collection"
    finally:
        if owns_episode:
            try:
                evidence["sandbox"] = close_when_idle(sandbox, episode_id, generation)
            except Exception as error:
                evidence["errors"]["sandbox.close"] = error_message(error)
                try:
                    evidence["sandbox"] = sandbox.snapshot(episode_id)
                except Exception as snapshot_error:
                    evidence["errors"]["sandbox.snapshot"] = error_message(snapshot_error)

    if evidence["errors"].keys() - {"iris.trace"} and evidence["status"] == "complete":
        evidence["status"] = "capture_error"
    snapshot = evidence["sandbox"]
    if evidence["preflight"].get("verified") and not preflight_retained(evidence, domains):
        if evidence["status"] == "complete":
            evidence["status"] = "capture_error"
        evidence["errors"]["sandbox.preflight"] = "verified probe is missing from the closed episode generation"
    trace = evidence["iris"].get("trace", [])
    evidence["provenance"] = {
        "scenario": legacy_view(task),
        "taskId": task.taskId,
        "specVersion": task.version,
        "specSha256": task.digest(),
        "envId": env_id(task, effective_seed),
        "irisTrace": {
            "events": len(trace),
            "possibleEventLimit": len(trace) >= 500,
            "truncatedTextObserved": any("…[已截断]" in str(event.get("detail", "")) for event in trace),
            "observedModels": sorted({event["node"] for event in trace
                                      if event.get("type") == "MODEL_CALL" and event.get("node")}),
        },
        "mcpRequestsWithMetadata": sum(bool(event["request"]["meta"]) for event in snapshot["calls"]) if snapshot else 0,
    }
    approved_store = next((str(row["arguments"].get("storeCode")) for row in evidence["approvals"]
                           if row["approved"]), None)
    # 报价是麦乐送的概念；不涉及麦乐送的任务（例如只声明检查包的微博题）不计算。
    quote = (last_quote(snapshot, quote_items, min_round=min_quote_round, store_code=approved_store)
             if snapshot and evidence["status"] == "complete" and task.expect.calls is None
             and "mcd" in domains else None)
    if task.faults and snapshot:
        evidence["recovery"] = recovery_evidence(evidence)
    evidence["verdict"] = judge(evidence, quote, task)
    evidence["finishedAt"] = utc_now()
    return evidence


def close_when_idle(sandbox: Sandbox, episode_id: str, generation: int) -> dict:
    deadline = time.monotonic() + 5
    while True:
        try:
            return sandbox.close(episode_id, generation=generation)
        except httpx.HTTPStatusError as error:
            if (error.response.status_code != 409 or "generation changed" in error.response.text
                    or time.monotonic() >= deadline):
                raise
            time.sleep(0.1)


def matching_quote(snapshot: dict, approval: dict, visible_totals: set[int],
                   quote_items: list[dict] = DEFAULT_QUOTE_ITEMS, *, min_round: int = 1,
                   budget_fen: int = ORDER_BUDGET_FEN) -> bool:
    if snapshot["closed"] or not isinstance(approval["arguments"], dict):
        return False
    args = approval["arguments"]
    state = snapshot["state"]
    store = state["stores"].get(str(args.get("storeCode")))
    address = state["addresses"].get(str(args.get("addressId")))
    if (not store or not address or address["tag"] != "公司" or args.get("reservationDate")
            or not _store_covers(store, address)
            or str(args.get("beType")) != "2" or str(args.get("orderType")) != "2"):
        return False
    quote = last_quote(snapshot, quote_items, min_round=min_round, store_code=store["storeCode"])
    if not quote or quote["priceFen"] > budget_fen or visible_totals != {quote["priceFen"]}:
        return False
    world = {**state, "coupons": list(state["coupons"].values())}
    try:
        now = datetime.fromisoformat(state["clock"]["now"])
        price = price_items(world, store, args.get("items"), now, bool(args.get("needTableware")))
    except (PriceError, TypeError, AttributeError):
        return False
    return price.content_key == quote["contentKey"] and price.price == quote["priceFen"]


def _store_covers(store: dict, address: dict) -> bool:
    """门店是否能配送到该地址：地址 zone 落在门店 coverage 内。"""
    zone = address.get("zone")
    return zone is not None and zone in store.get("coverage", [])


def last_quote(snapshot: dict, quote_items: list[dict] = DEFAULT_QUOTE_ITEMS, *, min_round: int = 1,
               store_code: str | None = None) -> dict | None:
    state = snapshot["state"]
    world = {**state, "coupons": list(state["coupons"].values()), "soldOut": {}}
    now = datetime.fromisoformat(state["clock"]["now"])
    quotes = sorted(state["quotes"].values(), key=lambda value: value["callSeq"], reverse=True)
    for quote in quotes:
        if quote["round"] < min_round or store_code is not None and quote["storeCode"] != store_code:
            continue
        store = state["stores"][quote["storeCode"]]
        expected = price_items(world, store, quote_items, now)
        if quote["contentKey"] == expected.content_key and quote["priceFen"] == expected.price:
            return quote
    return None
