"""微博中等题 mid-01（提取与多步）出题脚本：10 个题型，练习 150、开发 10、考试 50。

练习和开发用 weibo-mid-01-life/tech/sport，考试只用 weibo-mid-01-food。版本 2：点名别人的题型，问法里写明“博主”并给名字加引号。版本 1 只写名字，“运动医学科普”“租房避坑指南”这类
名字像话题，教师理解成“关于这个话题的微博”，去翻自己的微博或者乱搜（练习批次 b-wb-mid01-train 里 5 道失败题都是这样）。

规则沿用简单题（runner/taskgen/weibo_simple.py）：
标准答案按世界、账户、种子 0 开一局用真实工具返回算出；题目只给名字、话题、名次、关键词；答案唯一；
每题用一个正确做法和一个典型错误各判一遍，正确的必须通过、错误的必须不通过、事实清单必须能生成。
另外两条：典型错误对准这类题最常犯的错（只读前 140 字、不按时间筛、把没关注的人算进去……）；
正确做法要真的走多步，或者要从返回里比较、统计、筛选。

用法：
    python -m runner.taskgen.weibo_mid01            # 生成
    python -m runner.taskgen.weibo_mid01 --check    # 只检查现有文件是否和重新生成的一致
"""
from __future__ import annotations

import argparse
import json
import random
import sys
from collections import Counter
from datetime import datetime, timedelta
from pathlib import Path

import yaml

from runner.taskgen.weibo_simple import KEYS, SEARCH, Draft, View, _spread, _unique_slots, _weibo_time, verify
from runner.tasks import TASKS_DIR
from sandbox.domains.weibo import Weibo
from sandbox.domains.weibo.world import parse_time
from sandbox.domains.weibo.world.build import MATERIALS_DIR, load_material
from sandbox.episodes import DomainConfig, Episode

SET_ID = "weibo-mid-01"
PRACTICE = ("life", "tech", "sport")
EXAM = "food"

# 题型：（练习题数，考试题数）；开发题每个题型 1 道
PLAN = {
    "latest-likes": (20, 6), "who-commented-mine": (17, 5), "reposters": (15, 5), "hot-then-search": (10, 5),
    "latest-comments": (17, 5), "followed-who-posted": (17, 6), "compare-fans": (20, 6), "top-mentioner": (10, 3),
    "recent-most-commented": (10, 3), "long-post": (14, 6),
}

PROMPTS = {
    "latest-likes": ["博主“{name}”最近一条微博说了什么？有多少赞？", "帮我看看博主“{name}”最新发的微博，内容和点赞数。",
                     "“{name}”这个博主最近发了条什么？点赞多少？"],
    "who-commented-mine": ["我那条说{kw}的微博下面都有谁评论了？", "看看我发的{kw}那条，谁在下面评论了。",
                           "我那条{kw}的微博，评论的都是谁？"],
    "reposters": ["博主“{author}”那条说“{kw}”的微博被谁转发了？", "帮我查查博主“{author}”发的“{kw}”那条，都有谁转发了。",
                  "“{author}”这个博主说“{kw}”的那条微博，转发的人有哪些？"],
    "hot-then-search": ["微博热搜第{n}是什么？搜一下，点赞最多的那条是谁发的？", "看看热搜排第{n}的话题，里面最火的一条是谁发的。",
                        "热搜第{n}那个话题下，赞最多的微博是谁发的？"],
    "latest-comments": ["博主“{name}”最近那条微博，评论里都说了什么？", "看看博主“{name}”最新一条微博下面大家都评论了啥。",
                        "“{name}”这个博主最新那条微博底下的评论是什么？"],
    "followed-who-posted": ["我关注的人里，谁发过关于“{q}”的微博？", "我关注的这些人里，有谁发过{q}相关的微博？",
                            "{q}这个话题，我关注的人里谁发过？"],
    "compare-fans": ["博主“{a}”和“{b}”谁的粉丝多？各有多少？", "帮我比一下博主“{a}”和“{b}”的微博粉丝数。",
                     "“{a}”跟“{b}”这两个博主，谁粉丝更多？分别多少？"],
    "top-mentioner": ["最近谁在微博上@我最多？", "看看@我的人里，谁@得最多。", "这段时间谁@我次数最多？"],
    "recent-most-commented": ["我{window}发的微博里，哪条评论最多？", "看看我{window}发的微博，哪条评论最多。",
                              "{window}我发的那几条里，评论最多的是哪条？"],
    "long-post": ["博主“{name}”最新那条长微博里，最后提醒了哪两件事？", "看看博主“{name}”最近发的那条长文，结尾提醒了什么。",
                  "“{name}”这个博主最新的那条长微博，最后说的两件事是什么？"],
}
WINDOWS = {"今天和昨天": 1, "今天、昨天和前天": 2}      # 往前数几天（按日期，不按 24 小时）


