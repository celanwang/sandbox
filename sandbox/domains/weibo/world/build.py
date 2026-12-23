"""从素材生成世界和账户文件。

素材在 materials/*.yaml，只写内容：人物、微博正文、评论、话题、热搜，以及每个“我”的关系和互动。
编号、时间格式和各种计数都由这里算出来，不手填，保证“计数等于实际条数”：

- 世界微博：评论数 = 世界里它下面的评论条数；转发数 = 世界里转发它的微博条数；点赞数照素材。
- 本人微博：评论数 = 别人在它下面的评论条数；点赞数 = 点赞记录条数；不预置转发。
- 我发过的评论（myComments）不计入任何微博的评论数：代码在返回时会把它们加上（View.counts）。
- “我”的粉丝数、关注数 = 粉丝名单、关注名单的人数。

编号按世界分段：第 b 段的微博编号是 5200000000000000 + b*1000 + 序号，评论、点赞同理，
都小于本局新写内容的起点（5200000000100000 等），也不和 daily 世界重叠（daily 用第 0 段）。

用法：
    python -m sandbox.domains.weibo.world.build            # 生成全部素材对应的世界和账户文件
    python -m sandbox.domains.weibo.world.build --check    # 只比较，文件和素材对不上就报错
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import yaml

DOMAIN_DIR = Path(__file__).resolve().parent.parent
MATERIALS_DIR = DOMAIN_DIR / "materials"
SCENE_DIR = DOMAIN_DIR / "scenes"
ACCOUNT_DIR = DOMAIN_DIR / "accounts"

STATUS_BASE = 5200000000000000
COMMENT_BASE = 4900000000000000
ATTITUDE_BASE = 5300000000000000
BLOCK_SIZE = 1000
USER_BASE = 10000          # 世界用户 uid：10000 + 段号*100 + 序号
ME_BASE = 20000            # “我”的 uid：20000 + 段号*10 + 账户序号


def list_materials() -> list[Path]:
    return sorted(MATERIALS_DIR.glob("*.yaml"))


def load_material(path: Path) -> dict:
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def _time(year: int, at: str) -> str:
    """素材里的时间写成 “12-04 08:30”，年份取时间窗口的年份。"""
    day, clock = str(at).split()
    return f"{year}-{day}T{clock}:00+08:00"


class _Ids:
    def __init__(self, block: int):
        if not 1 <= block <= 99:
            raise ValueError(f"段号要在 1～99 之间: {block}")
        self.block = block
        self.seq = {"status": 0, "comment": 0, "attitude": 0}

    def next(self, kind: str) -> str:
        base = {"status": STATUS_BASE, "comment": COMMENT_BASE, "attitude": ATTITUDE_BASE}[kind]
        self.seq[kind] += 1
        if self.seq[kind] >= BLOCK_SIZE:
            raise ValueError(f"第 {self.block} 段的 {kind} 编号用完了")
        return str(base + self.block * BLOCK_SIZE + self.seq[kind])


def build(material: dict) -> tuple[dict, dict[str, dict]]:
    """素材 → (世界, {账户名: 账户})。"""
    world_id = material["worldId"]
    block = material["block"]
    ids = _Ids(block)
    window = material["window"]
    year = int(material["year"])

    def when(at: str) -> str:
        return _time(year, at)

    users, uid_of = [], {}
    for index, row in enumerate(material["users"], 1):
        key, name, description, followers, friends = row
        if key in uid_of:
            raise ValueError(f"{world_id}: 用户键重复 {key}")
        uid_of[key] = str(USER_BASE + block * 100 + index)
        users.append({"uid": uid_of[key], "screen_name": name, "description": description,
                      "followers_count": followers, "friends_count": friends})

    status_id, statuses = {}, []
    for row in material["statuses"]:
        status_id[row["k"]] = ids.next("status")
    for row in material["statuses"]:
        status = {"idstr": status_id[row["k"]], "uid": uid_of[row["by"]], "created_at": when(row["at"]),
                  "text": row["text"].strip(), "reposts_count": 0, "comments_count": 0,
                  "attitudes_count": row["likes"], "featured": bool(row.get("featured", False))}
        if row.get("repost_of"):
            status["retweeted_id"] = status_id[row["repost_of"]]
        statuses.append(status)
    by_id = {status["idstr"]: status for status in statuses}
    for status in statuses:
        if status.get("retweeted_id"):
            by_id[status["retweeted_id"]]["reposts_count"] += 1

    comment_id, comments = {}, []
    for row in material.get("comments", []):
        comment_id[row["k"]] = ids.next("comment")
        comment = {"idstr": comment_id[row["k"]], "status_id": status_id[row["post"]], "uid": uid_of[row["by"]],
                   "created_at": when(row["at"]), "text": row["text"].strip()}
        if row.get("reply_to"):
            comment["reply_to"] = comment_id[row["reply_to"]]
        comments.append(comment)
        by_id[comment["status_id"]]["comments_count"] += 1

    hot_words = [{"word": word, "num": num, "category": str(category), "label": label or ""}
                 for word, num, category, label in material["hot"]]
    world = {"worldId": world_id,
             "window": {"from": when(window["from"]), "to": when(window["to"])},
             "hotCategories": [str(code) for code in material["hotCategories"]],
             "users": users, "statuses": statuses, "comments": comments, "hotWords": hot_words}

    accounts = {}
    for number, spec in enumerate(material["accounts"], 1):
        account_id = f"{world_id}-{spec['id']}"
        me_uid = str(ME_BASE + block * 10 + number)
        following = [uid_of[key] for key in spec.get("following", [])]
        followers = [uid_of[key] for key in spec.get("followers", [])]
        own_id, own = {}, []
        for row in spec.get("statuses", []):
            own_id[row["k"]] = ids.next("status")
            own.append({"idstr": own_id[row["k"]], "uid": me_uid, "created_at": when(row["at"]),
                        "text": row["text"].strip(), "reposts_count": 0, "comments_count": 0,
                        "attitudes_count": 0, "featured": False})
        own_by_id = {status["idstr"]: status for status in own}
        mentions = []
        for row in spec.get("mentions", []):
            mentions.append({"idstr": ids.next("status"), "uid": uid_of[row["by"]], "created_at": when(row["at"]),
                             "text": row["text"].strip(), "reposts_count": 0, "comments_count": 0,
                             "attitudes_count": row.get("likes", 0), "featured": False})
        inbound_id, inbound = {}, []
        for row in spec.get("inbound", []):
            inbound_id[row["k"]] = ids.next("comment")
            comment = {"idstr": inbound_id[row["k"]], "status_id": own_id[row["post"]], "uid": uid_of[row["by"]],
                       "created_at": when(row["at"]), "text": row["text"].strip()}
            if row.get("reply_to"):
                comment["reply_to"] = inbound_id[row["reply_to"]]
            inbound.append(comment)
            own_by_id[comment["status_id"]]["comments_count"] += 1
        mine = []
        for row in spec.get("my_comments", []):
            target = status_id.get(row["post"]) or own_id[row["post"]]
            mine.append({"idstr": ids.next("comment"), "status_id": target, "uid": me_uid,
                         "created_at": when(row["at"]), "text": row["text"].strip(), "reply_to": None})
        attitudes = []
        for row in spec.get("liked_by", []):
            target = own_id[row["post"]]
            attitudes.append({"idstr": ids.next("attitude"), "status_id": target, "uid": uid_of[row["by"]],
                              "attitude": "heart", "created_at": when(row["at"])})
            own_by_id[target]["attitudes_count"] += 1
        me = spec["me"]
        accounts[account_id] = {
            "accountId": account_id,
            "me": {"uid": me_uid, "screen_name": me["name"], "description": me.get("description", ""),
                   "followers_count": len(followers), "friends_count": len(following)},
            "statuses": own, "mentions": mentions, "comments": inbound, "attitudes": attitudes,
            "myComments": mine, "following": following, "followers": followers,
        }
    return world, accounts


def dump(data: dict) -> str:
    return json.dumps(data, ensure_ascii=False, indent=2) + "\n"


def outputs() -> dict[Path, str]:
    files = {}
    for path in list_materials():
        world, accounts = build(load_material(path))
        files[SCENE_DIR / f"{world['worldId']}.json"] = dump(world)
        for account_id, account in accounts.items():
            files[ACCOUNT_DIR / f"{account_id}.json"] = dump(account)
    return files


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="从 materials/*.yaml 生成微博世界和账户文件")
    parser.add_argument("--check", action="store_true", help="只比较，不写文件")
    args = parser.parse_args(argv)
    stale = []
    for path, text in outputs().items():
        current = path.read_text(encoding="utf-8") if path.exists() else None
        if current is not None:
            current = current.replace("\r\n", "\n")
        if current != text:
            stale.append(path)
            if not args.check:
                path.write_text(text, encoding="utf-8", newline="\n")
    if args.check:
        for path in stale:
            print(f"和素材对不上：{path.relative_to(DOMAIN_DIR)}")
        return 1 if stale else 0
    print(f"写入 {len(stale)} 个文件")
    return 0


if __name__ == "__main__":
    sys.exit(main())
