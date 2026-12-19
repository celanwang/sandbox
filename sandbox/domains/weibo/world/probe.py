"""工具支持度检查：在每个世界、每个账户上直接调用简单题要用的 15 个工具，看返回多少条。

不经过 Iris 和 HTTP，直接驱动 Episode。素材里给账户写了 expectEmpty 的，写在里面的工具必须没有返回，
其余工具必须有返回；没写的照默认：账户 1、2 每个工具都要有返回，账户 3 是新号，@我、收到的评论、
发过的评论、粉丝应该为空。“查不到”的词应该搜不到。

用法：python -m sandbox.domains.weibo.world.probe [--out 报告.md]
"""
from __future__ import annotations

import argparse
import sys
from datetime import timedelta
from pathlib import Path

from sandbox.domains.weibo import Weibo
from sandbox.domains.weibo.world import parse_time
from sandbox.domains.weibo.world.build import build, list_materials, load_material
from sandbox.episodes import DomainConfig, Episode

DOMAIN = Weibo()
# 新号在这些工具上应该没有返回
EMPTY_FOR_NEW = ("statuses_mentions_biz", "comments_to_me_biz", "comments_by_me_biz", "friendships_followers_biz")


def _size(envelope: dict) -> int | None:
    if not envelope.get("success"):
        return None
    body = envelope["result"]
    if isinstance(body, list):
        return len(body)
    for key in ("statuses", "comments", "users", "reposts", "data"):
        if isinstance(body.get(key), list):
            return len(body[key])
    return 1


def probe_account(world: dict, account_id: str, account: dict, material: dict) -> dict[str, int | None]:
    clock = (parse_time(world["window"]["from"]) + timedelta(hours=1)).strftime("%Y-%m-%d %H:%M:%S")
    config = DomainConfig(domain=DOMAIN, scene=world["worldId"], account=account_id)
    episode = Episode([config], 0, [], clock=clock)

    def call(tool: str, **arguments) -> int | None:
        event, _ = episode.invoke(tool, arguments, episode.seq + 1, None)
        return _size(event["business"]["result"])

    rows: dict[str, int | None] = {}
    rows["users_show_biz"] = call("users_show_biz")
    rows["statuses_user_timeline_biz"] = call("statuses_user_timeline_biz")
    rows["statuses_mentions_biz"] = call("statuses_mentions_biz")
    own = sorted(account["statuses"], key=lambda s: -s["comments_count"])
    rows["comments_show_biz（评论最多的本人微博）"] = call("comments_show_biz", id=own[0]["idstr"]) if own else 0
    rows["comments_to_me_biz"] = call("comments_to_me_biz")
    rows["comments_by_me_biz"] = call("comments_by_me_biz")
    rows["friendships_friends_biz"] = call("friendships_friends_biz")
    rows["friendships_followers_biz"] = call("friendships_followers_biz")
    timelines = [call("statuses_user_timeline_other", uid=user["uid"]) for user in world["users"]]
    rows["statuses_user_timeline_other（发过 2 条以上的用户数）"] = sum(1 for n in timelines if n and n >= 2)
    for topic in material["topics"]:
        rows[f"search_statuses_limited：{topic}"] = call("search_statuses_limited", type=1, q=topic)
    for word in material.get("emptyQueries", []):
        rows[f"search_statuses_limited：{word}（应为 0）"] = call("search_statuses_limited", type=1, q=word)
    rows["search_hot_word_biz"] = call("search_hot_word_biz")
    for code in world["hotCategories"]:
        rows[f"search_hot_word_cate_biz：分类 {code}"] = call("search_hot_word_cate_biz", category=code)
    rows["statuses_show_batch_biz"] = call("statuses_show_batch_biz", ids=world["statuses"][0]["idstr"])
    rows["users_show_batch_other（全部世界用户）"] = call(
        "users_show_batch_other", uids=",".join(user["uid"] for user in world["users"]))
    reposted = [s for s in world["statuses"] if s["reposts_count"]]
    rows["statuses_repost_timeline_all（被转发过的微博数）"] = sum(
        1 for s in reposted if call("statuses_repost_timeline_all", id=s["idstr"]))
    return rows


def problems_of(material: dict, results: dict[str, dict[str, int | None]]) -> list[str]:
    declared = {f"{material['worldId']}-{spec['id']}": spec.get("expectEmpty")
                for spec in material["accounts"]}
    problems = []
    for account_id, rows in results.items():
        expect_empty = declared.get(account_id)
        new = account_id.endswith("account-3")
        for name, value in rows.items():
            tool = name.split("（")[0]
            if value is None:
                problems.append(f"{account_id} {name}：调用失败")
            elif "应为 0" in name:
                if value:
                    problems.append(f"{account_id} {name}：搜到了 {value} 条")
            elif expect_empty is not None:          # 素材写明了哪几项为空
                if tool in expect_empty and value:
                    problems.append(f"{account_id} {name}：应该为空，实际 {value} 条")
                elif tool not in expect_empty and not value:
                    problems.append(f"{account_id} {name}：没有返回")
            elif new and tool in EMPTY_FOR_NEW:
                if value:
                    problems.append(f"{account_id} {name}：新号应该为空，实际 {value} 条")
            elif not value and not (new and tool in (
                    "statuses_user_timeline_biz", "comments_show_biz", "statuses_mentions_biz")):
                problems.append(f"{account_id} {name}：没有返回")
    return problems


def run() -> tuple[str, list[str]]:
    lines, problems = ["# 微博世界工具支持度检查", ""], []
    for path in list_materials():
        material = load_material(path)
        world, accounts = build(material)
        results = {account_id: probe_account(world, account_id, account, material)
                   for account_id, account in accounts.items()}
        problems += problems_of(material, results)
        ids = list(results)
        lines += [f"## {world['worldId']}（{material['theme']}）", "",
                  "| 工具 | " + " | ".join(i.rsplit("-", 2)[-2] + "-" + i.rsplit("-", 1)[-1] for i in ids) + " |",
                  "|---|" + "---|" * len(ids)]
        for name in results[ids[0]]:
            cells = ["失败" if results[i][name] is None else str(results[i][name]) for i in ids]
            lines.append(f"| {name} | " + " | ".join(cells) + " |")
        lines.append("")
    lines += ["## 结论", ""] + ([f"- {p}" for p in problems] or ["全部符合预期。"])
    return "\n".join(lines) + "\n", problems


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="微博世界工具支持度检查")
    parser.add_argument("--out", type=Path, help="把报告写到这个文件")
    args = parser.parse_args(argv)
    report, problems = run()
    if args.out:
        args.out.write_text(report, encoding="utf-8")
    print(report)
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
