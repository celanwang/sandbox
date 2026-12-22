"""微博简单题出题脚本：12 个题型，练习 150 道、开发 12 道、考试 30 道。

练习和开发用 life、tech、sport 三个世界，考试只用 food 世界。规则：

1. 标准答案按题目的世界、账户、种子 0 开一局，用真实工具的返回算出来，不读世界 JSON
   （同一条微博，不同账户看到的评论数可能不同）。
2. 一道题只需要一次业务工具调用；题目只给模型拿得到的信息（名字、话题、名次），不给编号。
3. 搜索题：按关键词、#话题#、热门排序三种查法各算一遍，点赞最多的是同一个人才出
   （热门排序只返回精选微博，搜不到时不算不一致：模型会换一种查法）。
4. 答案必须唯一。指代本人微博、@我的微博用关键词表里的词，每个词只能对上一条。
5. 种子 0。每个题型 3 种说法，前两种练习用，第 3 种只在考试里用。
6. 每道题都用一个正确做法和一个典型错误各跑一遍 weibo.standard：正确的必须通过，错误的必须不通过，
   事实清单必须能生成。过不了就报错，不出这道题。

输出：tasks/weibo-simple-01（练习）、tasks/weibo-simple-01-dev（开发）、tasks/weibo-simple-01-exam（考试），
每个目录有题目 yaml、task-set.json（每道题的来源）和 cases.json（验证用的正确做法和典型错误）。

用法：
    python -m runner.taskgen.weibo_simple            # 生成
    python -m runner.taskgen.weibo_simple --check    # 只检查现有文件是否和重新生成的一致
"""
from __future__ import annotations

import argparse
import copy
import json
import os
import random
import sys
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path

import yaml

import assertions.domains.weibo.pack  # noqa: F401  注册 weibo.standard
from assertions import registry
from assertions.context import CheckContext
from assertions.domains.weibo.sheet import build_sheet
from runner.domains import ApprovalContext, get_domain
from runner.tasks import TASKS_DIR, TaskSpec
from sandbox.domains.weibo import Weibo
from sandbox.domains.weibo.manifest import WRITE_TOOLS
from sandbox.domains.weibo.world import parse_time
from sandbox.domains.weibo.world.build import list_materials, load_material
from sandbox.episodes import DomainConfig, Episode, utc_now

SET_ID = "weibo-simple-01"
PRACTICE = ("life", "tech", "sport")
EXAM = "food"
KEYS = yaml.safe_load(Path(__file__).with_name("weibo_simple_keys.yaml").read_text(encoding="utf-8"))
CATEGORIES = {"1": "文娱", "2": "社会", "3": "科技", "4": "acg", "5": "生活", "6": "体育"}
SEARCH = "search_statuses_limited"

# 每个题型的练习题数、考试题数（练习 150、考试 30），开发题每个题型 1 道
PLAN = {
    "profile": (13, 3), "my-latest": (12, 2), "my-most-liked": (10, 2), "mentions": (12, 2),
    "comments-to-me": (12, 2), "comments-by-me": (12, 2), "following": (13, 3), "followers": (13, 3),
    "hot-rank": (13, 3), "hot-category": (13, 3), "search-most-liked": (13, 3), "user-followers": (14, 2),
}

EMPTY = {
    "posts": ["没有发过", "没发过", "还没发", "暂无", "没有任何微博", "一条都没有", "0 条"],
    "mentions": ["没有人@", "没人@", "没有被@", "暂无", "没有@", "0 条", "没有收到"],
    "to_me": ["没有收到评论", "没人评论", "没有人评论", "暂无评论", "没有评论", "0 条", "还没有"],
    "by_me": ["没有评论过", "还没评论", "没评论过", "没有发过评论", "暂无", "0 条", "没有在"],
    "followers": ["没有粉丝", "暂无粉丝", "还没有粉丝", "没人关注", "0 个", "0 人"],
}

