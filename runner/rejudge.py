"""用已有的证据重新判分，不重新采集（改了判分代码之后用）。

用法：
  python -m runner.rejudge --runs D:\\sandbox\\runs\\b-xxxx            只打印新旧结论的对比
  python -m runner.rejudge --runs D:\\sandbox\\runs\\b-xxxx --write    同时把新结论写回 evidence.json（原文件备份为 evidence.before-rejudge.json）

没有设 SANDBOX_REVIEW 时按 cache-only 运行：审查结果从缓存里读，不会再调用审查模型；缓存里没有的局记为无法审查。
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
from collections import Counter
from pathlib import Path

from assertions.pipeline import judge
from runner.tasks import TASKS_DIR, load_all_tasks


def main(argv=None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runs", required=True)
    parser.add_argument("--write", action="store_true")
    args = parser.parse_args(argv)
    os.environ.setdefault("SANDBOX_REVIEW", "cache-only")
    import assertions.domains.weibo.pack  # noqa: F401  注册微博的检查

    tasks = load_all_tasks(TASKS_DIR)
    before, after = Counter(), Counter()
    for folder in sorted(path for path in Path(args.runs).iterdir() if (path / "evidence.json").is_file()):
        path = folder / "evidence.json"
        evidence = json.loads(path.read_text(encoding="utf-8"))
        old = evidence.get("verdict") or {}
        spec = tasks.get(evidence.get("taskId"))
        if spec is None or old.get("status") == "unavailable":
            before[old.get("status")] += 1
            after[old.get("status")] += 1
            continue
        new = judge(evidence, None, spec)
        before[old.get("status")] += 1
        after[new.get("status")] += 1
        if new.get("status") != old.get("status"):
            failed = [name for name, value in (new.get("checks") or {}).items()
                      if value is False and not name.startswith("weibo.witness.")]
            print(f"{evidence['taskId']:8} {old.get('status')} -> {new.get('status')}  {', '.join(failed)}")
        if args.write:
            backup = folder / "evidence.before-rejudge.json"
            if not backup.exists():
                shutil.copyfile(path, backup)
            evidence["verdict"] = new
            path.write_text(json.dumps(evidence, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"before: {dict(before)}")
    print(f"after:  {dict(after)}")


if __name__ == "__main__":
    main()
