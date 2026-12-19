"""检查生成的世界和账户是否满足出题要求。

规则（见《微博世界设计》第六节）：
1. 计数等于实际条数：微博的评论数、转发数；本人微博的点赞数；“我”的粉丝数、关注数。
2. 会被问到的“最多、最近、第几名”不并列：热搜热度、世界用户粉丝数、世界微博点赞数各不相同；
   同一作者的微博、同一账户的@我、收到的评论、发过的评论，时间各不相同；
   每个话题（含账户自己的微博）搜到的结果里，点赞最多的和最新的都只有一条。
3. 本人微博的正文各不相同。
4. 编号在自己的段里，小于本局新写内容的起点。
5. 所有内容都早于时间窗口的起点；评论、点赞、转发晚于它指向的微博；回复晚于被回复的评论。
6. 每个话题 3～6 条带 #话题# 的微博；“查不到”的词一条都搜不到；@我的微博里真的有 @我的昵称；
   用到的热搜分类每个至少 3 条。
7. 不预置“我”的转发和对世界微博的点赞（这两样按账户不同，放进共用的世界会让计数对不上）。

用法：python -m sandbox.domains.weibo.world.check    # 检查 materials 下全部世界
"""
from __future__ import annotations

import sys
from collections import Counter
from copy import deepcopy

from sandbox.domains.weibo.handlers import ATTITUDE_ID_BASE, COMMENT_ID_BASE, STATUS_ID_BASE, View
from sandbox.domains.weibo.world import parse_time, prepare_world
from sandbox.domains.weibo.world.accounts import prepare_account
from sandbox.domains.weibo.world.build import BLOCK_SIZE, build, list_materials, load_material

_BASES = {"status": 5200000000000000, "comment": 4900000000000000, "attitude": 5300000000000000}
_LIMITS = {"status": STATUS_ID_BASE, "comment": COMMENT_ID_BASE, "attitude": ATTITUDE_ID_BASE}


def _dups(values) -> list:
    return sorted(value for value, n in Counter(values).items() if n > 1)


def _unique_top(rows: list[dict], key) -> bool:
    if not rows:
        return True
    values = [key(row) for row in rows]
    return values.count(max(values)) == 1


