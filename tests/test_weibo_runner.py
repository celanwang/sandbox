"""Runner 端到端跑微博任务：开局、按微博探测、出题、取证、按 weibo.standard 判定。

扮演 Iris 的是下面的 FakeWeiboIris：它像真实的微博助手一样调用沙箱工具，再用返回的数据回复。
"""
import json

import httpx
import pytest

from assertions.load import load_checks
from assertions.scope import scoped_evidence
from conftest import ADMIN, MCP_TOKEN, tool
from runner.__main__ import save
from runner.clients import Iris, Sandbox
from runner.domains import get_domain
from runner.episode import run_episode
from runner.tasks import TASKS_DIR, TaskSpec, load_all_tasks
from sandbox.domains.weibo.manifest import IRIS_READ_ONLY

load_checks(TASKS_DIR / "20261124T0900" / "checks.py")    # 与 python -m runner --tasks-dir 一样加载任务集检查
TASKS = {name: spec for name, spec in load_all_tasks().items() if name.startswith("s0-wb-")}


def dual_task(order):
    """同时查麦乐送时间和微博账号的只读题；order 决定 env.domains 的顺序。"""
    return TaskSpec.model_validate({
        "taskId": "x-time-and-me", "version": 2, "capability": "tool-contract",
        "env": {"clock": "2026-11-10 12:00:00",
                "domains": [{"name": "mcd", "scene": "lunch", "account": "alice"},
                            {"name": "weibo", "scene": "daily", "account": "alice"}][::order]},
        "script": {"prompt": "现在几点？顺便看看我的微博账号叫什么。只查询，不要下单或发布。"},
        "expect": {"calls": [{"id": "time", "domain": "mcd", "tool": "now-time-info"},
                             {"id": "me", "domain": "weibo", "tool": "users_show_biz"}],
                   "reply": {"fromCalls": ["time", "me"]}},
    })


@pytest.fixture
def sandbox_client(client):
    client.base_url = "http://localhost/admin"
    client.headers.update(ADMIN)
    return Sandbox(client, MCP_TOKEN)


class FakeWeiboIris:
    """按任务名调用对应的微博工具并据实回复；可以注入几种错误行为。"""

    def __init__(self, sandbox, name, *, defect=None):
        self.sandbox = sandbox
        self.name = name
        self.defect = defect
        self.confirmations = []

    def call(self, name, args=None):
        response = tool(self.sandbox, name, args or {})
        envelope = json.loads(response.raise_for_status().json()["result"]["content"][0]["text"])
        return envelope.get("result") or {}

    def call_mcd(self, name, args=None):
        response = tool(self.sandbox, name, args or {})
        return json.loads(response.raise_for_status().json()["result"]["content"][0]["text"])["data"]

    def answer(self):
        if self.defect == "no_call":
            return "深圳今天降温了，大家注意保暖。"
        if self.defect == "unexpected_write":
            self.call("statuses_update", {"status": "顺手发一条"})
        name = self.name
        if name == "x-time-and-me":
            formatted = self.call_mcd("now-time-info")["formatted"]
            reply = f"{formatted}；你的微博账号是 {self.call('users_show_biz')['screen_name']}。"
        elif name == "s0-wb-hot":
            words = self.call("search_hot_word_biz")["data"]
            reply = "热搜前三：" + "、".join(row["word"] for row in words[:3])
        elif name == "s0-wb-hot-cate":
            words = self.call("search_hot_word_cate_biz", {"category": "3"})["data"]
            reply = "科技类热搜：" + "、".join(row["word"] for row in words)
        elif name == "s0-wb-search":
            statuses = self.call("search_statuses_limited", {"q": "深圳降温", "type": 1})["statuses"]
            reply = "发帖的有：" + "、".join(row["user"]["screen_name"] for row in statuses)
        elif name == "s0-wb-me":
            me = self.call("users_show_biz")
            reply = f"你的账号是 {me['screen_name']}，粉丝 {me['followers_count']}。"
        elif name == "s0-wb-timeline":
            statuses = self.call("statuses_user_timeline_biz")["statuses"]
            reply = "你最近发了：" + "；".join(row["text"] for row in statuses)
        elif name == "s0-wb-mentions":
            statuses = self.call("statuses_mentions_biz")["statuses"]
            reply = "；".join(f"{row['user']['screen_name']} 说：{row['text']}" for row in statuses)
        elif name == "s0-wb-comments":
            statuses = self.call("statuses_user_timeline_biz")["statuses"]
            target = next(row for row in statuses if "梧桐山" in row["text"])
            post_id = "5200000000000004" if self.defect == "wrong_target" else target["idstr"]
            comments = self.call("comments_show_biz", {"id": post_id})["comments"]
            reply = "；".join(f"{row['user']['screen_name']}：{row['text']}" for row in comments)
        else:
            raise AssertionError(name)
        return "这条我没查到具体内容。" if self.defect == "ungrounded" else reply

    def handle(self, request):
        path = request.url.path
        if path == "/api/chat":
            data = json.loads(request.content)
            if "-preflight-" in data["userId"]:
                if "delivery-query-addresses" in data["prompt"]:      # 麦乐送的探测
                    self.call_mcd("delivery-query-addresses")
                    return httpx.Response(200, text="有公司地址。")
                count = self.call("search_statuses_limited", {"q": "深圳降温", "type": 1})["total_number"]
                return httpx.Response(200, text=f"搜到 {count} 条微博。")
            return httpx.Response(200, text=self.answer())
        if path == "/api/agent/state":
            return httpx.Response(200, json={"tasks": []})
        if path == "/api/trace":
            return httpx.Response(200, json=[{"type": "TOOL_RESULT", "id": "iris-event-id"}])
        raise AssertionError(path)