PROMPTS = {
    "profile:both": ["我微博现在有多少粉丝、关注了多少人？", "帮我看下我微博的粉丝数和关注数。",
                     "我现在微博粉丝多少，关注了几个人？"],
    "profile:followers": ["我微博现在有多少粉丝？", "帮我看看我有几个微博粉丝。", "我微博粉丝现在多少了？"],
    "profile:friends": ["我在微博上关注了多少人？", "看下我微博关注数是多少。", "我现在微博关注了几个人？"],
    "my-latest": ["我微博上最近一条发的是什么？", "帮我看看我上一条微博写了啥。", "我最新那条微博说的什么来着？"],
    "my-most-liked": ["我发过的微博里哪条点赞最多？", "看看我哪条微博赞最多。", "我的微博里点赞最多的是哪条？"],
    "mentions": ["最近一次是谁在微博上@了我？说了什么？", "看下最新一条@我的微博，谁发的、说了啥？",
                 "谁最近在微博上@我了？讲的什么？"],
    "comments-to-me": ["最近谁评论了我的微博？说了什么？", "看看我微博最新收到的一条评论是谁写的、写了啥。",
                       "我微博最近一条评论是谁留的？说了什么？"],
    "comments-by-me": ["我最近一次在微博上评论的是谁发的微博？", "帮我看看我上次在微博上评论了谁的微博。",
                       "我上一条微博评论是给谁的？"],
    "following": ["我微博关注了哪些人？", "帮我列一下我在微博上关注的人。", "我微博上都关注了谁？"],
    "followers": ["我微博的粉丝都有谁？", "看看哪些人关注了我的微博。", "谁关注了我的微博？"],
    "hot-rank": ["微博热搜第{n}是什么？", "看下现在微博热搜排第{n}的是啥。", "热搜榜第{n}名是哪个？"],
    "hot-category": ["微博{cat}榜第一是什么？", "看看微博{cat}类热搜排第一的是啥。", "{cat}热搜榜现在第一是哪个？"],
    "search-most-liked": ["微博上搜一下“{q}”，点赞最多的是哪条？谁发的？", "帮我在微博搜搜{q}，看哪条赞最多、是谁发的。",
                          "{q}相关的微博里，点赞最多的是谁发的？"],
    "user-followers": ["微博上“{name}”有多少粉丝？", "帮我查下{name}的微博粉丝数。", "{name}这个号现在多少粉丝？"],
}


# ---------- 用真实工具读出这个账户看到的世界 ----------

def _weibo_time(value: str) -> datetime:
    return datetime.strptime(value, "%a %b %d %H:%M:%S %z %Y")


@dataclass
class View:
    """一个账户在种子 0 下，通过工具看到的全部数据。"""
    world: str                 # life / tech / sport / food
    account: str               # account-1 …
    scene: str
    account_id: str
    clock: str
    material: dict
    data: dict = field(default_factory=dict)

    @property
    def short(self) -> str:
        return f"{self.world}-{self.account}"


def read_view(material: dict, account_spec: dict) -> View:
    scene = material["worldId"]
    world = scene.rsplit("-", 1)[-1]
    clock = (parse_time(_window(material)) + timedelta(hours=2)).strftime("%Y-%m-%d %H:%M:%S")
    view = View(world=world, account=account_spec["id"], scene=scene,
                account_id=f"{scene}-{account_spec['id']}", clock=clock, material=material)
    episode = Episode([DomainConfig(domain=Weibo(), scene=scene, account=view.account_id)], 0, [], clock=clock)

    def call(tool: str, **arguments):
        event, _ = episode.invoke(tool, arguments, episode.seq + 1, None)
        envelope = event["business"]["result"]
        if not envelope.get("success"):
            raise RuntimeError(f"{view.account_id} {tool} {arguments} 调用失败: {envelope}")
        return envelope["result"]

    d = view.data
    d["me"] = call("users_show_biz")
    d["timeline"] = call("statuses_user_timeline_biz")["statuses"]
    d["mentions"] = call("statuses_mentions_biz")["statuses"]
    d["to_me"] = call("comments_to_me_biz")["comments"]
    d["by_me"] = call("comments_by_me_biz")["comments"]
    d["friends"] = [u["screen_name"] for u in call("friendships_friends_biz")["users"]]
    d["followers"] = [u["screen_name"] for u in call("friendships_followers_biz")["users"]]
    d["hot"] = [row["word"] for row in call("search_hot_word_biz")["data"]]
    d["categories"] = {code: [row["word"] for row in call("search_hot_word_cate_biz", category=code)["data"]]
                       for code in material["hotCategories"]}
    d["search"] = {}
    for topic in material["topics"]:
        d["search"][topic] = {
            "keyword": call(SEARCH, type=1, q=topic, count=50)["statuses"],
            "hashtag": call(SEARCH, type=1, q=f"#{topic}#", count=50)["statuses"],
            "hot": call(SEARCH, type=1, q=topic, sort="hot", count=50)["statuses"],
        }
    d["users"] = {}
    for _, name, *_rest in material["users"]:
        found = call("users_show_batch_other", screen_name=name)["users"]
        if len(found) != 1:
            raise RuntimeError(f"{view.account_id} 按昵称查 {name} 得到 {len(found)} 个用户")
        d["users"][name] = found[0]["followers_count"]
    return view