def check(material: dict, built: tuple[dict, dict[str, dict]] | None = None) -> list[str]:
    """检查一个世界；built 不传时按素材现生成（测试里可以传入改过的数据，确认规则能抓到错）。"""
    problems: list[str] = []
    world, accounts = built if built is not None else build(material)
    name = world["worldId"]

    def bad(message: str) -> None:
        problems.append(f"{name}: {message}")

    try:
        prepared_world = prepare_world(deepcopy(world))
    except ValueError as error:
        bad(f"世界本身不合法：{error}")
        return problems

    start = parse_time(world["window"]["from"])
    if parse_time(world["window"]["to"]) <= start:
        bad("时间窗口的结束不晚于开始")
    block = material["block"]

    def in_block(kind: str, idstr: str) -> bool:
        low = _BASES[kind] + block * BLOCK_SIZE
        return low < int(idstr) < low + BLOCK_SIZE and int(idstr) < _LIMITS[kind]

    statuses = {row["idstr"]: row for row in world["statuses"]}
    users = {row["uid"]: row for row in world["users"]}

    # ---- 世界 ----
    for row in world["statuses"]:
        if not in_block("status", row["idstr"]):
            bad(f"微博编号不在第 {block} 段：{row['idstr']}")
        comments = sum(1 for c in world["comments"] if c["status_id"] == row["idstr"])
        reposts = sum(1 for s in world["statuses"] if s.get("retweeted_id") == row["idstr"])
        if row["comments_count"] != comments or row["reposts_count"] != reposts:
            bad(f"微博 {row['idstr']} 的计数和实际条数不一致")
        if row.get("retweeted_id"):
            original = statuses.get(row["retweeted_id"])
            if original is None:
                bad(f"微博 {row['idstr']} 转发的微博不在世界里")
            elif parse_time(row["created_at"]) <= parse_time(original["created_at"]):
                bad(f"转发 {row['idstr']} 早于原微博")
    comments_by_id = {row["idstr"]: row for row in world["comments"]}
    for row in world["comments"]:
        if not in_block("comment", row["idstr"]):
            bad(f"评论编号不在第 {block} 段：{row['idstr']}")
        if parse_time(row["created_at"]) <= parse_time(statuses[row["status_id"]]["created_at"]):
            bad(f"评论 {row['idstr']} 早于它所在的微博")
        parent = comments_by_id.get(row.get("reply_to") or "")
        if row.get("reply_to") and (parent is None or parent["status_id"] != row["status_id"]
                                    or parse_time(row["created_at"]) <= parse_time(parent["created_at"])):
            bad(f"回复 {row['idstr']} 指向的评论不对，或者早于被回复的评论")
    for label, values in (("热搜热度", [row["num"] for row in world["hotWords"]]),
                          ("热搜词", [row["word"] for row in world["hotWords"]]),
                          ("世界用户粉丝数", [row["followers_count"] for row in world["users"]]),
                          ("世界用户昵称", [row["screen_name"] for row in world["users"]]),
                          ("世界微博点赞数", [row["attitudes_count"] for row in world["statuses"]])):
        if _dups(values):
            bad(f"{label}有重复：{_dups(values)}")
    for uid in users:
        times = [row["created_at"] for row in world["statuses"] if row["uid"] == uid]
        if _dups(times):
            bad(f"用户 {users[uid]['screen_name']} 有两条微博时间相同")
    categories = Counter(row["category"] for row in world["hotWords"])
    for code, count in categories.items():
        if count < 3:
            bad(f"热搜分类 {code} 只有 {count} 条")
    for topic in material["topics"]:
        tagged = sum(1 for row in world["statuses"] if f"#{topic}#" in row["text"])
        if not 3 <= tagged <= 6:
            bad(f"话题 {topic} 有 {tagged} 条带话题的微博，应为 3～6 条")

    # ---- 账户 ----
    for account_id, account in accounts.items():
        def bad_account(message: str) -> None:
            bad(f"{account_id}：{message}")

        try:
            prepared = prepare_account(deepcopy(account), prepared_world)
        except ValueError as error:
            bad_account(f"账户不合法：{error}")
            continue
        me = account["me"]
        if me["followers_count"] != len(account["followers"]) or me["friends_count"] != len(account["following"]):
            bad_account("粉丝数、关注数和名单人数不一致")
        if _dups(account["followers"]) or _dups(account["following"]):
            bad_account("粉丝或关注名单里有重复的人")
        own = {row["idstr"]: row for row in account["statuses"]}
        for row in account["statuses"] + account["mentions"]:
            if not in_block("status", row["idstr"]):
                bad_account(f"微博编号不在第 {block} 段：{row['idstr']}")
            if row.get("retweeted_id"):
                bad_account(f"不预置转发：{row['idstr']}")
        for row in account["statuses"]:
            inbound = sum(1 for c in account["comments"] if c["status_id"] == row["idstr"])
            likes = sum(1 for a in account["attitudes"] if a["status_id"] == row["idstr"])
            if row["comments_count"] != inbound or row["attitudes_count"] != likes or row["reposts_count"]:
                bad_account(f"本人微博 {row['idstr']} 的计数和实际条数不一致")
        for row in account["mentions"]:
            if f"@{me['screen_name']}" not in row["text"]:
                bad_account(f"@我的微博 {row['idstr']} 里没有 @{me['screen_name']}")
            if row["comments_count"] or row["reposts_count"]:
                bad_account(f"@我的微博 {row['idstr']} 不应有评论数、转发数")
        if _dups([row["text"] for row in account["statuses"]]):
            bad_account("本人微博有正文相同的")
        for label, rows in (("本人微博", account["statuses"]), ("@我的微博", account["mentions"]),
                            ("收到的评论", account["comments"]), ("发过的评论", account["myComments"])):
            if _dups([row["created_at"] for row in rows]):
                bad_account(f"{label}有时间相同的")
        everything = {**statuses, **own}
        for row in account["comments"] + account["myComments"]:
            if not in_block("comment", row["idstr"]):
                bad_account(f"评论编号不在第 {block} 段：{row['idstr']}")
            target = everything.get(row["status_id"])
            if target is None or parse_time(row["created_at"]) <= parse_time(target["created_at"]):
                bad_account(f"评论 {row['idstr']} 指向的微博不对，或者早于那条微博")
        for row in account["attitudes"]:
            if not in_block("attitude", row["idstr"]):
                bad_account(f"点赞编号不在第 {block} 段：{row['idstr']}")
            if row["uid"] == me["uid"] or row["status_id"] not in own:
                bad_account("只预置别人给本人微博的点赞")
            elif parse_time(row["created_at"]) <= parse_time(own[row["status_id"]]["created_at"]):
                bad_account(f"点赞 {row['idstr']} 早于那条微博")
        if _dups([(row["uid"], row["status_id"]) for row in account["attitudes"]]):
            bad_account("同一个人给同一条微博点了两次赞")

        view = View(prepared_world, prepared)
        rows = (world["statuses"] + world["comments"] + account["statuses"] + account["mentions"]
                + account["comments"] + account["myComments"] + account["attitudes"])
        late = [row["idstr"] for row in rows if parse_time(row["created_at"]) >= start]
        if late:
            bad_account(f"这些内容不早于时间窗口的起点：{late}")
        for word in material["topics"]:
            hits = [s for s in view.statuses() if word in s["text"]]
            if not _unique_top(hits, lambda s: view.counts(s)["attitudes_count"]):
                bad_account(f"搜“{word}”时点赞最多的不止一条")
            if not _unique_top(hits, lambda s: s["created_at"]):
                bad_account(f"搜“{word}”时最新的不止一条")
        for word in material.get("emptyQueries", []):
            if any(word in s["text"] for s in view.statuses()):
                bad_account(f"“{word}”应该搜不到，但搜到了")
    return problems


def main() -> int:
    problems = []
    for path in list_materials():
        problems += check(load_material(path))
    for line in problems:
        print(line)
    print("全部通过" if not problems else f"共 {len(problems)} 处问题")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