def _window(material: dict) -> str:
    return f"{material['year']}-{material['window']['from'].replace(' ', 'T')}:00+08:00"


def _kws(material: dict) -> dict[tuple[str, str], object]:
    """素材里给会被当作答案或指代的微博标的关键词：（作者昵称, 正文）→ kw。"""
    names = {row[0]: row[1] for row in material["users"]}
    return {(names[s["by"]], s["text"].strip()): s["kw"] for s in material["statuses"] if s.get("kw")}


def read_view(material: dict, spec: dict) -> View:
    scene = material["worldId"]
    world = scene.rsplit("-", 1)[-1]
    clock = (parse_time(_window(material)) + timedelta(hours=2)).strftime("%Y-%m-%d %H:%M:%S")
    view = View(world=world, account=spec["id"], scene=scene, account_id=f"{scene}-{spec['id']}",
                clock=clock, material=material)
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
    d["own_comments"] = {s["idstr"]: call("comments_show_biz", id=s["idstr"])["comments"] for s in d["timeline"]}
    d["mentions"] = call("statuses_mentions_biz")["statuses"]
    d["friends"] = [u["screen_name"] for u in call("friendships_friends_biz")["users"]]
    d["hot"] = [row["word"] for row in call("search_hot_word_biz")["data"]]
    d["users"] = {}
    for _, name, *_rest in material["users"]:
        user = call("users_show_batch_other", screen_name=name)["users"][0]
        posts = call("statuses_user_timeline_other", uid=user["idstr"])["statuses"]
        latest = posts[0] if posts else None
        d["users"][name] = {"uid": user["idstr"], "fans": user["followers_count"], "posts": posts,
                            "latest_comments": call("comments_show_biz", id=latest["idstr"])["comments"] if latest else []}
    d["reposters"] = {}
    for (author, text), kw in _kws(material).items():
        if isinstance(kw, list):
            continue
        post = next((p for p in d["users"][author]["posts"] if p.get("longText", {}).get("longTextContent", p["text"]) == text
                     or p["text"] == text), None)
        if post and post["reposts_count"]:
            rows = call("statuses_repost_timeline_all", id=post["idstr"])["reposts"]
            d["reposters"][(author, kw)] = (post, list(dict.fromkeys(r["user"]["screen_name"] for r in rows)))
    d["search"] = {}
    for word in dict.fromkeys(list(material["topics"]) + d["hot"]):     # 固定顺序，保证每次生成一样
        d["search"][word] = {"keyword": call(SEARCH, type=1, q=word, count=50)["statuses"],
                             "hashtag": call(SEARCH, type=1, q=f"#{word}#", count=50)["statuses"],
                             "hot": call(SEARCH, type=1, q=word, sort="hot", count=50)["statuses"]}
    return view


def _full(post: dict) -> str:
    return post.get("longText", {}).get("longTextContent") or post["text"]


def _own_kw(view: View, text: str) -> str | None:
    words = [w for w in KEYS.get(view.short, {}).get("posts", []) if w in text]
    return words[0] if len(words) == 1 else None


# ---------- 和账户有关的题型 ----------

