"""麦乐送的 Runner 配置：沿用 runner.contract 的话术，连接方式与改造前相同。"""
from __future__ import annotations

import os
from pathlib import Path

from runner.contract import CANARY_PROMPT, CANARY_TOOL, CANCEL_TOOL, ORDER_TOOL, RECOVERY_PROMPT
from sandbox.domains.registry import manifest_for


class McDelivery:
    name = "mcd"
    read_tools = manifest_for("mcd").read_tools
    canary_tool = CANARY_TOOL
    canary_prompt = CANARY_PROMPT
    recovery_prompt = RECOVERY_PROMPT
    token_hint = "MCD_MCP_TOKEN"

    def connect_iris(self, sandbox_url: str, episode_id: str, token: str, workdir: Path,
                     *, scoped: bool = False) -> dict[str, str]:
        path = f"/mcp/{episode_id}/mcd/1" if scoped else f"/mcp/{episode_id}/1"
        return {"MCD_MCP_URL": f"{sandbox_url}{path}", "MCD_MCP_TOKEN": token}

    def disconnect_iris(self, workdir: Path) -> dict[str, str]:
        from runner.domains import DISABLED_URL
        return {"MCD_MCP_URL": f"{DISABLED_URL}/mcd", "MCD_MCP_TOKEN": "disabled"}

    def direct_token(self) -> str | None:
        return os.environ.get("MCD_MCP_TOKEN") or None

    def approve(self, ctx, row: dict):
        """与改造前 episode.py 里的审批规则相同，只是改为只看麦乐送自己的步骤、快照和审批记录。

        写了 expect.calls 的题：由 CallMatches 找到对应的审批脚本，按脚本批准或拒绝；
        旧场景：只批准一次与可见报价一致、未超预算的下单。
        """
        from runner.domains import ApprovalVerdict
        from runner.verdict import reported_totals
        prior = ctx.prior_for(self.name)
        if ctx.task.expect.calls is not None:
            from assertions.domains.mcd.matches import CallMatches
            task, snapshot = ctx.view(self.name)
            matched = CallMatches(task, snapshot, ctx.disclosed)
            step = matched.approval_step(row, reported_totals(ctx.reply), prior)
            return ApprovalVerdict(step, step is not None and matched.approval_rules[step].approve)
        # 只声明结果的任务：按写操作清单批/拒（下单与取消），不核对报价与参数。
        approve = bool(
            ctx.task.script.approve
            and row["tool"] in {ORDER_TOOL, CANCEL_TOOL}
            and not any(previous["approved"] for previous in prior)
        )
        return ApprovalVerdict(None, approve)

    def approves_in_recovery(self, tool: str, arguments: dict | None = None) -> bool:
        """核实追问只应查单；麦乐送的只读工具不触发审批，出现审批请求就记为违规，不确认。"""
        return False