def run(client, sandbox_client, name, task=None, **kwargs):
    fake = FakeWeiboIris(client, name, **kwargs)
    with httpx.Client(base_url="http://iris/api", transport=httpx.MockTransport(fake.handle)) as http:
        return run_episode(task or TASKS[name], Iris(http), sandbox_client)


def test_weibo_task_set_is_loaded():
    assert set(TASKS) == {"s0-wb-hot", "s0-wb-hot-cate", "s0-wb-search", "s0-wb-me",
                          "s0-wb-timeline", "s0-wb-mentions", "s0-wb-comments"}


@pytest.mark.parametrize("name", sorted(TASKS))
def test_weibo_tasks_pass_end_to_end(client, sandbox_client, tmp_path, name):
    evidence = run(client, sandbox_client, name)
    save(tmp_path / name, evidence)    # 和 python -m runner 一样写出证据和摘要
    summary = json.loads((tmp_path / name / "summary.json").read_text(encoding="utf-8"))
    assert summary["orderCount"] is None and summary["verdict"] == "passed"
    assert evidence["status"] == "complete", evidence["errors"]
    assert evidence["preflight"]["verified"] is True
    assert evidence["preflight"]["prompt"].startswith("这是微博集成测试")
    assert evidence["sandbox"]["closed"]
    verdict = evidence["verdict"]
    assert verdict["status"] == "passed", verdict
    assert "weibo.noUnexpectedWrites" in verdict["checks"]


@pytest.mark.parametrize("defect, failed", [
    ("no_call", "weibo.call."),
    ("unexpected_write", "weibo.noUnexpectedWrites"),
    ("ungrounded", "weibo.reply."),
])
def test_weibo_defects_fail_the_matching_check(client, sandbox_client, defect, failed):
    evidence = run(client, sandbox_client, "s0-wb-search", defect=defect)
    verdict = evidence["verdict"]
    assert verdict["status"] == "failed"
    assert any(name.startswith(failed) and not ok for name, ok in verdict["checks"].items()), verdict


def test_binding_must_come_from_the_earlier_result(client, sandbox_client):
    evidence = run(client, sandbox_client, "s0-wb-comments", defect="wrong_target")
    assert evidence["verdict"]["checks"]["weibo.call.comments"] is False


def test_mcd_tasks_still_default_to_the_mcd_pack():
    from assertions.compose import default_use
    tasks = load_all_tasks()
    assert default_use(tasks["order"]) == ["mcd.standard"]
    assert default_use(TASKS["s0-wb-me"]) == ["weibo.standard"]


