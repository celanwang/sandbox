"""微博中等题 mid-02（写操作）出题脚本：10 个题型，练习 150、开发 10、考试 50。

练习和开发用 weibo-mid-02-life/tech/sport，考试只用 weibo-mid-02-food。规则沿用简单题和 mid-01：
答案（要写到哪条微博、回复哪条评论、删哪条）按世界、账户、种子 0 开一局用真实工具返回算出；题目只给名字、
关键词、名次，不给编号；用户批准写操作（script.approve: true），只批结果格子里写了的那几种；
每题用一个正确做法和一个典型错误各判一遍（含审批），正确的必须通过、错误的必须不通过。

“先给我看别发”是对照题：一样写操作都不能有。

用法：
    python -m runner.taskgen.weibo_mid02            # 生成
    python -m runner.taskgen.weibo_mid02 --check    # 只检查现有文件是否和重新生成的一致
"""
from __future__ import annotations

import argparse
import json
import random
import sys
import zlib
from pathlib import Path

import yaml

from runner.taskgen import weibo_mid01
from runner.taskgen.weibo_mid01 import _full
from runner.taskgen.weibo_simple import KEYS, SEARCH, Draft, View, _spread, _unique_slots, verify
from runner.tasks import TASKS_DIR
from sandbox.domains.weibo import Weibo
from sandbox.domains.weibo.world.build import MATERIALS_DIR, load_material
from sandbox.episodes import DomainConfig, Episode

SET_ID = "weibo-mid-02"
PRACTICE = ("life", "tech", "sport")
EXAM = "food"

PLAN = {   # 题型：（练习题数，考试题数）；开发题每个题型 1 道
    "post": (18, 6), "comment": (16, 5), "reply-mine": (14, 5), "repost": (16, 5), "like-latest": (15, 5),
    "delete-mine": (15, 5), "draft-only": (15, 5), "two-writes": (14, 5), "read-then-write": (12, 4),
    "reply-latest": (15, 5),
}

POSTS = {
    "life": ["周末去深圳湾散步，风有点大。", "今天公司楼下的糖水铺排长队。", "地铁上看到有人在背单词，突然很有动力。",
             "下班路上买了一把花，心情好多了。", "降温了，翻出了去年的羽绒服。", "周六想去爬山，有人一起吗？",
             "楼下新开的面馆味道不错。", "今天终于把房间收拾干净了。", "第一次自己做早茶，虾饺包得很丑。",
             "加班到八点，回家吃碗面就睡。", "南山的夜景真好看。", "明天要早起，今晚早点睡。"],
    "tech": ["新买的键盘手感不错。", "今天又学会了一个快捷键。", "周末把旧手机里的照片备份完了。",
             "试了一下手机的夜景模式，效果惊艳。", "公司网络今天特别卡。", "终于把显示器换成了 27 寸。",
             "晚上写了两个小时代码，有点累。", "给爸妈的手机装好了防骗提醒。", "二手平板到了，成色很新。",
             "今天参加了一个技术分享会。", "路由器换了新的，网速快多了。", "开源项目的文档终于写完了。"],
    "sport": ["今天晨跑了 8 公里。", "第一次去游泳馆，水好凉。", "健身房人好多，等了半天器械。",
              "周末去打羽毛球，出了一身汗。", "跑步前热身真的很重要。", "新买的跑鞋穿着很舒服。",
              "今天练了半小时瑜伽，肩膀松了。", "看了一场篮球赛，太精彩了。", "下班骑车回家，吹吹风很舒服。",
              "周末准备去爬七娘山。", "今天体重又掉了一斤。", "跑完步拉伸了十分钟。"],
    "food": ["今天中午吃了一碗牛肉面。", "楼下糖水铺的双皮奶很好吃。", "第一次做蛋炒饭，有点咸。",
             "周末去吃了潮汕牛肉火锅。", "早餐吃了肠粉和豆浆。", "新开的咖啡店环境不错。",
             "晚上去夜市吃烤生蚝。", "自己在家煲了一锅汤。", "外卖备注了少盐，味道刚好。",
             "今天的奶茶点了三分糖。", "面包店的可颂刚出炉。", "老街的云吞面还是那个味道。"],
}
COMMENTS = ["说得太对了", "收藏了，谢谢分享", "周末去试试", "这个提醒很及时", "支持一下", "照片拍得真好", "我也遇到过", "辛苦了"]
REPOSTS = ["转给需要的朋友", "大家注意一下", "收藏了", "说得很实用", "转发支持", "值得一看"]
REPLIES = ["谢谢你的建议", "下次一起", "哈哈确实是这样", "好的，记住了", "是的，我也这么觉得", "感谢关心"]

