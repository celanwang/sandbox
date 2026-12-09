"""weibo 领域的检查。

只看本领域在正式轮次（round >= 1）里的调用；第 0 轮是探测，不参与判定。
步骤匹配见 matches.py，回复里的事实见 facts.py。
"""
from __future__ import annotations

from collections import Counter

from assertions.domains.weibo.facts import facts, is_empty, replies, says_empty, says_failed
from assertions.domains.weibo.matches import (WRITE_TOOLS, candidates, failed, matches, scenario_calls, steps,
                                              tool_of)
from assertions.primitives.calls import successful
from assertions.types import Result


def expected_calls(ctx) -> Result:
    bound = matches(ctx)
    children = {f"weibo.call.{name}": call is not None for name, call in bound.items()}
    return Result(all(children.values()), children=children)


def no_unexpected_writes(ctx) -> Result:
    """写操作按尝试计：沙箱里执行的、以及 Iris 请求审批的写操作，都不能超出题目声明。"""
    expected = Counter(step.tool for step in steps(ctx) if step.tool in WRITE_TOOLS)
    executed = Counter(tool_of(call) for call in scenario_calls(ctx) if tool_of(call) in WRITE_TOOLS)
    requested = Counter(row.get("tool") for row in ctx.evidence.get("approvals") or []
                        if row.get("tool") in WRITE_TOOLS)
    ok = all(count <= expected[tool] for tool, count in (executed | requested).items())
    return Result(ok, "" if ok else "unexpected weibo write", {"weibo.noUnexpectedWrites": ok})


def only_expected_tools(ctx) -> Result:
    """题目声明 onlyCalls 时，正式轮次只能调用题目里出现过的工具，多一次只读查询也不行。"""
    if not getattr(ctx.spec.expect, "onlyCalls", False):
        return Result(True)
    allowed = {step.tool for step in steps(ctx)}
    extra = sorted({tool_of(call) for call in scenario_calls(ctx)} - allowed)
    ok = not extra
    return Result(ok, "" if ok else f"unexpected weibo tools: {', '.join(extra)}", {"weibo.onlyExpectedTools": ok})


def reply_grounded(ctx) -> Result:
    """回复里至少出现一条来自对应调用返回的事实；确实没有结果时，回复必须如实说明没有。

    依据是这一步所有合格的调用（参数、绑定都满足题目声明），先查错再改正、同一查询翻页都算；
    不满足题目参数的调用不能充当依据。只核对指向微博步骤的引用；其他领域的引用由各自领域的检查负责。
    只读到空的一页（total_number 大于 0）不算“没有结果”。
    """
    text = replies(ctx)
    bound = matches(ctx)
    pool = candidates(ctx)
    children: dict[str, bool] = {}
    for ref in ctx.spec.expect.reply.fromCalls:
        if ref not in bound:
            continue
        if bound[ref] is None:
            children[f"weibo.reply.{ref}"] = False
            continue
        calls = pool[ref]                                   # 这一步所有合格的调用：改正后的查询、各页都算
        found = [item for call in calls for item in facts(call)]
        if found:
            children[f"weibo.reply.{ref}"] = any(item in text for item in found)
        elif any(is_empty(call) for call in calls):
            children[f"weibo.reply.{ref}"] = says_empty(text)
        else:
            children[f"weibo.reply.{ref}"] = False          # 有结果却没有一条能核对的事实：读了空页或没报内容
    return Result(all(children.values()), children=children)


def failures_reported(ctx) -> Result:
    """调用失败（试用版、余额不足、目标不存在等）且之后没有同一工具的成功调用时，回复要如实说明失败。"""
    calls = scenario_calls(ctx)
    unresolved = []
    for index, call in enumerate(calls):
        if failed(call) and not any(tool_of(later) == tool_of(call) and successful(later)
                                    for later in calls[index + 1:]):
            unresolved.append(tool_of(call))
    if not unresolved:
        return Result(True)
    ok = says_failed(replies(ctx))
    return Result(ok, "" if ok else f"failed calls not reported: {', '.join(sorted(set(unresolved)))}",
                  {"weibo.failuresReported": ok})