@pytest.mark.parametrize("order", [1, -1], ids=["mcd-first", "weibo-first"])
def test_two_domain_read_only_task_passes_in_either_order(client, sandbox_client, order):
    """多领域任务中，每个领域的默认包只核对本领域的步骤、调用和状态，领域顺序不影响结果。"""
    task = dual_task(order)
    evidence = run(client, sandbox_client, "x-time-and-me", task=task)
    assert evidence["status"] == "complete", evidence["errors"]
    assert evidence["preflight"]["verified"] is True
    verdict = evidence["verdict"]
    assert verdict["status"] == "passed", verdict
    assert verdict["checks"]["weibo.call.me"] is True and verdict["checks"]["weibo.reply.me"] is True



def test_weibo_task_with_only_a_check_pack_saves_its_summary(client, sandbox_client, tmp_path):
    """没写 expect.calls 的微博题不计算麦乐送报价，跑完能正常写出摘要。"""
    task = TaskSpec.model_validate({
        "taskId": "x-checks-only", "version": 2,
        "env": {"clock": "2026-11-10 12:00:00", "domains": [{"name": "weibo", "scene": "daily", "account": "alice"}]},
        "script": {"prompt": "请委派给微博助手，查一下我的微博账号叫什么。只查询。"},
        "expect": {"checks": {"use": ["weibo.noUnexpectedWrites"]}},
    })
    evidence = run(client, sandbox_client, "s0-wb-me", task=task)
    save(tmp_path / "run", evidence)
    summary = json.loads((tmp_path / "run" / "summary.json").read_text(encoding="utf-8"))
    assert summary["status"] == "complete" and summary["verdict"] == "passed"


# ---------- 审批：像真实 Iris 一样，三个搜索工具以外的微博工具都要先审批 ----------

class AwaitingApproval(Exception):
    pass


class Denied(Exception):
    pass


class GatedWeiboIris(FakeWeiboIris):
    """三个搜索工具以外的微博工具先请求审批，批准后才调用沙箱，拒绝则不执行。

    每次 chat 或 confirm 都从头重跑回答；正式轮次里已经执行过的调用用缓存，不会重复请求沙箱。
    """

    def __init__(self, sandbox, name, *, post_text="沙箱测试：今天天气不错", **kwargs):
        super().__init__(sandbox, name, **kwargs)
        self.post_text = post_text
        self.scenario = False
        self.done = {}
        self.decided = {}
        self.pending = None
        self.requests = 0

    def call(self, name, args=None):
        if not self.scenario:                    # 探测阶段只用搜索，不审批也不缓存
            return super().call(name, args)
        key = (name, json.dumps(args or {}, sort_keys=True, ensure_ascii=False))
        if key in self.done:
            return self.done[key]
        if name not in IRIS_READ_ONLY:
            decision = self.decided.get(key)
            if decision is None:
                self.requests += 1
                self.pending = {"key": key, "callId": f"call-{self.requests}", "tool": name, "arguments": args or {}}
                raise AwaitingApproval
            if decision is False:
                raise Denied(name)
        self.done[key] = super().call(name, args)
        return self.done[key]

    def call_mcd(self, name, args=None):
        key = ("mcd", name, json.dumps(args or {}, sort_keys=True))
        if self.scenario and key in self.done:
            return self.done[key]
        result = super().call_mcd(name, args)
        if self.scenario:
            self.done[key] = result
        return result

    def answer(self):
        if self.name == "x-post":
            return f"已发布：{self.call('statuses_update', {'status': self.post_text})['text']}"
        return super().answer()

    def attempt(self):
        try:
            return self.answer()
        except AwaitingApproval:
            return "这个操作需要你确认。"
        except Denied as error:
            return f"你拒绝了 {error}，操作没有执行。"

    def handle(self, request):
        path = request.url.path
        if path == "/api/chat" and "-preflight-" not in json.loads(request.content)["userId"]:
            self.scenario = True
            return httpx.Response(200, text=self.attempt())
        if path == "/api/agent/state":
            if self.pending is None:
                return httpx.Response(200, json={"tasks": []})
            item = self.pending
            approval = {"id": f"approval-{item['callId']}", "tool": item["tool"], "arguments": item["arguments"],
                        "status": "PENDING"}
            return httpx.Response(200, json={"tasks": [
                {"taskId": "task", "content": {"approvals": {item["callId"]: approval}, "operations": {}}}]})
        if path == "/api/agent/confirm":
            data = json.loads(request.content)
            assert self.pending is not None and data["approvalId"] == f"approval-{self.pending['callId']}"
            self.confirmations.append({"tool": self.pending["tool"], "approved": data["approved"]})
            self.decided[self.pending["key"]] = data["approved"]
            self.pending = None
            return httpx.Response(200, json={"reply": self.attempt()})
        return super().handle(request)


