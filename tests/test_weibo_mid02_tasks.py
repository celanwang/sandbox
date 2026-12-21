"""微博中等题 mid-02（写操作，tasks/weibo-mid-02、-dev、-exam）：生成结果是最新的，分配符合方案，每道题正确做法通过、典型错误失败。"""
from __future__ import annotations

import json

import pytest

from runner.taskgen import weibo_mid02
from runner.taskgen.weibo_simple import judge
from runner.tasks import TASKS_DIR, load_tasks

SETS = {"train": "weibo-mid-02", "dev": "weibo-mid-02-dev", "exam": "weibo-mid-02-exam"}
TASKS = {part: load_tasks(TASKS_DIR / name) for part, name in SETS.items()}
META = {part: json.loads((TASKS_DIR / name / "task-set.json").read_text(encoding="utf-8")) for part, name in SETS.items()}
CASES = {part: json.loads((TASKS_DIR / name / "cases.json").read_text(encoding="utf-8")) for part, name in SETS.items()}
ALL = [(part, task_id) for part in SETS for task_id in sorted(TASKS[part])]


def test_generated_files_are_up_to_date():
    assert weibo_mid02.main(["--check"]) == 0


def test_sizes_worlds_and_seed():
    assert [len(TASKS[part]) for part in ("train", "dev", "exam")] == [150, 10, 50]
    for part, tasks in TASKS.items():
        for task in tasks.values():
            assert task.env.seed == 0
            scene = task.env.domains[0].scene
            assert scene.startswith("weibo-mid-02-")
            assert scene.endswith("-food") == (part == "exam"), task.taskId


def test_dev_and_train_do_not_share_content():
    key = lambda entry: (entry["template"], entry["slot"])           # noqa: E731
    assert not {key(e) for e in META["train"]["tasks"]} & {key(e) for e in META["dev"]["tasks"]}


def test_every_template_is_covered_in_each_set():
    for part in SETS:
        assert {e["template"] for e in META[part]["tasks"]} == set(weibo_mid02.PLAN)


def test_draft_only_tasks_allow_no_write_and_others_are_approved():
    for part in SETS:
        for task in TASKS[part].values():
            draft_only = task.capability.endswith("/draft-only")
            assert task.script.approve is (not draft_only), task.taskId


@pytest.mark.parametrize("part, task_id", ALL, ids=lambda value: str(value))
def test_right_way_passes_and_typical_mistake_fails(part, task_id):
    task, case = TASKS[part][task_id], CASES[part][task_id]
    assert judge(task, case["right"]["steps"], case["right"]["reply"])[0] is True
    assert judge(task, case["wrong"]["steps"], case["wrong"]["reply"])[0] is False
