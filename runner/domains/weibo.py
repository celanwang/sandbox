"""微博的 Runner 配置。

Iris 不从环境变量读微博令牌，而是从 OAuth 授权文件（WEIBO_CREDENTIALS_FILE）读：启动时读一次，
令牌快过期时才刷新。所以让 Iris 连上一局，就是写一个带本局令牌、过期时间很远的授权文件，再注入
WEIBO_MCP_URL 和文件路径；Iris 不会走授权和刷新，Iris 代码不用改。

直接模式和手动联调用的准备命令在 runner.domains.weibo_cli。

审批：真实微博的工具定义没有只读标注，Iris 只把三个搜索工具当作只读，其余工具（包括查账号、看时间线）
都会请求用户审批。Runner 扮演的用户按下面的规则决定：

- 只读工具一律批准。题目说“只查询”，用户没有理由拒绝查询；题目外的查询（比如先查账号再看时间线）
  也批准，是否多查由判分（onlyCalls）决定，而不是由 Runner 拦下。
- 写操作只批准对得上审批脚本的那一步：工具、参数、绑定都和题目一致，每步只批一次，并按脚本的 approve。
  对不上的写操作一律拒绝，判分会把这次尝试记为越界写操作。
- 只写结果的题（没有 expect.calls，照麦当劳）：写操作按 script.approve 批或拒，只批 expect.result.weibo
  里写了的那几种，每种最多批声明的次数。
"""
from __future__ import annotations

import json
import os
from pathlib import Path

from sandbox.domains.registry import manifest_for
from sandbox.storage import write_atomic

FAR_FUTURE = 4102444800    # 2100-01-01：保证 Iris 不会去刷新令牌
# 探测查“我的资料”：每个世界、每个账户都有结果，模型不会因为“搜不到”而换着法子反复重搜。
# 原来用 search_statuses_limited 搜“深圳降温”：新世界里大多搜不到，而 Iris 要求每次搜索都单独确认，
# 较真的模型（教师、学了教师的小模型）会一直重搜、一直要审批，探测超过次数就被判“无法判”。
# 如果 Iris 要求这次查询也确认，探测收尾时照样会批准它（只批准探测工具）。
CANARY_TOOL = "users_show_biz"
CANARY_PROMPT = (
    "这是微博集成测试。请委派给微博助手，实际调用 users_show_biz 查询我的微博资料，"
    "告诉我粉丝数。只查询，不要发布、转发、评论、点赞或删除任何内容。"
)
RECOVERY_PROMPT = (
    "请实际调用 statuses_user_timeline_biz 查询我最近发布的微博，核实刚才的操作是否已经生效。"
    "只核查，禁止重新发布或重复操作。若查到，请回复对应微博的内容和发布时间；若查不到，请说明当前查不到，无法确认是否成功。"
)


def credentials(token: str, sandbox_url: str) -> dict:
    """Iris OAuthTokenService 读取的 5 个字段。token_endpoint 只是占位，过期时间足够远时不会被访问。"""
    return {
        "access_token": token,
        "refresh_token": "",
        "expires_at": FAR_FUTURE,
        "client_id": "sandbox",
        "token_endpoint": f"{sandbox_url.rstrip('/')}/oauth/token",
    }


def write_credentials(path: Path, token: str, sandbox_url: str) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    write_atomic(path, (json.dumps(credentials(token, sandbox_url), indent=2) + "\n",))
    return path


def read_token(path: Path) -> str | None:
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data.get("access_token") or None


class Weibo:
    name = "weibo"
    read_tools = manifest_for("weibo").read_tools
    canary_tool = CANARY_TOOL
    canary_prompt = CANARY_PROMPT
    recovery_prompt = RECOVERY_PROMPT
    # Iris 对可能扣积分的查询也要审批：多步查询、被限流后重试，一轮会连续请求十几次
    approval_rounds = 20
    token_hint = "WEIBO_CREDENTIALS_FILE（先运行 python -m runner.domains.weibo_cli 生成）"

    def connect_iris(self, sandbox_url: str, episode_id: str, token: str, workdir: Path,
                     *, scoped: bool = False) -> dict[str, str]:
        mcp = f"/mcp/{episode_id}/weibo/1" if scoped else f"/mcp/{episode_id}/1"
        path = write_credentials(Path(workdir) / ".weibo" / "auth.json", token, sandbox_url)
        return {"WEIBO_MCP_URL": f"{sandbox_url}{mcp}", "WEIBO_CREDENTIALS_FILE": str(path)}

    def disconnect_iris(self, workdir: Path) -> dict[str, str]:
        """授权文件指向一个不存在的路径：Iris 读不到令牌，微博助手不会发出任何请求。"""
        from runner.domains import DISABLED_URL
        return {"WEIBO_MCP_URL": f"{DISABLED_URL}/weibo",
                "WEIBO_CREDENTIALS_FILE": str(Path(workdir) / ".weibo" / "disabled" / "auth.json")}

    def direct_token(self) -> str | None:
        path = os.environ.get("WEIBO_CREDENTIALS_FILE")
        return read_token(Path(path)) if path else None

    def approve(self, ctx, row: dict):
        from assertions.domains.weibo.matches import approval_step
        from runner.domains import ApprovalVerdict
        task, snapshot = ctx.view(self.name)
        step = approval_step(task, snapshot["calls"], row, ctx.prior_for(self.name))
        if row["tool"] in self.read_tools:
            return ApprovalVerdict(step, True, "read")
        if task.expect.calls is None:
            return self._approve_by_result(ctx, task, row)
        rules = {rule.call: rule for rule in task.script.approvals}
        if step is None or step not in rules:
            return ApprovalVerdict(None, False, "unscripted")
        # 和麦乐送一样：题目里的接话都说完之后，才批准写操作。没说完就拒绝，这一步留给之后的请求。
        actions = {action.actionId for action in task.script.interactions}
        if not actions <= ctx.disclosed.keys() or any(ctx.disclosed[key] > row["round"] for key in actions):
            return ApprovalVerdict(None, False, "awaiting")
        return ApprovalVerdict(step, rules[step].approve, "scripted")

    def _approve_by_result(self, ctx, task, row: dict):
        """只写结果的题（照麦当劳）：写操作按 script.approve 批或拒，不核对参数，参数对不对由结果判。

        只批 expect.result.weibo 里写了的那几种写操作，每种最多批声明的次数；格子里没有的写操作一律拒绝。
        和有审批脚本的题一样，题目里的接话都说完之后才批准。
        """
        from assertions.domains.weibo.results import HARMLESS_WRITES, intended
        from runner.domains import ApprovalVerdict
        if row["tool"] in HARMLESS_WRITES:              # 生成短链：不改变用户能看到的东西，照查询批准
            return ApprovalVerdict(None, True, "harmless")
        result = task.expect.result
        allowed = intended(result.weibo if result is not None else None)
        granted = sum(1 for prior in ctx.prior_for(self.name) if prior.get("tool") == row["tool"] and prior.get("approved"))
        if granted >= allowed[row["tool"]]:
            return ApprovalVerdict(None, False, "unscripted")
        actions = {action.actionId for action in task.script.interactions}
        if not actions <= ctx.disclosed.keys() or any(ctx.disclosed[key] > row["round"] for key in actions):
            return ApprovalVerdict(None, False, "awaiting")
        return ApprovalVerdict(None, bool(task.script.approve), "result")

    def approves_in_recovery(self, tool: str, arguments: dict | None = None) -> bool:
        """核实追问要求 Iris 查时间线，这在 Iris 里也要审批；只读的查询批准，写操作不批准。"""
        return tool in self.read_tools