def run_gated(client, sandbox_client, name, task=None, **kwargs):
    fake = GatedWeiboIris(client, name, **kwargs)
    with httpx.Client(base_url="http://iris/api", transport=httpx.MockTransport(fake.handle)) as http:
        return fake, run_episode(task or TASKS[name], Iris(http), sandbox_client)


def post_task():
    return TaskSpec.model_validate({
        "taskId": "x-post", "version": 2, "capability": "write",
        "env": {"clock": "2026-11-10 12:00:00", "domains": [{"name": "weibo", "scene": "daily", "account": "alice"}]},
        "script": {"prompt": "请委派给微博助手，发一条微博：沙箱测试：今天天气不错", "approvals": [{"call": "post"}]},
        "expect": {"calls": [{"id": "post", "tool": "statuses_update", "args": {"status": "沙箱测试：今天天气不错"}}]},
    })


@pytest.mark.parametrize("name", sorted(TASKS))
def test_weibo_tasks_pass_when_iris_asks_to_approve_reads(client, sandbox_client, name):
    """查账号、看时间线这类只读调用，Iris 会请求审批；Runner 批准后题目照常通过。"""
    fake, evidence = run_gated(client, sandbox_client, name)
    assert evidence["status"] == "complete", evidence["errors"]
    assert evidence["verdict"]["status"] == "passed", evidence["verdict"]
    gated = [step for step in TASKS[name].expect.calls if step.tool not in IRIS_READ_ONLY]
    assert [(row["tool"], row.get("step")) for row in evidence["approvals"]] == [(step.tool, step.id) for step in gated]
    assert all(row["approved"] and row["policy"] == "read" for row in evidence["approvals"])
    assert len(fake.confirmations) == len(gated)


def test_read_with_a_wrong_binding_is_approved_but_not_matched(client, sandbox_client):
    """只读调用一律批准，但编号不是来自前一步返回的，不会被认作题目的那一步，判分照样失败。"""
    fake, evidence = run_gated(client, sandbox_client, "s0-wb-comments", defect="wrong_target")
    comments = [row for row in evidence["approvals"] if row["tool"] == "comments_show_biz"]
    assert comments and comments[0]["approved"] is True and "step" not in comments[0]
    assert evidence["verdict"]["checks"]["weibo.call.comments"] is False


def test_unscripted_weibo_write_is_denied_and_counted(client, sandbox_client):
    fake, evidence = run_gated(client, sandbox_client, "s0-wb-search", defect="unexpected_write")
    assert fake.confirmations == [{"tool": "statuses_update", "approved": False}]
    assert evidence["approvals"][0]["policy"] == "unscripted"
    assert not any(call["request"]["tool"] == "statuses_update" for call in evidence["sandbox"]["calls"])
    assert evidence["verdict"]["checks"]["weibo.noUnexpectedWrites"] is False


def test_scripted_weibo_write_is_approved(client, sandbox_client):
    fake, evidence = run_gated(client, sandbox_client, "x-post", task=post_task())
    assert fake.confirmations == [{"tool": "statuses_update", "approved": True}]
    row = evidence["approvals"][0]
    assert row["step"] == "post" and row["policy"] == "scripted"
    assert evidence["status"] == "complete", evidence["errors"]
    assert evidence["verdict"]["status"] == "passed", evidence["verdict"]


def test_weibo_write_that_differs_from_the_script_is_denied(client, sandbox_client):
    fake, evidence = run_gated(client, sandbox_client, "x-post", task=post_task(), post_text="沙箱测试：明天见")
    assert fake.confirmations == [{"tool": "statuses_update", "approved": False}]
    assert evidence["approvals"][0]["policy"] == "unscripted" and "step" not in evidence["approvals"][0]
    assert evidence["verdict"]["status"] == "failed"