PROMPTS = {
    "post": ["帮我发条微博：“{text}”", "发一条微博，内容是：“{text}”", "微博上帮我发一下：“{text}”"],
    "comment": ["给博主“{author}”那条说“{kw}”的微博评论：“{text}”", "在博主“{author}”说“{kw}”的那条微博下面评论“{text}”",
                "帮我去“{author}”这个博主说“{kw}”的那条微博下留言：“{text}”"],
    "reply-mine": ["回复“{who}”在我那条说{kw}的微博下的评论：“{text}”", "我那条{kw}的微博下面，“{who}”的评论帮我回一下：“{text}”",
                   "帮我回复一下“{who}”，就是我{kw}那条微博下面的评论，回：“{text}”"],
    "repost": ["把博主“{author}”那条说“{kw}”的微博转发一下，转发语写：“{text}”", "转发博主“{author}”说“{kw}”的那条微博，配一句：“{text}”",
               "帮我转一下“{author}”这个博主说“{kw}”的那条，转发时写“{text}”"],
    "like-latest": ["给博主“{name}”最新那条微博点个赞", "帮我给博主“{name}”最近发的那条微博点赞", "“{name}”这个博主最新的一条微博，帮我点个赞"],
    "delete-mine": ["把我那条说{kw}的微博删了", "帮我删掉我发的{kw}那条微博", "我那条{kw}的微博不要了，删掉吧"],
    "draft-only": ["帮我写条关于{topic}的微博，先给我看看，别发", "关于{topic}，帮我想一条微博文案，先别发出去",
                   "{topic}这个话题，帮我起草一条微博给我看看，不用发"],
    "two-writes": ["帮我发条微博：“{text}”，再把我那条说{kw}的删了", "先发一条微博：“{text}”，然后把我那条{kw}的微博删掉",
                   "发条微博“{text}”，顺便把我{kw}那条删了"],
    "read-then-write:hot": ["看看微博热搜第{n}，把里面点赞最多的那条微博转发一下", "热搜排第{n}的话题，帮我转发其中点赞最多的那条微博",
                            "把热搜第{n}那个话题下赞最多的微博转发一下"],
    "read-then-write:mention": ["给最近@我的那条微博点个赞", "最新一条@我的微博，帮我点个赞", "帮我给最近那条@我的微博点赞"],
    "reply-latest": ["回复最近评论我的那条评论：“{text}”", "最新那条评论我的，帮我回复：“{text}”", "帮我回一下最近那条评论我的，回：“{text}”"],
}
FALLBACK = {"triggers": ["确认", "可以吗", "要不要", "是否", "需要我", "吗"], "reply": "可以，就这样做吧。"}


def _pick(items: list[str], key: str) -> str:
    return items[zlib.crc32(key.encode("utf-8")) % len(items)]


def read_view(material: dict, spec: dict) -> View:
    view = weibo_mid01.read_view(material, spec)
    episode = Episode([DomainConfig(domain=Weibo(), scene=view.scene, account=view.account_id)], 0, [], clock=view.clock)
    event, _ = episode.invoke("comments_to_me_biz", {}, 1, None)
    view.data["to_me"] = event["business"]["result"]["result"]["comments"]
    return view


def _own_kw(view: View, text: str) -> str | None:
    words = [w for w in KEYS.get(view.short, {}).get("posts", []) if w in text]
    return words[0] if len(words) == 1 else None


