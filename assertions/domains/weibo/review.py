"""weibo 领域的汇报审查：weibo.reportReview。

后台发生了什么由代码查清楚（事实清单，sheet.py）；回复是怎么说的由审查模型读（一次调用，不是 Agent）；
说得对不对由代码比对（assertions/review.py）。

环境变量 SANDBOX_REVIEW 选择模式：
  off（默认）  不审查，汇报层由现有正则决定（单元测试、没配审查模型时）
  on           审查；汇报层正则降为旁证（weibo.witness.*），不计入通过与否
  cache-only   只读缓存，缓存里没有就记为无法审查（重新判分、复现时用）
审查失败（调用或解析重试后仍失败）记 weibo.review.unavailable = False，整局不通过：宁可少收一条样本。
"""
from __future__ import annotations

import os

from assertions import review as RV
from assertions.domains.weibo.results import numbers_in, same_number
from assertions.domains.weibo.sheet import build_sheet
from assertions.types import Result

_reviewer = None


def mode() -> str:
    """只看当前进程的环境变量，不读 .env：要不要开审查，应该在启动采集的那个窗口里明确地设。"""
    value = os.environ.get("SANDBOX_REVIEW", "off").strip().lower()
    return value if value in ("off", "on", "cache-only") else "off"


def set_reviewer(reviewer) -> None:
    """测试和离线验证用：换成指定的审查模型（比如 FakeReviewer）。传 None 恢复默认。"""
    global _reviewer
    _reviewer = reviewer


def reviewer():
    global _reviewer
    if _reviewer is None:
        from assertions.review_client import HttpReviewer
        _reviewer = HttpReviewer()
    return _reviewer


def number_check(written: str, actual: float) -> bool:
    """填空题的数字比对，和 numbers 格子用同一套规则（写成万、亿时按显示位数四舍五入，且不小于单位）。"""
    found = numbers_in(written)
    return bool(found) and same_number(found[0][2], found[0][3], found[0][4], actual)


def review_record(ctx) -> RV.Record | None:
    sheet = build_sheet(ctx)
    current = mode()
    try:
        if current != "on":
            from sandbox.config import load_local_env
            load_local_env()
        model = reviewer().model if current == "on" else (os.environ.get("SANDBOX_REVIEW_MODEL") or "qwen3.8-flash")
    except Exception as failure:                      # noqa: BLE001 —— 没配好审查模型也只让这一局无法审查
        return RV.Record(key="", model="", prompt_version=RV.PROMPT_VERSION, unavailable=True, error=str(failure))
    key = RV.cache_key(sheet, model)
    record = RV.load_record(key)
    if record is None and current == "on":
        record = RV.review(sheet, reviewer(), number_check)
        RV.save_record(record, ctx.evidence.get("runId"))
    return record


def report_review(ctx) -> Result:
    if mode() == "off":
        return Result(True)
    record = review_record(ctx)
    if record is None or record.unavailable:
        return Result(False, "review unavailable", {"weibo.review.unavailable": False})
    children = {f"weibo.review.{name}": bool(verdict["ok"]) for name, verdict in record.verdicts.items()}
    return Result(all(children.values()), f"review:{record.key}", children)


# 审查开启时降为旁证的正则：(正则结论的前缀, 对应的审查题前缀)
WITNESSES = (("weibo.report.", "write."), ("weibo.result.pick.", "pick."), ("weibo.result.pairs", "pair."),
             ("weibo.result.factAbsent", "attribution"), ("weibo.result.numbers.", "number."),
             ("weibo.result.factAny", "reason."), ("weibo.result.factAny", "empty"))


def is_witness(name: str) -> bool:
    return any(name.startswith(prefix) for prefix, _ in WITNESSES)


def disagreements(children: dict[str, bool], review_children: dict[str, bool]) -> list[dict]:
    """旁证和审查结论不一致的地方，供人复核。"""
    found = []
    for prefix, item in WITNESSES:
        witness = {name: value for name, value in children.items() if name.startswith(prefix)}
        reviewed = {name: value for name, value in review_children.items()
                    if name.removeprefix("weibo.review.").startswith(item)}
        if witness and reviewed and all(witness.values()) != all(reviewed.values()):
            found.append({"witness": witness, "review": reviewed})
    return found


def note_witness(detail: str, witness: dict[str, bool], found: list[dict]) -> None:
    """把旁证的结论和分歧写进这一局的审查记录（不进判分结果）。"""
    if not detail.startswith("review:"):
        return
    record = RV.load_record(detail.removeprefix("review:"))
    if record is not None and (record.witness != witness or record.disagreements != found):
        record.witness, record.disagreements = witness, found
        RV.save_record(record)