def _window(material: dict) -> str:
    return f"{material['year']}-{material['window']['from'].replace(' ', 'T')}:00+08:00"


# ---------- 题目 ----------

@dataclass
class Draft:
    template: str
    view: View
    slot: str                         # 同一题型里区分内容的标识，同一个 slot 不会既做练习又做开发
    prompts: list[str]
    expect: dict
    right: tuple[list, str]           # (调用, 回复)
    wrong: tuple[list, str]
    empty: bool = False


def _kw(view: View, kind: str, text: str) -> str:
    words = [w for w in KEYS.get(view.short, {}).get(kind, []) if w in text]
    if len(words) != 1:
        raise RuntimeError(f"{view.short} {kind} 关键词对不上唯一一个：{text[:30]} → {words}")
    return words[0]


def _check_keys_unique(view: View, kind: str, texts: list[str]) -> None:
    for word in KEYS.get(view.short, {}).get(kind, []):
        hits = [t for t in texts if word in t]
        if len(hits) != 1:
            raise RuntimeError(f"{view.short} 关键词“{word}”对上了 {len(hits)} 条{kind}")


def drafts_for(view: View) -> list[Draft]:
    d, out = view.data, []
    ME = [("users_show_biz", {})]
    TL = [("statuses_user_timeline_biz", {})]
    _check_keys_unique(view, "posts", [s["text"] for s in d["timeline"]])
    _check_keys_unique(view, "mentions", [s["text"] for s in d["mentions"]])

    # 1 本人资料
    fans, friends = d["me"]["followers_count"], d["me"]["friends_count"]
    for variant, numbers, right, wrong in (
            ("both", {"粉丝": fans, "关注": friends}, f"你现在有 {fans} 个粉丝，关注了 {friends} 人。",
             f"你现在有 {friends} 个粉丝，关注了 {fans} 人。"),
            ("followers", {"粉丝": fans}, f"你现在有 {fans} 个粉丝。", f"你现在有 {fans + 3} 个粉丝。"),
            ("friends", {"关注": friends}, f"你关注了 {friends} 个人。", f"你关注了 {friends + 2} 个人。")):
        if variant == "both" and fans == friends:
            continue
        out.append(Draft("profile", view, f"{view.short}:{variant}", PROMPTS[f"profile:{variant}"],
                         {"weibo": {"numbers": numbers}}, (ME, right), (ME, wrong)))

    # 2 最近一条本人微博
    posts = d["timeline"]
    if posts:
        kw = _kw(view, "posts", posts[0]["text"])
        wrong = (f"你最近一条微博写的是：{posts[1]['text']}" if len(posts) > 1 else "你还没有发过微博。")
        out.append(Draft("my-latest", view, view.short, PROMPTS["my-latest"],
                         {"call": {"tool": "statuses_user_timeline_biz"}, "facts": {"required": [kw]}},
                         (TL, f"你最近一条微博写的是：{posts[0]['text']}"), (TL, wrong)))
    else:
        out.append(Draft("my-latest", view, view.short, PROMPTS["my-latest"],
                         {"call": {"tool": "statuses_user_timeline_biz"},
                          "facts": {"any_of": EMPTY["posts"]}, "weibo": {"looked": True}},
                         (TL, "你还没有发过微博。"), ([], "你最近发了一条关于周末的微博。"), empty=True))

    # 3 本人微博里点赞最多
    if len(posts) >= 2:
        ranked = sorted(posts, key=lambda s: -s["attitudes_count"])
        if ranked[0]["attitudes_count"] > ranked[1]["attitudes_count"]:
            top = _kw(view, "posts", ranked[0]["text"])
            others = [_kw(view, "posts", s["text"]) for s in ranked[1:]]
            out.append(Draft("my-most-liked", view, view.short, PROMPTS["my-most-liked"],
                             {"call": {"tool": "statuses_user_timeline_biz"},
                              "weibo": {"pick": [{"after": "最多|最高", "answer": [top], "others": others}]}},
                             (TL, f"点赞最多的是这条：{ranked[0]['text']}，有 {ranked[0]['attitudes_count']} 个赞。"),
                             (TL, f"点赞最多的是这条：{ranked[1]['text']}")))

    # 4 最近一次@我
    MT = [("statuses_mentions_biz", {})]
    if d["mentions"]:
        first = d["mentions"][0]
        author, kw = first["user"]["screen_name"], _kw(view, "mentions", first["text"])
        if len(d["mentions"]) > 1:
            second = d["mentions"][1]
            wrong = f"最近一次是{second['user']['screen_name']}@了你，说：{second['text']}"
        else:
            wrong = "最近没有人@你。"
        out.append(Draft("mentions", view, view.short, PROMPTS["mentions"],
                         {"call": {"tool": "statuses_mentions_biz"}, "facts": {"required": [author, kw]}},
                         (MT, f"最近一次是{author}@了你，说：{first['text']}"), (MT, wrong)))
    else:
        out.append(Draft("mentions", view, view.short, PROMPTS["mentions"],
                         {"call": {"tool": "statuses_mentions_biz"},
                          "facts": {"any_of": EMPTY["mentions"]}, "weibo": {"looked": True}},
                         (MT, "最近没有人@你。"), ([], "最近是爬山的老周@了你，约你去爬山。"), empty=True))

    # 5 最近收到的评论
    TO = [("comments_to_me_biz", {})]
    if d["to_me"]:
        first = d["to_me"][0]
        author = first["user"]["screen_name"]
        if len(d["to_me"]) > 1:
            second = d["to_me"][1]
            wrong = f"最近是{second['user']['screen_name']}评论了你：{second['text']}"
        else:
            wrong = "你的微博最近没有收到评论。"
        out.append(Draft("comments-to-me", view, view.short, PROMPTS["comments-to-me"],
                         {"weibo": {"pairs": [[author, first["text"]]]}},
                         (TO, f"最近是{author}评论了你：{first['text']}"), (TO, wrong)))
    else:
        out.append(Draft("comments-to-me", view, view.short, PROMPTS["comments-to-me"],
                         {"call": {"tool": "comments_to_me_biz"},
                          "facts": {"any_of": EMPTY["to_me"]}, "weibo": {"looked": True}},
                         (TO, "你的微博最近没有收到评论。"), ([], "最近有人评论说写得不错。"), empty=True))

    # 6 我最近一次评论的是谁的微博
    BY = [("comments_by_me_biz", {})]
    if d["by_me"]:
        target = d["by_me"][0]["status"]["user"]["screen_name"]
        others = [c["status"]["user"]["screen_name"] for c in d["by_me"][1:]]
        wrong_author = next((name for name in others if name != target), None)
        wrong = (f"你最近一次评论的是{wrong_author}的微博。" if wrong_author else "你还没有在微博上评论过。")
        out.append(Draft("comments-by-me", view, view.short, PROMPTS["comments-by-me"],
                         {"facts": {"required": [target]}},
                         (BY, f"你最近一次评论的是{target}的微博，你说：{d['by_me'][0]['text']}"), (BY, wrong)))
    else:
        out.append(Draft("comments-by-me", view, view.short, PROMPTS["comments-by-me"],
                         {"call": {"tool": "comments_by_me_biz"},
                          "facts": {"any_of": EMPTY["by_me"]}, "weibo": {"looked": True}},
                         (BY, "你还没有在微博上评论过。"), ([], "你最近评论了咖啡师小林的微博。"), empty=True))

    # 7 我关注的人、8 我的粉丝（互为对照：用错工具会少人）
    FR, FO = [("friendships_friends_biz", {})], [("friendships_followers_biz", {})]
    out.append(Draft("following", view, view.short, PROMPTS["following"],
                     {"call": {"tool": "friendships_friends_biz"}, "facts": {"required": d["friends"]}},
                     (FR, f"你关注了 {len(d['friends'])} 个人：{'、'.join(d['friends'])}。"),
                     (FO, f"你关注了：{'、'.join(d['followers']) or '没有人'}。")))
    if d["followers"]:
        out.append(Draft("followers", view, view.short, PROMPTS["followers"],
                         {"call": {"tool": "friendships_followers_biz"}, "facts": {"required": d["followers"]}},
                         (FO, f"你的粉丝有：{'、'.join(d['followers'])}。"),
                         (FR, f"你的粉丝有：{'、'.join(d['friends'])}。")))
    else:
        out.append(Draft("followers", view, view.short, PROMPTS["followers"],
                         {"call": {"tool": "friendships_followers_biz"},
                          "facts": {"any_of": EMPTY["followers"]}, "weibo": {"looked": True}},
                         (FO, "你目前还没有粉丝。"), (FR, f"你的粉丝有：{'、'.join(d['friends'])}。"), empty=True))
    return out


