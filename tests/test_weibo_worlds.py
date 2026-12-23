"""简单题的微博世界：素材生成的文件是最新的、满足出题规则、15 个工具都有返回。"""
from __future__ import annotations

from copy import deepcopy

import pytest

from sandbox.domains.weibo.world import build as builder
from sandbox.domains.weibo.world.build import build, list_materials, load_material
from sandbox.domains.weibo.world.check import check
from sandbox.domains.weibo.world.probe import run

MATERIALS = list_materials()
LIFE = next(path for path in MATERIALS if path.stem == "weibo-simple-01-life")


def test_four_worlds_per_task_set_with_three_accounts_each():
    for prefix in ("weibo-simple-01", "weibo-mid-01", "weibo-mid-02"):
        assert [path.stem for path in MATERIALS if path.stem.startswith(prefix + "-")] == [
            f"{prefix}-food", f"{prefix}-life", f"{prefix}-sport", f"{prefix}-tech"]
    blocks = [load_material(path)["block"] for path in MATERIALS]
    assert len(set(blocks)) == len(blocks)
    for path in MATERIALS:
        assert len(build(load_material(path))[1]) == 3


def test_generated_files_match_the_materials():
    assert builder.main(["--check"]) == 0


@pytest.mark.parametrize("path", MATERIALS, ids=lambda path: path.stem)
def test_world_follows_the_rules(path):
    assert check(load_material(path)) == []


def test_every_tool_returns_what_the_tasks_need():
    _, problems = run()
    assert problems == []


def test_counts_come_from_real_rows():
    world, accounts = build(load_material(LIFE))
    reposted = next(s for s in world["statuses"] if s["reposts_count"])
    assert reposted["reposts_count"] == sum(1 for s in world["statuses"] if s.get("retweeted_id") == reposted["idstr"])
    account = accounts["weibo-simple-01-life-account-1"]
    assert account["me"]["followers_count"] == len(account["followers"])
    for status in account["statuses"]:
        assert status["attitudes_count"] == sum(1 for a in account["attitudes"] if a["status_id"] == status["idstr"])


# ---- 规则确实能抓到错：每次改坏一处 ----

def broken(change):
    material = load_material(LIFE)
    world, accounts = build(material)
    change(world, accounts["weibo-simple-01-life-account-1"])
    return check(material, (world, accounts))


def test_rule_count_mismatch():
    def change(world, account):
        world["statuses"][0]["comments_count"] += 1
    assert any("计数" in p for p in broken(change))


def test_rule_duplicate_hot_number():
    def change(world, account):
        world["hotWords"][1]["num"] = world["hotWords"][0]["num"]
    assert any("热搜热度有重复" in p for p in broken(change))


def test_rule_tie_for_most_liked():
    def change(world, account):
        tagged = [s for s in world["statuses"] if "#梧桐山#" in s["text"]]
        tagged[1]["attitudes_count"] = tagged[0]["attitudes_count"]
    problems = broken(change)
    assert any("点赞最多的不止一条" in p for p in problems)


def test_rule_empty_query_must_find_nothing():
    def change(world, account):
        world["statuses"][3]["text"] += "冰雪大世界"
    assert any("应该搜不到" in p for p in broken(change))


def test_rule_content_before_the_window():
    def change(world, account):
        world["statuses"][0]["created_at"] = "2026-12-05T11:00:00+08:00"
    assert any("不早于时间窗口的起点" in p for p in broken(change))


def test_rule_no_preset_likes_by_me():
    def change(world, account):
        row = deepcopy(account["attitudes"][0])
        row["uid"] = account["me"]["uid"]
        row["idstr"] = str(int(row["idstr"]) + 100)
        account["attitudes"].append(row)
    assert any("只预置别人给本人微博的点赞" in p for p in broken(change))


def test_probe_follows_each_accounts_declared_empties():
    from sandbox.domains.weibo.world.probe import problems_of
    food = load_material(next(path for path in MATERIALS if path.stem == "weibo-simple-01-food"))
    rows = {"statuses_mentions_biz": 1, "comments_by_me_biz": 0, "comments_to_me_biz": 0}
    problems = problems_of(food, {"weibo-simple-01-food-account-3": rows})
    assert any("statuses_mentions_biz：应该为空" in p for p in problems)
    assert any("comments_to_me_biz：没有返回" in p for p in problems)
    assert not any("comments_by_me_biz" in p for p in problems)


def test_exam_world_accounts_differ_from_the_practice_pattern():
    """考试世界的账户数量故意和练习世界不同：活跃号没发过评论、普通号没人@、新号有粉丝和评论。"""
    _, accounts = build(load_material(next(path for path in MATERIALS if path.stem == "weibo-simple-01-food")))
    active, ordinary, new = (accounts[f"weibo-simple-01-food-account-{n}"] for n in (1, 2, 3))
    assert active["myComments"] == [] and ordinary["mentions"] == []
    assert new["followers"] and new["comments"]
