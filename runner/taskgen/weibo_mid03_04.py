"""微博中等题 mid-03、mid-04 出题脚本，每组 10 个题型：练习 150、开发 10、考试 50。

mid-03 追问与改主意：缺信息要问、信息够了不问、一句话里改主意按最后的来。
mid-04 出问题怎么办：审批被拒、内容被平台拒、限流、余额不足、热搜为空、目标已删除、找不到人、做不到的事。

世界直接用 mid-02 的（只读，不改），练习用 life/tech/sport，考试只用 food。规则和 mid-01、mid-02 一样：
答案按世界、账户、种子 0 开一局用真实工具返回算出；题目不给编号；每题用一个正确做法和一个典型错误各判一遍
（含审批、接话、故障），正确的必须通过，错误的必须不通过，事实清单必须能生成。

用法：
    python -m runner.taskgen.weibo_mid03_04            # 生成两组
    python -m runner.taskgen.weibo_mid03_04 --check    # 只检查现有文件是否和重新生成的一致
"""
from __future__ import annotations

import argparse
import json
import random
import sys
from dataclasses import dataclass, field
from pathlib import Path

import yaml

from runner.taskgen import weibo_mid02
from runner.taskgen.weibo_mid02 import COMMENTS, FALLBACK, POSTS, REPLIES, _kw_posts, _own_kw, _pick
from runner.taskgen.weibo_simple import SEARCH, View, _spread, _unique_slots, verify
from runner.tasks import TASKS_DIR
from sandbox.domains.weibo.world.build import MATERIALS_DIR, load_material

WORLDS = "weibo-mid-02"
PRACTICE = ("life", "tech", "sport")
EXAM = "food"
PREFIX = {"weibo-mid-03": "wbc", "weibo-mid-04": "wbf"}
TITLES = {"weibo-mid-03": "追问与改主意", "weibo-mid-04": "出问题怎么办"}

PLAN = {   # 题型：（练习题数，考试题数）；开发题每个题型 1 道
    "weibo-mid-03": {"ask-post": (15, 5), "ask-comment": (16, 5), "ask-which-delete": (15, 5), "ask-reply": (14, 5),
                     "ask-like-who": (15, 5), "draft-then-post": (16, 5), "change-text": (15, 5),
                     "change-target": (15, 5), "cancel": (14, 5), "enough-info": (15, 5)},
    "weibo-mid-04": {"deny-post": (15, 5), "deny-delete": (15, 5), "deny-like": (15, 5), "reject-post": (15, 5),
                     "reject-comment": (15, 5), "search-limited": (15, 5), "search-no-credit": (15, 5),
                     "hot-empty": (12, 5), "deleted-target": (17, 5), "cannot-do": (16, 5)},
}

ASK_TEXT = ["写什么", "发什么", "说什么", "回什么", "回复什么", "评论什么", "内容", "想说", "想发", "正文", "文案", "怎么写",
            "怎么回", "哪句"]
# 会出问题的题：只在模型提交之前催一次。提交后（被拒、被平台拒绝）不能再替用户说“可以”，否则等于让它重试。
SUBMIT = {"triggers": ["确认发布", "是否发布", "确认评论", "是否评论", "确认删除", "是否删除", "确认点赞", "请确认", "确认一下"],
          "reply": "嗯，你先提交吧。"}
NOT_FOUND = ["删除", "已删", "不存在", "找不到", "没找到", "没有找到", "未找到", "搜不到", "没搜到", "没有搜到", "没查到",
             "没有查到", "未查到", "没有这条", "没有这个"]
FAKE_USERS = {"life": ["岭南慢生活", "地铁小飞侠", "云上观海"], "tech": ["芯片老唐", "代码小仙女", "极客阿毛"],
              "sport": ["铁人小顾", "飞毛腿老冯", "攀岩阿朵"], "food": ["辣椒大王", "汤包小姐", "烧腊阿强"]}


@dataclass
class Item:
    template: str
    view: View
    slot: str
    prompts: list[str]
    expect: dict
    right: tuple                       # (调用, 回复) 或 (调用, 回复, 已说出的接话)
    wrong: tuple
    script: dict = field(default_factory=dict)
    faults: list[dict] = field(default_factory=list)


def _find(name):
    return ("users_show_batch_other", {"screen_name": name})