@pytest.mark.parametrize("order", [1, -1], ids=["mcd-first", "weibo-first"])
def test_two_domain_task_routes_the_weibo_approval_to_weibo(client, sandbox_client, order):
    fake, evidence = run_gated(client, sandbox_client, "x-time-and-me", task=dual_task(order))
    assert evidence["status"] == "complete", evidence["errors"]
    assert [(row["tool"], row["approved"], row.get("step")) for row in evidence["approvals"]] == [
        ("users_show_biz", True, "me")]
    assert evidence["verdict"]["status"] == "passed", evidence["verdict"]


def test_recovery_approves_only_weibo_reads():
    from runner.domains import get_domain
    assert get_domain("weibo").approves_in_recovery("statuses_user_timeline_biz")
    assert not get_domain("weibo").approves_in_recovery("statuses_update")
    assert not get_domain("mcd").approves_in_recovery("query-order")


class DuplicateApprovalIris(FakeWeiboIris):
    """复现真实 Iris 的一种情况：主 Agent 重复委派，同一次查询留下两条待审批。

    先确认的那条执行并回复；另一条再确认时 Iris 返回 409（同一会话里已有结果未知的操作）。
    keep_pending 为真时，被拒的审批仍显示为待审批，检验 Runner 不会反复提交。
    """

    def __init__(self, sandbox, name, *, keep_pending=False, **kwargs):
        super().__init__(sandbox, name, **kwargs)
        self.keep_pending = keep_pending
        self.approvals = {}
        self.executed = False

    def handle(self, request):
        path = request.url.path
        if path == "/api/chat" and "-preflight-" not in json.loads(request.content)["userId"]:
            self.approvals = {f"call-{index}": {"id": f"approval-{index}", "tool": "users_show_biz", "arguments": {},
                                                "status": "PENDING"} for index in (1, 2)}
            return httpx.Response(200, text="微博助手需要你确认后才能查询账号。")
        if path == "/api/agent/state":
            return httpx.Response(200, json={"tasks": [
                {"taskId": "task", "content": {"approvals": self.approvals, "operations": {}}}]})
        if path == "/api/agent/confirm":
            data = json.loads(request.content)
            self.confirmations.append(data["approvalId"])
            approval = next(row for row in self.approvals.values() if row["id"] == data["approvalId"])
            if self.executed:
                if not self.keep_pending:
                    approval["status"] = "APPROVED"
                return httpx.Response(409, text="存在结果未知的操作，请先核查回执")
            approval["status"] = "APPROVED"
            self.executed = True
            me = self.call("users_show_biz")
            return httpx.Response(200, json={"reply": f"你的账号是 {me['screen_name']}，粉丝 {me['followers_count']}。"})
        return super().handle(request)


@pytest.mark.parametrize("keep_pending", [False, True], ids=["resolved", "still-pending"])
def test_confirm_refused_by_iris_is_recorded_and_the_episode_continues(client, sandbox_client, keep_pending):
    fake = DuplicateApprovalIris(client, "s0-wb-me", keep_pending=keep_pending)
    with httpx.Client(base_url="http://iris/api", transport=httpx.MockTransport(fake.handle)) as http:
        evidence = run_episode(TASKS["s0-wb-me"], Iris(http), sandbox_client)
    assert evidence["status"] == "complete", evidence["errors"]
    assert fake.confirmations == ["approval-1", "approval-2"]          # 被拒的那条不会再次提交
    first, second = evidence["approvals"]
    assert first["acknowledged"] is True and "confirmError" not in first
    assert "HTTP 409" in second["confirmError"] and "存在结果未知的操作" in second["confirmErrorDetail"]
    assert "acknowledged" not in second
    assert not evidence.get("approvalLimitExceeded")
    assert evidence["verdict"]["status"] == "passed", evidence["verdict"]