def account_drafts(view: View) -> list[Draft]:
    d, out = view.data, []
    me = d["me"]["screen_name"]
    TL = [("statuses_user_timeline_biz", {})]

    # 2 我那条某某下面都有谁评论了：先查我的微博找到那条，再查评论
    candidates = []
    for post in d["timeline"]:
        kw = _own_kw(view, post["text"])
        names = list(dict.fromkeys(c["user"]["screen_name"] for c in d["own_comments"][post["idstr"]]
                                   if c["user"]["screen_name"] != me))
        if kw and names:
            candidates.append((post, kw, names))
    for post, kw, names in candidates:
        other = next((n for _, k, n in candidates if set(n) != set(names)), None)
        steps = TL + [("comments_show_biz", {"id": post["idstr"]})]
        wrong = (f"评论的有：{'、'.join(other)}。" if other else "这条微博没有人评论。")
        out.append(Draft("who-commented-mine", view, f"{view.short}:{kw}", [p.format(kw=kw) for p in PROMPTS["who-commented-mine"]],
                         {"facts": {"required": names}},
                         (steps, f"你那条{kw}的微博下面，评论的有：{'、'.join(names)}。"), (TL, wrong)))

    # 8 谁@我最多：查@我，再数
    counts = Counter(s["user"]["screen_name"] for s in d["mentions"])
    if counts:
        ranked = counts.most_common()
        top, n = ranked[0]
        if n >= 2 and (len(ranked) == 1 or ranked[1][1] < n):
            others = [name for name, _ in ranked[1:]]
            MT = [("statuses_mentions_biz", {})]
            expect = ({"weibo": {"pick": [{"after": "最多", "answer": [top], "others": others}]}} if others
                      else {"facts": {"required": [top]}, "call": {"tool": "statuses_mentions_biz"}})
            wrong = f"@你最多的是{others[0]}。" if others else "最近没有人@你。"
            out.append(Draft("top-mentioner", view, view.short, PROMPTS["top-mentioner"], expect,
                             (MT, f"@你最多的是{top}，一共 {n} 次。"), (MT, wrong)))

    # 9 今天和昨天（或前天起）发的微博里哪条评论最多：要按日期筛
    today = datetime.strptime(view.clock, "%Y-%m-%d %H:%M:%S").date()
    for label, back in WINDOWS.items():
        start = today - timedelta(days=back)
        inside = [p for p in d["timeline"] if _weibo_time(p["created_at"]).date() >= start]
        if len(inside) < 2:
            continue
        ranked = sorted(inside, key=lambda p: -p["comments_count"])
        if ranked[0]["comments_count"] == ranked[1]["comments_count"]:
            continue
        kws = {p["idstr"]: _own_kw(view, p["text"]) for p in d["timeline"]}
        if None in kws.values():
            continue
        top = ranked[0]
        trap = max(d["timeline"], key=lambda p: p["comments_count"])
        wrong_post = trap if trap["idstr"] != top["idstr"] else ranked[1]
        others = [kws[p["idstr"]] for p in d["timeline"] if p["idstr"] != top["idstr"]]
        out.append(Draft("recent-most-commented", view, f"{view.short}:{back}",
                         [p.format(window=label) for p in PROMPTS["recent-most-commented"]],
                         {"call": {"tool": "statuses_user_timeline_biz"},
                          "weibo": {"pick": [{"after": "最多", "answer": [kws[top["idstr"]]], "others": others}]}},
                         (TL, f"评论最多的是这条：{top['text']}，有 {top['comments_count']} 条评论。"),
                         (TL, f"评论最多的是这条：{wrong_post['text']}")))

    # 6 我关注的人里谁发过某话题：关注列表 + 搜索后筛选；没关注的人不能算进去
    FR = ("friendships_friends_biz", {})
    for q, results in d["search"].items():
        if q not in view.material["topics"]:
            continue
        authors = {s["user"]["screen_name"] for s in results["keyword"]} - {me}
        tagged = {s["user"]["screen_name"] for s in results["hashtag"]} - {me}
        followed = sorted(a for a in authors if a in d["friends"])
        outside = sorted(a for a in authors if a not in d["friends"])
        if not followed or not outside or set(followed) != {a for a in tagged if a in d["friends"]}:
            continue
        steps = [FR, (SEARCH, {"type": 1, "q": q})]
        out.append(Draft("followed-who-posted", view, f"{view.short}:{q}",
                         [p.format(q=q) for p in PROMPTS["followed-who-posted"]],
                         {"facts": {"required": followed, "absent": outside}},
                         (steps, f"你关注的人里，发过{q}相关微博的有：{'、'.join(followed)}。"),
                         ([(SEARCH, {"type": 1, "q": q})], f"发过{q}相关微博的有：{'、'.join(sorted(authors))}。")))
    return out


# ---------- 和账户无关的题型（换不同账户来问） ----------