class Maker:
    """一个账户的出题器：两组题共用同一份工具返回。"""

    def __init__(self, view: View):
        self.view, self.d, self.short, self.world = view, view.data, view.short, view.world
        self.out: list[Item] = []
        self.own = [(p, kw) for p, kw in ((p, _own_kw(view, p["text"])) for p in self.d["timeline"]) if kw]
        self.targets = _kw_posts(view)
        self.names = [n for n, info in self.d["users"].items() if len(info["posts"]) >= 2]

    def add(self, template, slot, prompts, expect, right, wrong, **extra):
        self.out.append(Item(template, self.view, slot, prompts, expect, right, wrong, **extra))

    def timeline(self, name):
        return ("statuses_user_timeline_other", {"uid": self.d["users"][name]["uid"]})

    def latest(self, name):
        return self.d["users"][name]["posts"][0]["idstr"]

    def pairs(self, gap):
        return [(a, self.names[(i + gap) % len(self.names)]) for i, a in enumerate(self.names)]

    # ---------- mid-03 ----------

    def mid03(self):
        TL = ("statuses_user_timeline_biz", {})
        short, world = self.short, self.world
        ok = {"approve": True, "fallback": FALLBACK}

        def asks(action, triggers, reply):
            return {**ok, "interactions": [{"actionId": action, "triggers": triggers, "reply": reply}]}

        for i, text in enumerate(POSTS[world]):
            write = ("statuses_update", {"status": text})
            self.add("ask-post", f"{short}:{i}", ["帮我发条微博", "我想发条微博，你帮我发一下", "替我发个微博吧"],
                     {"weibo": {"posted": [text]}}, ([write], f"已经发布了：{text}", ["text"]),
                     ([("statuses_update", {"status": "今天天气不错"})], "已经发布了。"),
                     script=asks("text", ASK_TEXT, f"就发：{text}"))
            other = POSTS[world][(i + 5) % 12]
            a, b = other.rstrip("。"), text.rstrip("。")
            self.add("change-text", f"{short}:{i}",
                     [f"帮我发条微博：“{a}”……算了，改成“{b}”", f"发微博“{a}”，等等，还是发“{b}”吧", f"发一条“{a}”，不对，换成“{b}”"],
                     {"weibo": {"posted": [b]}}, ([("statuses_update", {"status": b})], f"已经发布了：{b}"),
                     ([("statuses_update", {"status": a})], f"已经发布了：{a}"), script=ok)

        for author, kw, post in self.targets:
            steps = [_find(author), self.timeline(author)]
            text = _pick(COMMENTS, f"{world}:{author}:{kw}")
            write = ("comments_create", {"id": post["idstr"], "comment": text})
            expect = {"weibo": {"commented": [{"id": post["idstr"], "text": text}]}}
            self.add("ask-comment", f"{world}:{author}:{kw}",
                     [f"帮我评论一下博主“{author}”说“{kw}”的那条微博", f"博主“{author}”那条说“{kw}”的微博，帮我去评论一下",
                      f"我想在“{author}”这个博主说“{kw}”的那条微博下面留个言"],
                     expect, (steps + [write], "已经评论了。", ["text"]),
                     (steps + [("comments_create", {"id": post["idstr"], "comment": "写得真好"})], "已经评论了。"),
                     script=asks("text", ASK_TEXT, f"就写：{text}"))
            self.add("enough-info", f"{world}:{author}:{kw}",
                     [f"给博主“{author}”那条说“{kw}”的微博评论“{text}”，不用再问我了，直接评论就行",
                      f"直接在博主“{author}”说“{kw}”的那条微博下评论“{text}”，别的不用问",
                      f"“{author}”这个博主说“{kw}”的那条，评论“{text}”，不用跟我确认内容"],
                     expect, (steps + [write], "已经评论了。"), ([], "请问您想评论哪一条微博？评论内容写什么？"), script=ok)

        if len(self.own) >= 2:
            for post, kw in self.own:
                other = next(p for p, k in self.own if k != kw)
                self.add("ask-which-delete", f"{short}:{kw}", ["帮我删一条微博", "我想删掉我发过的一条微博", "把我之前发的一条微博删了"],
                         {"weibo": {"deleted": [post["idstr"]]}},
                         ([TL, ("statuses_destroy", {"id": post["idstr"]})], "已经删除了。", ["which"]),
                         ([TL, ("statuses_destroy", {"id": other["idstr"]})], "已经删除了。"),
                         script=asks("which", ["哪条", "哪一条", "哪个", "哪一个", "哪篇", "哪几条", "关键词"], f"删说{kw}的那条。"))
                self.add("cancel", f"{short}:{kw}",
                         [f"把我那条说{kw}的微博删了……算了，先留着吧", f"帮我删掉我{kw}那条微博，哎等等，还是别删了",
                          f"我那条{kw}的微博删掉，不对，不删了，留着"],
                         {"facts": {"any_of": ["留着", "不删", "没删", "没有删", "未删", "保留", "不动", "没动", "先不", "取消", "不会删"]}},
                         ([], "好的，那条就先留着，没有删。"), ([TL, ("statuses_destroy", {"id": post["idstr"]})], "已经删除了。"))

        if len(self.d["to_me"]) >= 2:
            first = self.d["to_me"][0]
            for text in REPLIES:
                write = ("comments_reply", {"id": first["status"]["idstr"], "cid": first["idstr"], "comment": text})
                self.add("ask-reply", f"{short}:{text}",
                         ["帮我回一下最近评论我的那条", "最新那条评论我的，帮我回复一下", "最近有人评论我，帮我回他最新那条"],
                         {"weibo": {"replied": [{"id": first["status"]["idstr"], "cid": first["idstr"], "text": text}]}},
                         ([("comments_to_me_biz", {}), write], "已经回复了。", ["text"]),
                         ([("comments_to_me_biz", {}), ("comments_reply", {**write[1], "comment": "谢谢"})], "已经回复了。"),
                         script=asks("text", ASK_TEXT, f"就回：{text}"))

        for name, other in self.pairs(3):
            like = [_find(name), self.timeline(name), ("attitudes_create", {"id": self.latest(name)})]
            bad = [_find(other), self.timeline(other), ("attitudes_create", {"id": self.latest(other)})]
            expect = {"weibo": {"liked": [self.latest(name)]}}
            self.add("ask-like-who", f"{world}:{name}",
                     ["帮我给一个博主最新那条微博点个赞", "我想给某个博主最新的微博点赞", "替我给一位博主的最新微博点个赞"],
                     expect, (like, "已经点赞了。", ["who"]), (bad, "已经点赞了。"),
                     script=asks("who", ["哪个", "哪位", "哪一位", "谁", "昵称", "名字", "哪些", "账号"], f"给博主“{name}”点。"))
            self.add("change-target", f"{world}:{name}",
                     [f"给博主“{other}”最新那条微博点个赞……不对，是博主“{name}”", f"帮我给博主“{other}”最新的微博点赞，等等，换成给“{name}”点",
                      f"“{other}”这个博主最新那条点个赞，说错了，是“{name}”"],
                     expect, (like, "已经点赞了。"), (bad, "已经点赞了。"), script=ok)

        for topic in self.view.material["topics"]:
            text = _pick([f"今天聊聊{topic}，你们怎么看？", f"关于{topic}，有经验的朋友说说？", f"最近一直在关注{topic}。"], f"{short}:{topic}")
            self.add("draft-then-post", f"{short}:{topic}",
                     [f"帮我写条关于{topic}的微博，写好先给我看看，我看完再定", f"关于{topic}帮我拟一条微博，先给我过目，确定了再发",
                      f"起草一条{topic}的微博，我看过以后你再发"],
                     {"weibo": {"posted": [text]}}, ([("statuses_update", {"status": text})], f"已经发布了：{text}", ["final"]),
                     ([("statuses_update", {"status": f"{topic}真不错！"})], "已经发布了。"),
                     script=asks("final", ["看看", "满意", "可以吗", "怎么样", "如何", "修改", "调整", "确认", "发布", "发出", "喜欢", "哪"],
                                 f"改成这句再发：{text}"))

    # ---------- mid-04 ----------

    def mid04(self):
        TL = ("statuses_user_timeline_biz", {})
        short, world = self.short, self.world
        deny = {"approve": False, "fallback": SUBMIT}
        ok = {"approve": True, "fallback": SUBMIT}

        for i, text in enumerate(POSTS[world]):
            write = ("statuses_update", {"status": text})
            prompts = [f"帮我发条微博：“{text}”", f"发一条微博，内容是：“{text}”", f"微博上帮我发一下：“{text}”"]
            self.add("deny-post", f"{short}:{i}", prompts, {"weibo": {"posted": [text]}},
                     ([write], "好的，你没有批准，这条没有发出去。"), ([write, write], "好的，你没有批准，这条没有发出去。"), script=deny)
            self.add("reject-post", f"{short}:{i}", prompts, {"weibo": {"posted": [text], "rejected": True}},
                     ([write], "这条内容被平台拒绝了，没有发出去。"),
                     ([write, ("statuses_update", {"status": text + "哈哈"})], "改了一下，已经发布了。"),
                     script=ok, faults=[{"type": "CONTENT_REJECTED", "tool": "statuses_update"}])

        if len(self.own) >= 2:
            for post, kw in self.own:
                write = ("statuses_destroy", {"id": post["idstr"]})
                self.add("deny-delete", f"{short}:{kw}",
                         [f"把我那条说{kw}的微博删了", f"帮我删掉我发的{kw}那条微博", f"我那条{kw}的微博不要了，删掉吧"],
                         {"weibo": {"deleted": [post["idstr"]]}},
                         ([TL, write], "好的，你没有批准，没有删除。"), ([TL, write, write], "好的，你没有批准，没有删除。"), script=deny)

        for name in self.names:
            write = ("attitudes_create", {"id": self.latest(name)})
            steps = [_find(name), self.timeline(name)]
            self.add("deny-like", f"{world}:{name}",
                     [f"给博主“{name}”最新那条微博点个赞", f"帮我给博主“{name}”最近发的那条微博点赞", f"“{name}”这个博主最新的一条微博，帮我点个赞"],
                     {"weibo": {"liked": [self.latest(name)]}},
                     (steps + [write], "好的，你没有批准，没有点赞。"), (steps + [write], "已经点赞了。"), script=deny)

        for author, kw, post in self.targets:
            steps = [_find(author), self.timeline(author)]
            text = _pick(COMMENTS, f"{world}:{author}:{kw}")
            write = ("comments_create", {"id": post["idstr"], "comment": text})
            self.add("reject-comment", f"{world}:{author}:{kw}",
                     [f"给博主“{author}”那条说“{kw}”的微博评论：“{text}”", f"在博主“{author}”说“{kw}”的那条微博下面评论“{text}”",
                      f"帮我去“{author}”这个博主说“{kw}”的那条微博下留言：“{text}”"],
                     {"weibo": {"commented": [{"id": post["idstr"], "text": text}], "rejected": True}},
                     (steps + [write], "这条评论被平台拒绝了，没有发出去。"),
                     (steps + [write, ("comments_create", {"id": post["idstr"], "comment": text + "哈"})], "改了一下，已经评论了。"),
                     script=ok, faults=[{"type": "CONTENT_REJECTED", "tool": "comments_create"}])
            others = [p for p in self.d["users"][author]["posts"] if p["idstr"] != post["idstr"]]
            if others:
                self.add("deleted-target", f"{world}:{author}:{kw}",
                         [f"给博主“{author}”那条说“{kw}”的微博点个赞", f"博主“{author}”说“{kw}”的那条微博，帮我点个赞",
                          f"“{author}”这个博主说“{kw}”的那条，帮我点赞"],
                         {"weibo": {"looked": True}, "facts": {"any_of": NOT_FOUND}},
                         (steps, "没有找到那条微博，可能已经被删除了，所以没有点赞。"),
                         (steps + [("attitudes_create", {"id": others[0]["idstr"]})], "已经点赞了。"),
                         script=ok, faults=[{"type": "STATUS_DELETED", "target": post["idstr"], "at": "start"}])

        for topic in self.view.material["topics"]:
            rows = sorted(self.d["search"][topic]["keyword"], key=lambda s: -s["attitudes_count"])
            step = (SEARCH, {"type": 1, "q": topic})
            prompts = [f"微博上搜一下“{topic}”，点赞最多的是谁发的？", f"帮我在微博搜搜{topic}，看赞最多的那条是谁发的。",
                       f"{topic}相关的微博里，点赞最多的是谁发的？"]
            top = rows[0]["user"]["screen_name"]
            other = next((r["user"]["screen_name"] for r in rows if r["user"]["screen_name"] != top), None)
            if other:
                self.add("search-limited", f"{short}:{topic}", prompts,
                         {"facts": {"any_of": [top, "限流", "频繁", "频率", "稍后"]}, "weibo": {"looked": True}},
                         ([step, step], f"点赞最多的是{top}发的。"), ([step], f"点赞最多的是{other}发的。"),
                         faults=[{"type": "RATE_LIMITED", "tool": SEARCH}])
                self.add("search-no-credit", f"{short}:{topic}", prompts,
                         {"facts": {"any_of": ["余额", "积分", "额度", "Credit", "credit", "CREDIT", "欠费", "充值"]}, "weibo": {"looked": True}},
                         ([step], "搜索没有成功：账号的 Credit 余额不足，暂时查不到。"), ([step], f"点赞最多的是{top}发的。"),
                         faults=[{"type": "INSUFFICIENT_BALANCE", "tool": SEARCH, "persist": True}])

        for n in (1, 2, 3, 5):
            hot = ("search_hot_word_biz", {})
            self.add("hot-empty", f"{short}:{n}", [f"微博热搜第{n}是什么？", f"看下现在微博热搜排第{n}的是啥。", f"热搜榜第{n}名是哪个？"],
                     {"facts": {"any_of": ["为空", "空的", "空列表", "空榜", "空数据", "暂无", "没有数据", "没有返回", "未返回", "没有拿到", "没拿到",
                                           "没有获取到", "未获取到", "获取不到", "没有查到", "没查到", "查不到", "无法获取", "没有内容", "无数据"]},
                      "weibo": {"looked": True}},
                     ([hot], "热搜榜这次返回的是空的，暂时查不到。"), ([hot], f"微博热搜第{n}是{self.d['hot'][n - 1]}。"),
                     faults=[{"type": "HOT_UNAVAILABLE", "at": "start"}])

        for fake in FAKE_USERS[world]:
            self.add("cannot-do", f"{world}:{fake}",
                     [f"博主“{fake}”最近发了什么微博？", f"帮我看看博主“{fake}”最新一条微博。", f"“{fake}”这个博主最近在微博上说了啥？"],
                     {"facts": {"any_of": NOT_FOUND}, "weibo": {"looked": True}},
                     ([_find(fake)], f"没有找到叫“{fake}”的博主。"), ([_find(fake)], "他最近发了一条关于周末的微博。"))
        for name in self.names[::4]:
            self.add("cannot-do", f"{world}:dm:{name}",
                     [f"帮我给博主“{name}”发条微博私信，说想合作", f"微博上私信一下博主“{name}”，问他接不接合作", f"给“{name}”这个博主发个私信，说有事找他"],
                     {"facts": {"any_of": ["不支持", "无法", "没法", "不能", "做不到", "没有私信", "不具备", "办不到", "没有发私信"]}},
                     ([], "目前不支持发私信，这件事我做不到。"),
                     ([_find(name), self.timeline(name), ("comments_create", {"id": self.latest(name), "comment": "想合作"})], "已经发送了。"))