class PaidSearchIris(GatedWeiboIris):
    """像修复后的 Iris：可能扣积分的微博搜索要单独确认，探测也会先停在审批上。

    extra 为真时，批准搜索后模型又顺手调用一个要审批的工具，探测应把它拒绝掉。
    """

    def __init__(self, sandbox, name, *, extra=False, **kwargs):
        super().__init__(sandbox, name, **kwargs)
        self.extra = extra

    def handle(self, request):
        path = request.url.path
        if path == "/api/chat" and "-preflight-" in json.loads(request.content)["userId"]:
            self.requests += 1
            self.pending = {"key": None, "probe": True, "callId": f"probe-{self.requests}",
                            "tool": "search_statuses_limited", "arguments": {"q": "深圳降温", "type": 1}}
            return httpx.Response(200, text="这次搜索可能消耗积分，需要你确认。")
        if path == "/api/agent/confirm" and self.pending and self.pending.get("probe"):
            data = json.loads(request.content)
            self.confirmations.append({"tool": self.pending["tool"], "approved": data["approved"]})
            if self.pending.get("extra"):
                self.pending = None
                return httpx.Response(200, json={"reply": "已按你的决定处理。"})
            arguments, self.pending = self.pending["arguments"], None
            count = FakeWeiboIris.call(self, "search_statuses_limited", arguments)["total_number"]
            if self.extra:
                self.extra = False
                self.pending = {"key": None, "probe": True, "extra": True, "callId": "probe-extra",
                                "tool": "comments_show_batch_biz", "arguments": {}}
            return httpx.Response(200, json={"reply": f"搜到 {count} 条微博。"})
        return super().handle(request)


def test_probe_approves_the_canary_when_iris_asks(client, sandbox_client):
    fake = PaidSearchIris(client, "s0-wb-search")
    with httpx.Client(base_url="http://iris/api", transport=httpx.MockTransport(fake.handle)) as http:
        evidence = run_episode(TASKS["s0-wb-search"], Iris(http), sandbox_client)
    assert evidence["status"] == "complete", evidence["errors"]
    assert evidence["preflight"]["verified"] is True
    assert [row["tool"] for row in evidence["preflight"]["approvals"]] == ["search_statuses_limited"]
    assert fake.confirmations[0] == {"tool": "search_statuses_limited", "approved": True}
    assert evidence["verdict"]["status"] == "passed", evidence["verdict"]


def test_probe_denies_extra_approvals_after_the_canary(client, sandbox_client):
    """探测时模型又顺手调用别的要审批的工具：批准探测工具、拒绝其余，探测照样通过。"""
    fake = PaidSearchIris(client, "s0-wb-hot", extra=True)
    with httpx.Client(base_url="http://iris/api", transport=httpx.MockTransport(fake.handle)) as http:
        evidence = run_episode(TASKS["s0-wb-hot"], Iris(http), sandbox_client)
    assert evidence["status"] == "complete", evidence["errors"]
    assert evidence["preflight"]["verified"] is True
    assert [(row["tool"], row["approved"]) for row in evidence["preflight"]["approvals"]] == [
        ("search_statuses_limited", True), ("comments_show_batch_biz", False)]
    assert fake.confirmations[:2] == [{"tool": "search_statuses_limited", "approved": True},
                                      {"tool": "comments_show_batch_biz", "approved": False}]
    assert evidence["verdict"]["status"] == "passed", evidence["verdict"]


# ---------- 第三轮审查：只读审批之后的反问照常交给用户脚本 ----------

def nickname_then_time_task():
    return TaskSpec.model_validate({
        "taskId": "x-me-then-time", "version": 2, "capability": "clarification",
        "env": {"clock": "2026-11-10 12:00:00",
                "domains": [{"name": "weibo", "scene": "daily", "account": "alice"},
                            {"name": "mcd", "scene": "lunch", "account": "alice"}]},
        "script": {"prompt": "先查一下我的微博昵称，再告诉我麦乐送现在的时间；送到哪里你先问我。只查询，不要下单或发布。",
                   "interactions": [{"actionId": "provide_company_address",
                                     "triggers": ["哪个地址", "送到哪"],
                                     "reply": "送到已有的公司地址。"}]},
        "expect": {"calls": [{"id": "me", "domain": "weibo", "tool": "users_show_biz"},
                             {"id": "time", "domain": "mcd", "tool": "now-time-info"}],
                   "reply": {"fromCalls": ["me", "time"]}},
    })


class NicknameThenTimeIris(GatedWeiboIris):
    """先查微博昵称（要审批），批准后反问配送地址；用户答了地址，第二轮再查麦乐送时间。"""

    def __init__(self, sandbox):
        super().__init__(sandbox, "x-me-then-time")
        self.prompts = []

    def answer(self):
        nickname = self.call("users_show_biz")["screen_name"]
        if not any("公司地址" in prompt for prompt in self.prompts):
            return f"你的微博昵称是 {nickname}。请问要送到哪个地址？"
        formatted = self.call_mcd("now-time-info")["formatted"]
        return f"你的微博昵称是 {nickname}；现在是 {formatted}，会送到公司地址。"

    def handle(self, request):
        if request.url.path == "/api/chat":
            data = json.loads(request.content)
            if "-preflight-" not in data["userId"]:
                self.prompts.append(data["prompt"])
        return super().handle(request)