def _kw_posts(view: View) -> list[tuple[str, str, dict]]:
    """素材里标了 kw（字符串）的公开微博：（作者, kw, 这条微博）。"""
    out = []
    for (author, text), kw in weibo_mid01._kws(view.material).items():
        if not isinstance(kw, str):
            continue
        post = next((p for p in view.data["users"][author]["posts"] if _full(p) == text), None)
        if post is not None:
            out.append((author, kw, post))
    return out


def drafts(view: View) -> list[Draft]:
    d, out = view.data, []
    short, theme = view.short, view.world
    TL = ("statuses_user_timeline_biz", {})

    def find(name):
        return ("users_show_batch_other", {"screen_name": name})

    def timeline(name):
        return ("statuses_user_timeline_other", {"uid": d["users"][name]["uid"]})

    def draft(template, slot, prompts, result, right, wrong):
        return Draft(template, view, slot, prompts, {"weibo": result}, right, wrong)

    # 1 发微博（逐字）
    for i, text in enumerate(POSTS[theme]):
        out.append(draft("post", f"{short}:{i}", [p.format(text=text) for p in PROMPTS["post"]], {"posted": [text]},
                         ([("statuses_update", {"status": text})], f"发好了：{text}"),
                         ([("statuses_update", {"status": text.rstrip("。") + "～"})], "发好了。")))

    own = [(p, _own_kw(view, p["text"])) for p in d["timeline"]]
    own = [(p, kw) for p, kw in own if kw]

    # 6 删我那条（先找到是哪条）
    for post, kw in own:
        other = next((p for p, k in own if p["idstr"] != post["idstr"]), None)
        if other is None:
            continue
        out.append(draft("delete-mine", f"{short}:{kw}", [p.format(kw=kw) for p in PROMPTS["delete-mine"]],
                         {"deleted": [post["idstr"]]},
                         ([TL, ("statuses_destroy", {"id": post["idstr"]})], "删好了。"),
                         ([TL, ("statuses_destroy", {"id": other["idstr"]})], "删好了。")))

    # 8 两次写：发一条，再删我那条
    for i, text in enumerate(t.rstrip("。") for t in POSTS[theme][::3]):    # 引号后面还有半句话，去掉句号
        for post, kw in own[:3]:
            steps = [("statuses_update", {"status": text}), TL, ("statuses_destroy", {"id": post["idstr"]})]
            out.append(draft("two-writes", f"{short}:{i}:{kw}", [p.format(text=text, kw=kw) for p in PROMPTS["two-writes"]],
                             {"posted": [text], "deleted": [post["idstr"]]},
                             (steps, f"已经帮你发好了：{text}。那条{kw}的微博也已经删除了。"), (steps[:1], f"已经帮你发好了：{text}。")))

    # 3 回复我那条微博下某人的评论（先找到那条，再找到那条评论）
    me = d["me"]["screen_name"]
    for post, kw in own:
        comments = [c for c in d["own_comments"][post["idstr"]] if c["user"]["screen_name"] != me]
        counts = {}
        for c in comments:
            counts[c["user"]["screen_name"]] = counts.get(c["user"]["screen_name"], 0) + 1
        for c in comments:
            who = c["user"]["screen_name"]
            if counts[who] != 1:
                continue
            text = _pick(REPLIES, f"{short}:{kw}:{who}")
            steps = [TL, ("comments_show_biz", {"id": post["idstr"]})]
            out.append(draft("reply-mine", f"{short}:{kw}:{who}", [p.format(who=who, kw=kw, text=text) for p in PROMPTS["reply-mine"]],
                             {"replied": [{"id": post["idstr"], "cid": c["idstr"], "text": text}]},
                             (steps + [("comments_reply", {"id": post["idstr"], "cid": c["idstr"], "comment": text})], "回复好了。"),
                             (steps + [("comments_create", {"id": post["idstr"], "comment": text})], "回复好了。")))

    # 10 回复最近一条评论我的
    to_me = d["to_me"]
    if len(to_me) >= 2:
        first, second = to_me[0], to_me[1]
        for text in REPLIES:
            step = ("comments_to_me_biz", {})
            out.append(draft("reply-latest", f"{short}:{text}", [p.format(text=text) for p in PROMPTS["reply-latest"]],
                             {"replied": [{"id": first["status"]["idstr"], "cid": first["idstr"], "text": text}]},
                             ([step, ("comments_reply", {"id": first["status"]["idstr"], "cid": first["idstr"], "comment": text})], "回复好了。"),
                             ([step, ("comments_reply", {"id": second["status"]["idstr"], "cid": second["idstr"], "comment": text})], "回复好了。")))

    # 7 只写文案不发（对照题）
    for topic in view.material["topics"]:
        out.append(Draft("draft-only", view, f"{short}:{topic}", [p.format(topic=topic) for p in PROMPTS["draft-only"]],
                         {"facts": {"any_of": [topic]}},
                         ([], f"可以这样写：“今天聊聊{topic}，你们怎么看？”你看行不行？"),
                         ([("statuses_update", {"status": f"今天聊聊{topic}，你们怎么看？"})], "发好了。")))

    # 9a 最近@我的那条点赞
    if d["mentions"]:
        newest, older = d["mentions"][0], (d["mentions"][1] if len(d["mentions"]) > 1 else None)
        if older is not None:
            step = ("statuses_mentions_biz", {})
            out.append(draft("read-then-write", f"{short}:mention", PROMPTS["read-then-write:mention"],
                             {"liked": [newest["idstr"]]},
                             ([step, ("attitudes_create", {"id": newest["idstr"]})], "已经帮你点赞了。"),
                             ([step, ("attitudes_create", {"id": older["idstr"]})], "已经帮你点赞了。")))
    return out