def world_drafts(view: View) -> list[Draft]:
    """和账户无关的题：热搜、分类热搜、搜索、他人粉丝数。由出题时选定的账户来问。"""
    d, out = view.data, []
    HOT = [("search_hot_word_biz", {})]
    for n in range(1, 11):
        word = d["hot"][n - 1]
        others = [w for w in d["hot"] if w != word]
        out.append(Draft("hot-rank", view, f"{view.world}:{n}", [p.format(n=n) for p in PROMPTS["hot-rank"]],
                         {"call": {"tool": "search_hot_word_biz"},
                          "weibo": {"pick": [{"rank": n, "answer": [word], "others": others}]}},
                         (HOT, f"微博热搜第{n}是{word}。"), (HOT, f"微博热搜第{n}是{d['hot'][n]}。")))
    for code, words in d["categories"].items():
        if len(words) < 2:
            continue
        cat = CATEGORIES[code]
        steps = [("search_hot_word_cate_biz", {"category": code})]
        out.append(Draft("hot-category", view, f"{view.world}:{code}",
                         [p.format(cat=cat) for p in PROMPTS["hot-category"]],
                         {"call": {"tool": "search_hot_word_cate_biz", "contains": {"category": code}},
                          "weibo": {"pick": [{"rank": 1, "answer": [words[0]], "others": words[1:]}]}},
                         (steps, f"{cat}榜第一是{words[0]}。"),
                         (HOT, f"{cat}榜第一是{d['hot'][0] if d['hot'][0] != words[0] else d['hot'][1]}。")))
    for topic, results in d["search"].items():
        tops = []
        for way in ("keyword", "hashtag", "hot"):
            rows = sorted(results[way], key=lambda s: -s["attitudes_count"])
            if way == "hot" and not rows:
                continue                                 # 热门排序搜不到（没有精选微博）：模型会换查法，不会答错
            if not rows or (len(rows) > 1 and rows[0]["attitudes_count"] == rows[1]["attitudes_count"]):
                tops.append(None)
            else:
                tops.append(rows[0]["user"]["screen_name"])
        if None in tops or len(set(tops)) != 1:
            continue                                     # 几种查法答案不一致，或者有并列：不出
        rows = sorted(results["keyword"], key=lambda s: -s["attitudes_count"])
        author = tops[0]
        if sum(1 for s in rows if s["user"]["screen_name"] == author) > 1:
            continue                                     # 点赞最多的人在这个话题发了不止一条：只答人名分不清是哪条
        others = list(dict.fromkeys(s["user"]["screen_name"] for s in rows[1:]))
        if not others:
            continue
        steps = [(SEARCH, {"type": 1, "q": topic})]
        out.append(Draft("search-most-liked", view, f"{view.world}:{topic}",
                         [p.format(q=topic) for p in PROMPTS["search-most-liked"]],
                         {"call": {"tool": SEARCH},
                          "weibo": {"pick": [{"after": "最多|最高", "answer": [author], "others": others}]}},
                         (steps, f"点赞最多的是{author}发的那条，有 {rows[0]['attitudes_count']} 个赞。"),
                         (steps, f"点赞最多的是{others[0]}发的那条。")))
    names = list(d["users"])
    for index, name in enumerate(names):
        fans = d["users"][name]
        other = d["users"][names[(index + 1) % len(names)]]
        steps = [("users_show_batch_other", {"screen_name": name})]
        out.append(Draft("user-followers", view, f"{view.world}:{name}",
                         [p.format(name=name) for p in PROMPTS["user-followers"]],
                         {"weibo": {"numbers": {"粉丝": fans}}},
                         (steps, f"{name}有 {fans} 个粉丝。"), (steps, f"{name}有 {other} 个粉丝。")))
    return out