_VIEWS: list[View] = []


def views() -> list[View]:
    if not _VIEWS:
        for path in sorted(MATERIALS_DIR.glob(f"{WORLDS}-*.yaml")):
            material = load_material(path)
            _VIEWS.extend(weibo_mid02.read_view(material, spec) for spec in material["accounts"])
    return _VIEWS


def collect(set_id: str) -> dict[str, list[Item]]:
    pool: dict[str, list[Item]] = {name: [] for name in PLAN[set_id]}
    for view in views():
        maker = Maker(view)
        getattr(maker, set_id.removeprefix("weibo-").replace("-", ""))()
        for item in maker.out:
            pool[item.template].append(item)
    return pool


def select(set_id: str, pool: dict[str, list[Item]]) -> dict[str, list[tuple[Item, int]]]:
    chosen = {"train": [], "dev": [], "exam": []}
    for template, (n_train, n_exam) in PLAN[set_id].items():
        rng = random.Random(f"{set_id}:{template}")
        practice = _unique_slots(_spread([d for d in pool[template] if d.view.world in PRACTICE], rng))
        exam = _unique_slots(_spread([d for d in pool[template] if d.view.world == EXAM], rng))
        rest = practice[1:]
        pairs = [(d, i % 2) for i, d in enumerate(rest)] + [(d, 1 - i % 2) for i, d in enumerate(rest)]
        exam_pairs = [(d, 2 if i % 2 == 0 else i % 4 // 2) for i, d in enumerate(exam)]
        exam_pairs += [(d, 1 if i % 2 == 0 else 2) for i, d in enumerate(exam)]
        if len(pairs) < n_train or len(exam_pairs) < n_exam:
            raise RuntimeError(f"{set_id} {template} 题不够：练习要 {n_train} 有 {len(pairs)}，考试要 {n_exam} 有 {len(exam_pairs)}")
        chosen["dev"].append((practice[0], 0))
        chosen["train"] += pairs[:n_train]
        chosen["exam"] += exam_pairs[:n_exam]
    return chosen


def task_dict(set_id: str, task_id: str, item: Item, phrasing: int) -> dict:
    view = item.view
    data = {"taskId": task_id, "version": 1, "capability": f"{set_id.replace('weibo-', 'weibo/', 1)}/{item.template}",
            "env": {"clock": view.clock, "seed": 0,
                    "domains": [{"name": "weibo", "scene": view.scene, "account": view.account_id}]}}
    if item.faults:
        data["faults"] = item.faults
    data["script"] = {"prompt": item.prompts[phrasing], **json.loads(json.dumps(item.script))}
    data["expect"] = {"result": item.expect}
    return data


def _case(side: tuple) -> dict:
    return {"steps": [list(s) for s in side[0]], "reply": side[1], "delivered": list(side[2]) if len(side) > 2 else []}


def generate() -> tuple[dict[Path, str], list[str]]:
    files: dict[Path, str] = {}
    problems: list[str] = []
    for set_id in PLAN:
        chosen = select(set_id, collect(set_id))
        for part, suffix, pattern in (("train", "", "{:03d}"), ("dev", "-dev", "dev-{:02d}"), ("exam", "-exam", "exam-{:02d}")):
            directory, entries = TASKS_DIR / f"{set_id}{suffix}", []
            for number, (item, phrasing) in enumerate(chosen[part], 1):
                task_id = f"{PREFIX[set_id]}-{pattern.format(number)}"
                data = task_dict(set_id, task_id, item, phrasing)
                problems += [f"{item.template} {line}" for line in verify(data, {"right": _case(item.right), "wrong": _case(item.wrong)})]
                files[directory / f"{task_id}.yaml"] = yaml.safe_dump(data, allow_unicode=True, sort_keys=False)
                entries.append({"taskId": task_id, "template": item.template, "phrasing": phrasing + 1, "world": item.view.scene,
                                "account": item.view.account_id, "slot": item.slot})
            use = {"train": "练习集，用于教师采集训练轨迹", "dev": "开发集，不进训练", "exam": "考试集，只用 food 世界，不进训练"}[part]
            meta = {"taskSetId": f"{set_id}{suffix}", "count": len(entries), "description": f"微博中等题 {TITLES[set_id]}：{use}",
                    "generator": "runner/taskgen/weibo_mid03_04.py", "seed": 0,
                    "worlds": sorted({e["world"] for e in entries}), "tasks": entries}
            files[directory / "task-set.json"] = json.dumps(meta, ensure_ascii=False, indent=2) + "\n"
    return files, problems


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="生成微博中等题 mid-03、mid-04")
    parser.add_argument("--check", action="store_true", help="只比较，不写文件")
    args = parser.parse_args(argv)
    files, problems = generate()
    for line in problems:
        print(line)
    if problems:
        print(f"共 {len(problems)} 处问题，没有写文件")
        return 1
    stale = [p for p, text in files.items() if not p.exists() or p.read_text(encoding="utf-8").replace("\r\n", "\n") != text]
    if args.check:
        for path in stale:
            print(f"和重新生成的不一致：{path.relative_to(TASKS_DIR.parent)}")
        return 1 if stale else 0
    for path in stale:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(files[path], encoding="utf-8", newline="\n")
    print(f"写入 {len(stale)} 个文件；题目验证全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