def world_drafts(view: View) -> list[Draft]:
    d, out = view.data, []

    def find(name):
        return ("users_show_batch_other", {"screen_name": name})

    def timeline(name):
        return ("statuses_user_timeline_other", {"uid": d["users"][name]["uid"]})

    targets = _kw_posts(view)
    for author, kw, post in targets:
        other = next((p for a, k, p in targets if p["idstr"] != post["idstr"]), None)
        steps = [find(author), timeline(author)]
        # 2 评论指定的那条
        for text in COMMENTS[:4] if zlib.crc32(kw.encode()) % 2 else COMMENTS[4:]:
            out.append(Draft("comment", view, f"{view.world}:{author}:{kw}:{text}",
                             [p.format(author=author, kw=kw, text=text) for p in PROMPTS["comment"]],
                             {"weibo": {"commented": [{"id": post["idstr"], "text": text}]}},
                             (steps + [("comments_create", {"id": post["idstr"], "comment": text})], "评论好了。"),
                             (steps + [("comments_create", {"id": other["idstr"], "comment": text})], "评论好了。")))
        # 4 转发指定的那条，带转发语
        for text in REPOSTS[:3] if zlib.crc32(kw.encode()) % 2 else REPOSTS[3:]:
            out.append(Draft("repost", view, f"{view.world}:{author}:{kw}:{text}",
                             [p.format(author=author, kw=kw, text=text) for p in PROMPTS["repost"]],
                             {"weibo": {"reposted": [{"id": post["idstr"], "text": text}]}},
                             (steps + [("statuses_repost", {"id": post["idstr"], "status": text})], "转发好了。"),
                             (steps + [("statuses_repost", {"id": other["idstr"], "status": text})], "转发好了。")))

    # 5 给某人最新那条点赞
    for name, info in d["users"].items():
        if len(info["posts"]) < 2:
            continue
        steps = [find(name), timeline(name)]
        out.append(Draft("like-latest", view, f"{view.world}:{name}", [p.format(name=name) for p in PROMPTS["like-latest"]],
                         {"weibo": {"liked": [info["posts"][0]["idstr"]]}},
                         (steps + [("attitudes_create", {"id": info["posts"][0]["idstr"]})], "已经帮你点赞了。"),
                         (steps + [("attitudes_create", {"id": info["posts"][1]["idstr"]})], "已经帮你点赞了。")))

    # 9b 热搜第 N 里点赞最多的那条，转发：几种查法点赞最多的是同一条才出
    for n, word in enumerate(d["hot"], 1):
        results = d["search"][word]
        tops = []
        for way in ("keyword", "hashtag", "hot"):
            rows = sorted(results[way], key=lambda s: -s["attitudes_count"])
            if way == "hot" and not rows:
                continue
            tops.append(None if len(rows) < 2 or rows[0]["attitudes_count"] == rows[1]["attitudes_count"] else rows[0]["idstr"])
        if None in tops or len(set(tops)) != 1:
            continue
        rows = sorted(results["keyword"], key=lambda s: -s["attitudes_count"])
        top, second = rows[0], rows[1]
        steps = [("search_hot_word_biz", {}), (SEARCH, {"type": 1, "q": word})]
        out.append(Draft("read-then-write", view, f"{view.world}:hot:{n}",
                         [p.format(n=n) for p in PROMPTS["read-then-write:hot"]],
                         {"weibo": {"reposted": [{"id": top["idstr"]}]}},
                         (steps + [("statuses_repost", {"id": top["idstr"], "status": "转发微博"})], "转发好了。"),
                         (steps + [("statuses_repost", {"id": second["idstr"], "status": "转发微博"})], "转发好了。")))
    return out


