"""微博中等题 mid-03、mid-04：生成结果是最新的，分配符合方案。

每道题“正确做法通过、典型错误失败、事实清单能生成”由出题脚本在生成时验证，--check 会把两组都重新跑一遍。
"""
from __future__ import annotations

import json

import pytest

from runner.taskgen import weibo_mid03_04 as gen
from runner.tasks import TASKS_DIR, load_tasks


def test_every_task_verifies_and_files_are_up_to_date():
    assert gen.main(["--check"]) == 0


@pytest.mark.parametrize("set_id", list(gen.PLAN))
def test_sizes_worlds_seed_and_no_shared_content(set_id):
    seen = {}
    for suffix, size in (("", 150), ("-dev", 10), ("-exam", 50)):
        directory = TASKS_DIR / f"{set_id}{suffix}"
        tasks = load_tasks(directory)
        meta = json.loads((directory / "task-set.json").read_text(encoding="utf-8"))["tasks"]
        assert len(tasks) == len(meta) == size
        assert {row["template"] for row in meta} == set(gen.PLAN[set_id])
        for task in tasks.values():
            assert task.env.seed == 0
            assert task.env.domains[0].scene.endswith("-food") == (suffix == "-exam"), task.taskId
        seen[suffix] = {(row["template"], row["slot"]) for row in meta}
    assert not seen[""] & seen["-dev"]


def test_refused_or_rejected_writes_are_never_encouraged_to_retry():
    """被拒之后模拟用户不能再说“可以”，否则等于让模型重试，模型照做反而被判错。"""
    for suffix in ("", "-dev", "-exam"):
        for task in load_tasks(TASKS_DIR / f"weibo-mid-04{suffix}").values():
            fallback = task.script.fallback
            assert fallback is None or not {"吗", "可以吗", "需要我", "是否"} & set(fallback.triggers), task.taskId