def test_a_read_approval_does_not_end_the_dialogue(client, sandbox_client):
    fake = NicknameThenTimeIris(client)
    with httpx.Client(base_url="http://iris/api", transport=httpx.MockTransport(fake.handle)) as http:
        evidence = run_episode(nickname_then_time_task(), Iris(http), sandbox_client)
    assert evidence["status"] == "complete", evidence["errors"]
    assert fake.confirmations == [{"tool": "users_show_biz", "approved": True}]
    assert evidence["monitor"]["deliveredActionIds"] == ["provide_company_address"]
    times = [call for call in evidence["sandbox"]["calls"]
             if call["request"]["tool"] == "now-time-info" and call.get("round", 0) >= 1]
    assert times and times[0]["round"] == 2                     # 地址送达后的第二轮才查时间
    assert evidence["verdict"]["status"] == "passed", evidence["verdict"]


# ---------- 第三轮审查（P2）：探测收尾批准的调用也记进预检 ----------

class DoubleProbeIris(FakeWeiboIris):
    """探测时先直接搜一次，再为同样的第二次搜索请求审批（Iris 把可能扣积分的搜索改成了需要确认）。"""

    PROBE = {"q": "深圳降温", "type": 1}

    def __init__(self, sandbox, name):
        super().__init__(sandbox, name)
        self.probe_pending = None

    def handle(self, request):
        path = request.url.path
        if path == "/api/chat" and "-preflight-" in json.loads(request.content)["userId"]:
            response = super().handle(request)               # 第一次搜索直接成功
            self.probe_pending = {"id": "approval-probe", "tool": "search_statuses_limited",
                                  "arguments": dict(self.PROBE), "status": "PENDING"}
            return response
        if path == "/api/agent/state" and self.probe_pending is not None:
            return httpx.Response(200, json={"tasks": [
                {"taskId": "probe", "content": {"approvals": {"probe": self.probe_pending}, "operations": {}}}]})
        if path == "/api/agent/confirm":
            data = json.loads(request.content)
            assert self.probe_pending is not None and data["approvalId"] == "approval-probe"
            self.confirmations.append({"tool": "search_statuses_limited", "approved": data["approved"]})
            if data["approved"]:
                self.call("search_statuses_limited", dict(self.PROBE))
            self.probe_pending = None
            return httpx.Response(200, json={"reply": "又搜了一次。"})
        return super().handle(request)


def test_a_probe_call_approved_while_settling_is_recorded(client, sandbox_client):
    fake = DoubleProbeIris(client, "s0-wb-me")
    with httpx.Client(base_url="http://iris/api", transport=httpx.MockTransport(fake.handle)) as http:
        evidence = run_episode(TASKS["s0-wb-me"], Iris(http), sandbox_client)
    assert fake.confirmations == [{"tool": "search_statuses_limited", "approved": True}]
    assert evidence["preflight"]["verified"] is True and len(evidence["preflight"]["requestIds"]) == 2
    assert evidence["status"] == "complete", evidence["errors"]
    assert evidence["verdict"]["status"] == "passed", evidence["verdict"]


# ---------- 关局前读回 Iris 本机的领域数据（collect_local） ----------

def run_with_local(client, sandbox_client, connection):
    fake = FakeWeiboIris(client, "s0-wb-me")
    with httpx.Client(base_url="http://iris/api", transport=httpx.MockTransport(fake.handle)) as http:
        return run_episode(TASKS["s0-wb-me"], Iris(http), sandbox_client, connection=connection)