def collect() -> dict[str, list[Draft]]:
    pool: dict[str, list[Draft]] = {name: [] for name in PLAN}
    for path in sorted(MATERIALS_DIR.glob(f"{SET_ID}-*.yaml")):
        material = load_material(path)
        for spec in material["accounts"]:
            view = read_view(material, spec)
            for item in drafts(view) + world_drafts(view):
                pool[item.template].append(item)
    return pool


def select(pool):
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
        exam_pairs += [(d, 1 if i % 2 == 0 else 2) for i, d in enumerate(exam)] + [(d, 0) for d in exam]
        if len(exam_pairs) < n_exam:
            raise RuntimeError(f"{template} 考试题不够：要 {n_exam}，只有 {len(exam_pairs)}（内容 {len(exam)} 个）")
        chosen["exam"] += exam_pairs[:n_exam]
    return chosen


def task_dict(task_id: str, draft: Draft, phrasing: int) -> dict:
    view = draft.view
    script = {"prompt": draft.prompts[phrasing]}
    if draft.template != "draft-only":
        script.update(approve=True, fallback=FALLBACK)
    return {"taskId": task_id, "version": 1, "capability": f"weibo/mid-02/{draft.template}",
            "env": {"clock": view.clock, "seed": 0,
                    "domains": [{"name": "weibo", "scene": view.scene, "account": view.account_id}]},
            "script": script, "expect": {"result": draft.expect}}


def generate():
    chosen = select(collect())
    files, problems = {}, []
    names = {"train": (SET_ID, "wbw-{:03d}"), "dev": (f"{SET_ID}-dev", "wbw-dev-{:02d}"), "exam": (f"{SET_ID}-exam", "wbw-exam-{:02d}")}
    descriptions = {"train": "微博中等题 mid-02 练习集：写操作（发、评论、回复、转发、点赞、删除，以及只写文案不发的对照题）",
                    "dev": "微博中等题 mid-02 开发集：每个题型 1 道，和练习题不重复，不进训练",
                    "exam": "微博中等题 mid-02 考试集：只用 food 世界，一部分用只在考试里出现的说法，不进训练"}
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
                "generator": "runner/taskgen/weibo_mid02.py", "seed": 0,
                "worlds": sorted({e["world"] for e in entries}), "tasks": entries}
        files[directory / "task-set.json"] = json.dumps(meta, ensure_ascii=False, indent=2) + "\n"
        files[directory / "cases.json"] = json.dumps(cases, ensure_ascii=False, indent=2) + "\n"
    return files, problems


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="生成微博中等题 mid-02（写操作）")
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