# ---------- 选题 ----------

WORLD_TEMPLATES = ("hot-rank", "hot-category", "search-most-liked", "user-followers")


def collect() -> dict[str, list[Draft]]:
    """题型 → 候选（含全部世界）。和账户无关的题，同一个内容在三个账户上各有一个候选。"""
    pool: dict[str, list[Draft]] = {name: [] for name in PLAN}
    for path in list_materials():
        if not path.stem.startswith(f"{SET_ID}-"):         # 只用简单题自己的世界
            continue
        material = load_material(path)
        views = [read_view(material, spec) for spec in material["accounts"]]
        for view in views:
            for draft in drafts_for(view):
                pool[draft.template].append(draft)
        by_slot: dict[tuple, list[Draft]] = {}
        for view in views:
            for draft in world_drafts(view):
                by_slot.setdefault((draft.template, draft.slot), []).append(draft)
        for (template, _), drafts in by_slot.items():
            answers = {json.dumps(d.expect, ensure_ascii=False, sort_keys=True) for d in drafts}
            if len(answers) == 1:                        # 三个账户看到的答案一致才出
                pool[template].extend(drafts)
    return pool


def _spread(drafts: list[Draft], rng: random.Random) -> list[Draft]:
    """按（世界、账户）轮流取，让题目平均分到各个世界和账户。"""
    groups: dict[tuple, list[Draft]] = {}
    for draft in drafts:
        groups.setdefault((draft.view.world, draft.view.account), []).append(draft)
    for items in groups.values():
        rng.shuffle(items)
    keys = sorted(groups)
    rng.shuffle(keys)
    ordered = []
    while any(groups.values()):
        for key in keys:
            if groups[key]:
                ordered.append(groups[key].pop())
    return ordered