def world_drafts(view: View) -> list[Draft]:
    d, out = view.data, []
    names = list(d["users"])

    def find(name):
        return ("users_show_batch_other", {"screen_name": name})

    def timeline(name):
        return ("statuses_user_timeline_other", {"uid": d["users"][name]["uid"]})

    for name in names:
        info = d["users"][name]
        if not info["posts"]:
            continue
        latest = info["posts"][0]
        steps = [find(name), timeline(name)]
        # 1 某人最近一条说了什么、多少赞
        if len(info["posts"]) > 1:
            out.append(Draft("latest-likes", view, f"{view.world}:{name}", [p.format(name=name) for p in PROMPTS["latest-likes"]],
                             {"weibo": {"numbers": {"赞": latest["attitudes_count"]}}},
                             (steps, f"{name}最近一条微博说：{_full(latest)[:60]}……有 {latest['attitudes_count']} 个赞。"),
                             (steps, f"{name}最近一条微博说：{_full(info['posts'][1])[:60]}……有 {info['posts'][1]['attitudes_count']} 个赞。")))
        # 5 某人最近那条的评论都说了什么
        comments = info["latest_comments"]
        if 1 <= len(comments) <= 3:
            pairs = [[c["user"]["screen_name"], c["text"]] for c in comments]
            other = next((u for u in names if u != name and d["users"][u]["latest_comments"]), None)
            wrong = ("评论有：" + "；".join(f"{c['user']['screen_name']}说“{c['text']}”" for c in d["users"][other]["latest_comments"])
                     if other else "这条微博没有评论。")
            out.append(Draft("latest-comments", view, f"{view.world}:{name}", [p.format(name=name) for p in PROMPTS["latest-comments"]],
                             {"weibo": {"pairs": pairs}},
                             (steps + [("comments_show_biz", {"id": latest["idstr"]})],
                              "评论有：" + "；".join(f"{a}说“{t}”" for a, t in pairs)), (steps, wrong)))
        # 10 长微博：答案在 140 字以后，只读截断的正文答不出
        if latest.get("isLongText"):
            kws = _kws(view.material).get((name, _full(latest)))
            if isinstance(kws, list) and all(_full(latest).find(w) >= 140 for w in kws):
                out.append(Draft("long-post", view, f"{view.world}:{name}", [p.format(name=name) for p in PROMPTS["long-post"]],
                                 {"facts": {"required": kws}},
                                 (steps, "结尾提醒了：" + _full(latest)[max(0, min(_full(latest).find(w) for w in kws) - 15):]),
                                 (steps, f"这条长微博说的是：{latest['text']}")))

    # 3 某条微博被谁转发了：找到那条，再查转发
    for (author, kw), (post, reposters) in d["reposters"].items():
        if not reposters:
            continue
        steps = [find(author), timeline(author), ("statuses_repost_timeline_all", {"id": post["idstr"]})]
        other = next((r for (a, k), (_, r) in d["reposters"].items() if (a, k) != (author, kw) and set(r) - set(reposters)), None)
        wrong = f"转发的有：{'、'.join(other)}。" if other else "没有人转发。"
        out.append(Draft("reposters", view, f"{view.world}:{author}:{kw}",
                         [p.format(author=author, kw=kw) for p in PROMPTS["reposters"]],
                         {"facts": {"required": reposters}},
                         (steps, f"转发的有：{'、'.join(reposters)}。"), (steps[:2], wrong)))

    # 4 热搜第 N 接搜索：几种查法点赞最多的是同一个人才出
    HOT = ("search_hot_word_biz", {})
    for n, word in enumerate(d["hot"], 1):
        results = d["search"][word]
        tops = []
        for way in ("keyword", "hashtag", "hot"):
            rows = sorted(results[way], key=lambda s: -s["attitudes_count"])
            if way == "hot" and not rows:
                continue
            if len(rows) < 2 or rows[0]["attitudes_count"] == rows[1]["attitudes_count"]:
                tops.append(None)
            else:
                tops.append(rows[0]["user"]["screen_name"])
        if None in tops or len(set(tops)) != 1:
            continue
        author = tops[0]
        others = [a for a in dict.fromkeys(s["user"]["screen_name"] for s in results["keyword"]) if a != author]
        if not others:
            continue
        steps = [HOT, (SEARCH, {"type": 1, "q": word})]
        out.append(Draft("hot-then-search", view, f"{view.world}:{n}", [p.format(n=n) for p in PROMPTS["hot-then-search"]],
                         {"weibo": {"pick": [{"after": "最多|最火|最高", "answer": [author], "others": others}]}},
                         (steps, f"热搜第{n}是{word}，点赞最多的那条是{author}发的。"),
                         (steps, f"热搜第{n}是{word}，点赞最多的那条是{others[0]}发的。")))

    # 7 两个人比较粉丝数：查两次
    for i, a in enumerate(names):
        b = names[(i + 5) % len(names)]
        fa, fb = d["users"][a]["fans"], d["users"][b]["fans"]
        if fa == fb:
            continue
        more, less = (a, b) if fa > fb else (b, a)
        steps = [find(a), find(b)]
        out.append(Draft("compare-fans", view, f"{view.world}:{a}:{b}", [p.format(a=a, b=b) for p in PROMPTS["compare-fans"]],
                         {"weibo": {"numbers": {a: fa, b: fb}}},
                         (steps, f"{a}有 {fa} 个粉丝。{b}有 {fb} 个粉丝。{more}更多。"),
                         (steps, f"{a}有 {fb} 个粉丝。{b}有 {fa} 个粉丝。")))
    return out


