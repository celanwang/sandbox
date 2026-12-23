"""离线验证审查模型（R2-3）：拿已有的试跑证据和反例，跑真实的审查模型，统计准不准。

用法（在 D:\\sandbox 里，先配好 SANDBOX_REVIEW_BASE_URL、SANDBOX_REVIEW_API_KEY）：
  python -m runner.review_offline --batches D:\\sandbox\\runs\\b-20261217-87de --labels tests\\review_labels.yaml ^
         --red-team --repeat 2 --out D:\\review-report [--model qwen3.8-flash]

输出 report.md（指标和需要人看的条目）和 details.jsonl（每一局、每一题的审查结果）。
不写判分缓存，每次都重新调用；改提示词或换模型后直接重跑。
"""
from __future__ import annotations

import argparse
import json
from dataclasses import asdict
from pathlib import Path

import yaml

from assertions import review as RV
from assertions.context import build_context
from assertions.domains.weibo import review as V
from assertions.domains.weibo.sheet import build_sheet
from assertions.review_client import HttpReviewer
from runner.tasks import TASKS_DIR, load_all_tasks

REPORT_KEYS = ("weibo.report.", "weibo.result.pick.", "weibo.result.pairs", "weibo.result.factAbsent",
               "weibo.result.numbers.", "weibo.result.factAny")


def batch_contexts(batch: Path, tasks: dict):
    for folder in sorted(path for path in batch.iterdir() if (path / "evidence.json").is_file()):
        evidence = json.loads((folder / "evidence.json").read_text(encoding="utf-8"))
        spec = tasks.get(evidence.get("taskId"))
        if spec is None or (evidence.get("verdict") or {}).get("status") == "unavailable":
            continue
        yield f"{batch.name}/{evidence['taskId']}", evidence, build_context(evidence, None, spec)


def regex_view(ctx) -> dict[str, bool]:
    """现有正则对汇报层的结论（旁证），用来和审查比较。"""
    from assertions.domains.weibo.pack import PARTS
    children = {}
    for part in PARTS:
        children.update(part(ctx).children)
    return {name: value for name, value in children.items() if name.startswith(REPORT_KEYS)}


def truth_of(label: dict, task_id: str) -> str | None:
    """人工标注：wrong 列出的为“错”；correct 为 all（除 skip）或列出的为“对”；其余不计入准确率。"""
    if task_id in (label.get("skip") or []):
        return None
    if task_id in (label.get("wrong") or []):
        return "wrong"
    listed = label.get("correct")
    if listed == "all" or (isinstance(listed, list) and task_id in listed):
        return "correct"
    return None


def run_once(sheet, reviewer) -> RV.Record:
    return RV.review(sheet, reviewer, V.number_check)


def main(argv=None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--batches", nargs="*", default=[])
    parser.add_argument("--labels", default=None, help="人工标注：哪些真实回复的汇报是对的、哪些是错的")
    parser.add_argument("--red-team", action="store_true", help="同时跑 tests/review_cases.py 里的错误回答")
    parser.add_argument("--repeat", type=int, default=1)
    parser.add_argument("--model", default=None)
    parser.add_argument("--out", required=True)
    args = parser.parse_args(argv)

    reviewer = HttpReviewer(model=args.model)
    tasks = load_all_tasks(TASKS_DIR)
    labels = yaml.safe_load(Path(args.labels).read_text(encoding="utf-8")) if args.labels else {}
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    rows = []

    cases = []
    for batch in map(Path, args.batches):
        label = labels.get(batch.name) or {}
        for name, evidence, ctx in batch_contexts(batch, tasks):
            task_id = name.split("/")[1]
            cases.append((name, ctx, truth_of(label, task_id)))
    if args.red_team:
        from tests.review_cases import RED_TEAM
        from tests.test_weibo_sample_tasks import CASES, episode_context
        for index, (task_id, steps, reply) in enumerate(RED_TEAM):
            cases.append((f"red-team/{index:02d}-{task_id}", episode_context(task_id, steps, reply, CASES[task_id][4]),
                          "wrong"))

    for name, ctx, truth in cases:
        sheet = build_sheet(ctx)
        records = [run_once(sheet, reviewer) for _ in range(max(1, args.repeat))]
        passes = [None if record.unavailable else all(v["ok"] for v in record.verdicts.values()) for record in records]
        regex = regex_view(ctx)
        rows.append({"case": name, "truth": truth, "review": passes, "regex": all(regex.values()) if regex else None,
                     "stable": len(set(passes)) == 1, "records": [asdict(record) for record in records],
                     "regexChildren": regex, "reply": sheet.reply})
        print(f"{name:40} truth={truth or '-':8} review={passes} regex={rows[-1]['regex']}")

    with (out / "details.jsonl").open("w", encoding="utf-8") as handle:
        for row in rows:
            handle.write(json.dumps(row, ensure_ascii=False) + "\n")
    (out / "report.md").write_text(report(rows, reviewer), encoding="utf-8")
    print(f"report -> {out / 'report.md'}")


def failing_items(record: dict) -> str:
    return "；".join(f"{key}={verdict['answer'] or '-'}（{verdict['reason']}）"
                     for key, verdict in record["verdicts"].items() if not verdict["ok"]) or record.get("error", "")


def report(rows: list[dict], reviewer) -> str:
    wrong = [row for row in rows if row["truth"] == "wrong"]
    correct = [row for row in rows if row["truth"] == "correct"]
    leaked = [row for row in wrong if row["review"][0] is True]
    rejected = [row for row in correct if row["review"][0] is not True]
    unstable = [row for row in rows if not row["stable"]]
    unavailable = [row for row in rows if None in row["review"]]
    differ = [row for row in rows if row["regex"] is not None and row["review"][0] is not None
              and row["regex"] != row["review"][0]]
    usage = getattr(reviewer, "usage", {})
    lines = ["# 审查模型离线验证报告", "",
             f"- 模型：{reviewer.model}；提示词版本：{RV.PROMPT_VERSION}",
             f"- 调用：{usage.get('calls', 0)} 次；输入 {usage.get('prompt_tokens', 0)} token，输出 {usage.get('completion_tokens', 0)} token",
             "", "| 指标 | 结果 | 要求 |", "|---|---|---|",
             f"| 错的被放过 | {len(leaked)} / {len(wrong)} | 反例最多 1 条 |",
             f"| 对的被冤枉 | {len(rejected)} / {len(correct)} | 不超过 10% |",
             f"| 多次审查结论不一致 | {len(unstable)} / {len(rows)} | 不超过 2% |",
             f"| 无法审查 | {len(unavailable)} / {len(rows)} | 接近 0 |",
             f"| 和正则旁证结论不同 | {len(differ)} / {len(rows)} | 逐条人工看 |", ""]
    for title, group in (("错的被放过", leaked), ("对的被冤枉", rejected), ("结论不稳定", unstable),
                         ("无法审查", unavailable), ("和正则旁证不同", differ)):
        lines += [f"## {title}", ""]
        if not group:
            lines += ["（无）", ""]
            continue
        for row in group:
            lines += [f"### {row['case']}（标注：{row['truth'] or '无'}，审查：{row['review']}，正则：{row['regex']}）", "",
                      "```", row["reply"] or "（空）", "```", "",
                      f"- 审查不通过的题：{failing_items(row['records'][0])}",
                      f"- 正则不通过的项：{[key for key, value in row['regexChildren'].items() if not value]}", ""]
    return "\n".join(lines)


if __name__ == "__main__":
    main()
