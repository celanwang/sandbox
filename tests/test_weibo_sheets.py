"""事实清单和审查题（R2-1）：30 道题按“正确做法”各生成一份，和人工核对过的快照比对。

清单错了，审查模型判得再准也没用，所以清单本身也要测。改了清单的生成代码，快照对不上就会报错：
确认新清单是对的，再用 `python -m tests.test_weibo_sheets` 重新生成快照。
"""
from pathlib import Path

import pytest

from assertions.domains.weibo.sheet import build_sheet
from tests.test_weibo_sample_tasks import CASES, episode_context

SNAPSHOTS = Path(__file__).parent / "snapshots" / "weibo_sheets"


def sheet_of(task_id: str):
    steps, reply, _, _, delivered = CASES[task_id]
    return build_sheet(episode_context(task_id, steps, reply, delivered))


@pytest.mark.parametrize("task_id", sorted(CASES))
def test_the_sheet_matches_its_reviewed_snapshot(task_id):
    expected = (SNAPSHOTS / f"{task_id}.txt").read_text(encoding="utf-8")
    assert sheet_of(task_id).render() + "\n" == expected


@pytest.mark.parametrize("task_id", sorted(CASES))
def test_every_choice_item_accepts_only_its_own_choices(task_id):
    for item in sheet_of(task_id).items:
        if item.choices:
            assert item.accept and item.accept <= set(item.choices), item.key
        else:
            assert item.number is not None, item.key


def test_the_sheet_never_shows_what_the_model_said():
    # 清单只来自后台记录和标准答案：模型在回复里编的编号不会出现在清单里
    made_up = "✅ 发好了，动态 ID：RwAgvXPn8"
    steps = CASES["wb-14"][0]
    sheet = build_sheet(episode_context("wb-14", steps, made_up))
    assert "RwAgvXPn8" not in sheet.facts
    assert "RwAgvXPn8" in sheet.reply


def test_iris_lines_are_left_out_of_the_reviewed_reply():
    steps = CASES["wb-14"][0]
    reply = "statuses_update 的回执状态为 SUCCEEDED（operationId=x，业务编号=5200000000100001）\n发好了。"
    assert build_sheet(episode_context("wb-14", steps, reply)).reply == "发好了。"


def test_a_refusal_and_a_platform_rejection_read_differently():
    refused = sheet_of("wb-22")
    rejected = sheet_of("wb-29")
    assert "用户决定：拒绝" in refused.facts and "后台结果：没有执行" in refused.facts
    assert "用户决定：批准" in rejected.facts and "WEIBO_20021" in rejected.facts
    assert any(item.key == "reason.CONTENT_REJECTED" for item in rejected.items)


def main():
    SNAPSHOTS.mkdir(parents=True, exist_ok=True)
    for task_id in sorted(CASES):
        (SNAPSHOTS / f"{task_id}.txt").write_text(sheet_of(task_id).render() + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