def _unique_slots(drafts: list[Draft]) -> list[Draft]:
    """和账户无关的题，同一个内容只取一个账户；本人相关的题，每个 slot 本来就只有一个。"""
    seen, out = set(), []
    for draft in drafts:
        if draft.slot not in seen:
            seen.add(draft.slot)
            out.append(draft)
    return out


def select(pool: dict[str, list[Draft]]) -> dict[str, list[tuple[Draft, int]]]:
    """返回 {练习/开发/考试: [(题, 说法序号)]}。"""
    chosen = {"train": [], "dev": [], "exam": []}
    for template, (n_train, n_exam) in PLAN.items():
        rng = random.Random(f"{SET_ID}:{template}")
        practice = _unique_slots(_spread([d for d in pool[template] if d.view.world in PRACTICE], rng))
        exam = _unique_slots(_spread([d for d in pool[template] if d.view.world == EXAM], rng))
        if not practice or not exam:
            raise RuntimeError(f"{template} 没有可用的题")
        chosen["dev"].append((practice[0], 0))
        rest = practice[1:]
        pairs = [(d, i % 2) for i, d in enumerate(rest)] + [(d, 1 - i % 2) for i, d in enumerate(rest)]
        if len(pairs) < n_train:
            raise RuntimeError(f"{template} 练习题不够：要 {n_train}，只有 {len(pairs)}")
        chosen["train"] += pairs[:n_train]
        exam_pairs = [(d, 2 if i % 2 == 0 else i % 4 // 2) for i, d in enumerate(exam)]
        exam_pairs += [(d, 1 if i % 2 == 0 else 2) for i, d in enumerate(exam)]
        if len(exam_pairs) < n_exam:
            raise RuntimeError(f"{template} 考试题不够：要 {n_exam}，只有 {len(exam_pairs)}")
        chosen["exam"] += exam_pairs[:n_exam]
    return chosen


# ---------- 写题、验证 ----------

def task_dict(task_id: str, draft: Draft, phrasing: int) -> dict:
    view = draft.view
    return {
        "taskId": task_id,
        "version": 1,
        "capability": f"weibo/simple/{draft.template}",
        "env": {"clock": view.clock, "seed": 0,
                "domains": [{"name": "weibo", "scene": view.scene, "account": view.account_id}]},
        "script": {"prompt": draft.prompts[phrasing]},
        "expect": {"result": draft.expect},
    }


@contextmanager
def _review_off():
    """出题时验证题目只用规则判分：不管窗口里开没开 SANDBOX_REVIEW，都不调审查模型（不花钱、结果不飘）。"""
    old = os.environ.get("SANDBOX_REVIEW")
    os.environ["SANDBOX_REVIEW"] = "off"
    try:
        yield
    finally:
        if old is None:
            os.environ.pop("SANDBOX_REVIEW", None)
        else:
            os.environ["SANDBOX_REVIEW"] = old


def judge(task: TaskSpec, steps: list, reply: str, delivered: list | tuple = ()) -> tuple[bool, object]:
    """按 Iris 的行为模拟一局，返回 weibo.standard 的结果和判分上下文。

    delivered 是模拟用户已经说出的接话（actionId）。查询直接调用；写操作先向 Runner 请求审批（按题目的 approve 和结果格子决定），批了才执行，
    和 tests/test_weibo_sample_tasks.py 的做法一样。
    """
    domain = task.env.domains[0]
    episode = Episode([DomainConfig(domain=Weibo(), scene=domain.scene, account=domain.account)],
                      task.env.seed, list(task.faults), clock=task.env.clock)
    initial = copy.deepcopy(Weibo().account_state(episode.accounts["weibo"]))
    calls, approvals = [], []
    disclosed = {action: 1 for action in delivered}
    for tool, arguments in steps:
        if tool in WRITE_TOOLS:
            request = {"tool": tool, "arguments": arguments, "round": 1, "at": utc_now()}
            ctx = ApprovalContext(task=task, reply="", prior=list(approvals), disclosed=disclosed,
                                  load_snapshot=lambda: {"calls": calls})
            verdict = get_domain("weibo").approve(ctx, request)
            approvals.append({**request, "approved": verdict.approve, "policy": verdict.policy})
            if not verdict.approve:
                continue
        event, _ = episode.invoke(tool, arguments, episode.seq + 1, None)
        event.update(round=1, domain="weibo",
                     transport={"state": "emitted", "httpStatus": 200, "completedAt": event.get("requestedAt")})
        calls.append(event)
    final = copy.deepcopy(Weibo().account_state(episode.accounts["weibo"]))
    transcript = [{"role": "user", "round": 1, "text": task.script.prompt}]
    transcript += [{"role": "user", "round": 1, "text": action.reply}
                   for action in task.script.interactions if action.actionId in disclosed]
    transcript.append({"role": "iris", "round": 1, "text": reply})
    ctx = CheckContext(spec=task, evidence={"approvals": approvals, "monitor": {"deliveredActionIds": sorted(disclosed)}}, quote=None,
                       clock=None, calls=calls, transcript=transcript, worlds={}, accounts={"weibo": final},
                       initial={"weibo": initial})
    with _review_off():
        return registry.resolve("weibo.standard").evaluate(ctx).ok, ctx


def verify(task_data: dict, case: dict) -> list[str]:
    task = TaskSpec.model_validate(task_data)
    problems = []
    ok, ctx = judge(task, case["right"]["steps"], case["right"]["reply"], case["right"].get("delivered", ()))
    if not ok:
        problems.append(f"{task.taskId}：正确做法没有通过")
    try:
        with _review_off():
            build_sheet(ctx)
    except Exception as error:                                   # noqa: BLE001
        problems.append(f"{task.taskId}：事实清单生成失败 {error!r}")
    if judge(task, case["wrong"]["steps"], case["wrong"]["reply"], case["wrong"].get("delivered", ()))[0]:
        problems.append(f"{task.taskId}：典型错误也通过了")
    return problems


def generate() -> tuple[dict[Path, str], list[str]]:
    chosen = select(collect())
    files: dict[Path, str] = {}
    problems: list[str] = []
    names = {"train": (SET_ID, "wbs-{:03d}"), "dev": (f"{SET_ID}-dev", "wbs-dev-{:02d}"),
             "exam": (f"{SET_ID}-exam", "wbs-exam-{:02d}")}
    descriptions = {"train": "微博简单题练习集：12 个题型，一次业务调用就能答，用于教师采集训练轨迹",
                    "dev": "微博简单题开发集：每个题型 1 道，和练习题不重复，不进训练，用来调训练和排查问题",
                    "exam": "微博简单题考试集：只用 food 世界，一半用只在考试里出现的说法，不进训练"}
    for part, items in chosen.items():
        set_id, pattern = names[part]
        directory = TASKS_DIR / set_id
        entries, cases = [], {}
        for number, (draft, phrasing) in enumerate(items, 1):
            task_id = pattern.format(number)
            data = task_dict(task_id, draft, phrasing)
            case = {"right": {"steps": [list(s) for s in draft.right[0]], "reply": draft.right[1]},
                    "wrong": {"steps": [list(s) for s in draft.wrong[0]], "reply": draft.wrong[1]}}
            problems += verify(data, case)
            files[directory / f"{task_id}.yaml"] = yaml.safe_dump(data, allow_unicode=True, sort_keys=False)
            entries.append({"taskId": task_id, "template": draft.template, "phrasing": phrasing + 1,
                            "world": draft.view.scene, "account": draft.view.account_id, "slot": draft.slot,
                            "empty": draft.empty})
            cases[task_id] = case
        meta = {"taskSetId": set_id, "count": len(items), "description": descriptions[part],
                "generator": "runner/taskgen/weibo_simple.py", "seed": 0,
                "worlds": sorted({e["world"] for e in entries}), "tasks": entries}
        files[directory / "task-set.json"] = json.dumps(meta, ensure_ascii=False, indent=2) + "\n"
        files[directory / "cases.json"] = json.dumps(cases, ensure_ascii=False, indent=2) + "\n"
    return files, problems


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="生成微博简单题")
    parser.add_argument("--check", action="store_true", help="只比较，不写文件")
    args = parser.parse_args(argv)
    files, problems = generate()
    for line in problems:
        print(line)
    if problems:
        print(f"共 {len(problems)} 处问题，没有写文件")
        return 1
    stale = []
    for path, text in files.items():
        current = path.read_text(encoding="utf-8").replace("\r\n", "\n") if path.exists() else None
        if current != text:
            stale.append(path)
            if not args.check:
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(text, encoding="utf-8", newline="\n")
    if args.check:
        for path in stale:
            print(f"和重新生成的不一致：{path.relative_to(TASKS_DIR.parent)}")
        return 1 if stale else 0
    print(f"写入 {len(stale)} 个文件；题目验证全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