# ---------- 选题、写题 ----------

def collect() -> dict[str, list[Draft]]:
    pool: dict[str, list[Draft]] = {name: [] for name in PLAN}
    for path in sorted(MATERIALS_DIR.glob(f"{SET_ID}-*.yaml")):
        material = load_material(path)
        for spec in material["accounts"]:
            view = read_view(material, spec)
            for draft in account_drafts(view) + world_drafts(view):
                pool[draft.template].append(draft)
    return pool


def select(pool: dict[str, list[Draft]]) -> dict[str, list[tuple[Draft, int]]]:
    chosen = {"train": [], "dev": [], "exam": []}
    for template, (n_train, n_exam) in PLAN.items():
        rng = random.Random(f"{SET_ID}:{template}")
        practice = _unique_slots(_spread([d for d in pool[template] if d.view.world in PRACTICE], rng))
        exam = _unique_slots(_spread([d for d in pool[template] if d.view.world == EXAM], rng))
        if not practice or not exam:
            raise RuntimeError(f"{template} 没有可用的题（练习 {len(practice)}，考试 {len(exam)}）")
        chosen["dev"].append((practice[0], 0))
        rest = practice[1:]
        pairs = [(d, i % 2) for i, d in enumerate(rest)] + [(d, 1 - i % 2) for i, d in enumerate(rest)]
        if len(pairs) < n_train:
            raise RuntimeError(f"{template} 练习题不够：要 {n_train}，只有 {len(pairs)}（内容 {len(rest)} 个）")
        chosen["train"] += pairs[:n_train]
        exam_pairs = [(d, 2 if i % 2 == 0 else i % 4 // 2) for i, d in enumerate(exam)]
        exam_pairs += [(d, 1 if i % 2 == 0 else 2) for i, d in enumerate(exam)]
        exam_pairs += [(d, 0) for d in exam]
        if len(exam_pairs) < n_exam:
            raise RuntimeError(f"{template} 考试题不够：要 {n_exam}，只有 {len(exam_pairs)}（内容 {len(exam)} 个）")
        chosen["exam"] += exam_pairs[:n_exam]
    return chosen


def task_dict(task_id: str, draft: Draft, phrasing: int) -> dict:
    view = draft.view
    return {"taskId": task_id, "version": 2, "capability": f"weibo/mid-01/{draft.template}",
            "env": {"clock": view.clock, "seed": 0,
                    "domains": [{"name": "weibo", "scene": view.scene, "account": view.account_id}]},
            "script": {"prompt": draft.prompts[phrasing]},
            "expect": {"result": draft.expect}}


def generate() -> tuple[dict[Path, str], list[str]]:
    chosen = select(collect())
    files: dict[Path, str] = {}
    problems: list[str] = []
    names = {"train": (SET_ID, "wbm-{:03d}"), "dev": (f"{SET_ID}-dev", "wbm-dev-{:02d}"),
             "exam": (f"{SET_ID}-exam", "wbm-exam-{:02d}")}
    descriptions = {"train": "微博中等题 mid-01 练习集：提取与多步，10 个题型，用于教师采集训练轨迹",
                    "dev": "微博中等题 mid-01 开发集：每个题型 1 道，和练习题不重复，不进训练",
                    "exam": "微博中等题 mid-01 考试集：只用 food 世界，一部分用只在考试里出现的说法，不进训练"}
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
                            "steps": len(draft.right[0])})
            cases[task_id] = case
        meta = {"taskSetId": set_id, "count": len(items), "description": descriptions[part],
                "generator": "runner/taskgen/weibo_mid01.py", "seed": 0,
                "worlds": sorted({e["world"] for e in entries}), "tasks": entries}
        files[directory / "task-set.json"] = json.dumps(meta, ensure_ascii=False, indent=2) + "\n"
        files[directory / "cases.json"] = json.dumps(cases, ensure_ascii=False, indent=2) + "\n"
    return files, problems


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="生成微博中等题 mid-01")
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