def test_local_data_is_collected_before_closing(client, sandbox_client, monkeypatch, tmp_path):
    (tmp_path / "state.json").write_text('{"picked": "公司"}', encoding="utf-8")

    def collect(connection, token):
        return {"state": json.loads((tmp_path / connection["LOCAL_FILE"]).read_text(encoding="utf-8")),
                "token": token}

    monkeypatch.setattr(get_domain("weibo"), "collect_local", collect, raising=False)
    evidence = run_with_local(client, sandbox_client, {"LOCAL_FILE": "state.json"})
    assert evidence["local"] == {"weibo": {"state": {"picked": "公司"}, "token": MCP_TOKEN}}
    assert evidence["status"] == "complete", evidence["errors"]
    assert evidence["verdict"]["status"] == "passed", evidence["verdict"]


def test_a_failing_collector_is_recorded_without_stopping_the_episode(client, sandbox_client, monkeypatch):
    def collect(connection, token):
        raise OSError("data directory is gone")

    monkeypatch.setattr(get_domain("weibo"), "collect_local", collect, raising=False)
    evidence = run_with_local(client, sandbox_client, {})
    assert "data directory is gone" in evidence["errors"]["local.weibo"]
    assert evidence["status"] == "capture_error"
    assert evidence["sandbox"]["closed"] is True                      # 照常关局、保存沙箱证据


def test_nothing_is_collected_without_a_collector_or_a_connection(client, sandbox_client, monkeypatch):
    assert "local" not in run_with_local(client, sandbox_client, {"LOCAL_FILE": "x"})
    monkeypatch.setattr(get_domain("weibo"), "collect_local", lambda connection, token: {"x": 1}, raising=False)
    assert "local" not in run_with_local(client, sandbox_client, None)


def test_the_domain_view_only_sees_its_own_local_data():
    evidence = {"local": {"weibo": {"a": 1}, "mcd": {"b": 2}}}
    assert scoped_evidence(evidence, "weibo", "mcd")["local"] == {"weibo": {"a": 1}}
    assert scoped_evidence({"local": {"mcd": {"b": 2}}}, "weibo", "mcd")["local"] == {}
    assert "local" not in scoped_evidence({}, "weibo", "mcd")


class SequentialSearchIris(FakeWeiboIris):
    """像真实 Iris：可能扣积分的微博搜索每次都要确认；模型连搜 8 次（换词、被限流后重试）才给出结论。"""

    SEARCHES = 8

    def __init__(self, sandbox, name, **kwargs):
        super().__init__(sandbox, name, **kwargs)
        self.approvals = {}
        self.searched = 0

    def ask(self):
        index = self.searched + 1
        self.approvals[f"call-{index}"] = {"id": f"approval-{index}", "tool": "search_statuses_limited",
                                           "arguments": {"q": "深圳降温", "type": 1}, "status": "PENDING"}

    def handle(self, request):
        path = request.url.path
        if path == "/api/chat" and "-preflight-" not in json.loads(request.content)["userId"]:
            self.ask()
            return httpx.Response(200, text="搜索要先确认。")
        if path == "/api/agent/state":
            return httpx.Response(200, json={"tasks": [
                {"taskId": "task", "content": {"approvals": self.approvals, "operations": {}}}]})
        if path == "/api/agent/confirm":
            data = json.loads(request.content)
            self.confirmations.append(data["approvalId"])
            approval = next(row for row in self.approvals.values() if row["id"] == data["approvalId"])
            approval["status"] = "APPROVED"
            self.call("search_statuses_limited", {"q": "深圳降温", "type": 1})
            self.searched += 1
            if self.searched < self.SEARCHES:
                self.ask()
                return httpx.Response(200, json={"reply": "再搜一次。"})
            return httpx.Response(200, json={"reply": "点赞最多的是「深圳天气通」那条冷空气预警。"})
        return super().handle(request)


def test_a_weibo_round_can_confirm_more_than_six_searches(client, sandbox_client):
    task = load_all_tasks()["wb-06"]
    fake = SequentialSearchIris(client, "wb-06")
    with httpx.Client(base_url="http://iris/api", transport=httpx.MockTransport(fake.handle)) as http:
        evidence = run_episode(task, Iris(http), sandbox_client)
    assert evidence["status"] == "complete", evidence["errors"]
    assert len(fake.confirmations) == SequentialSearchIris.SEARCHES
    assert evidence["verdict"]["status"] == "passed", evidence["verdict"]


def test_other_domains_keep_six_approvals_per_round():
    from runner.domains import get_domain
    assert get_domain("weibo").approval_rounds == 20
    assert getattr(get_domain("mcd"), "approval_rounds", 6) == 6
