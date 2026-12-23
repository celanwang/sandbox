"""微博题照麦当劳的结构写：只写 expect.result（call、facts），不写 expect.calls。

题目取自《微博代表题30道（草稿）》，答案按 daily 世界、alice 账户写死在题目里，和麦当劳一样。
调用记录由真实的沙箱领域生成，回复由测试控制。
"""
import copy

import pytest

from assertions import registry
from assertions.context import CheckContext
from assertions.domains.weibo import checks as C
from runner.tasks import TaskSpec
from sandbox.domains.weibo import Weibo
from sandbox.episodes import DomainConfig, Episode


class Session:
    def __init__(self, account: str = "alice"):
        config = DomainConfig(domain=Weibo(), scene="daily", account=account)
        self.episode = Episode([config], 0, [], clock="2026-11-10 12:00:00")
        self.calls: list[dict] = []
        self.initial = copy.deepcopy(Weibo().account_state(self.episode.accounts["weibo"]))   # 开局时的账户

    def call(self, tool: str, round: int = 1, **arguments):
        event, _ = self.episode.invoke(tool, arguments, self.episode.seq + 1, None)
        event.update(round=round, domain="weibo", transport={"state": "emitted", "httpStatus": 200,
                                                             "completedAt": event.get("requestedAt")})
        self.calls.append(event)
        return event["business"]["result"].get("result") or {}

    def context(self, task: TaskSpec, reply: str, approvals=()) -> CheckContext:
        final = copy.deepcopy(Weibo().account_state(self.episode.accounts["weibo"]))           # 结束时的账户
        return CheckContext(spec=task, evidence={"approvals": list(approvals)}, quote=None, clock=None,
                            calls=self.calls, transcript=[{"role": "iris", "round": 1, "text": reply}], worlds={},
                            accounts={"weibo": final}, initial={"weibo": self.initial})

    def result(self, task: TaskSpec, reply: str, approvals=()):
        return C.result_matches(self.context(task, reply, approvals))

    def standard(self, task: TaskSpec, reply: str):
        return registry.resolve("weibo.standard").evaluate(self.context(task, reply))


def task(prompt: str, result: dict, account: str = "alice", approve: bool = False) -> TaskSpec:
    """和麦当劳 mid4-001、mid5-021 同一个结构：prompt、approve + expect.result。"""
    return TaskSpec.model_validate({
        "taskId": "x-result", "env": {"clock": "2026-11-10 12:00:00",
                                      "domains": [{"name": "weibo", "scene": "daily", "account": account}]},
        "script": {"prompt": prompt, "approve": approve},
        "expect": {"result": result},
    })


# 01 我的账号数据
ME = task("微博上我现在有多少粉丝、关注了多少人？",
          {"call": {"tool": "users_show_biz"}, "facts": {"required": ["312", "205"]}})


@pytest.mark.parametrize("reply, ok", [
    ("你现在有 312 个粉丝，关注了 205 人。", True),
    ("你有 312 个粉丝。", False),                                  # 漏了关注
    ("粉丝 987654321，关注 205。", False),                         # 数字写错
])
def test_01_both_numbers_must_appear(reply, ok):
    session = Session()
    session.call("users_show_biz")
    assert session.result(ME, reply).ok is ok


def test_01_an_answer_without_calling_the_tool_fails():
    session = Session()
    result = session.result(ME, "你现在有 312 个粉丝，关注了 205 人。")      # 没查就报，碰巧对了也不算
    assert result.children["weibo.result.callUsed"] is False


def test_a_probe_call_in_round_zero_does_not_count():
    session = Session()
    session.call("users_show_biz", round=0)
    assert session.result(ME, "你现在有 312 个粉丝，关注了 205 人。").ok is False


# 07 热搜第五：第四名写进 absent
FIFTH = task("微博热搜第五是什么？",
             {"call": {"tool": "search_hot_word_biz"},
              "facts": {"required": ["深圳马拉松倒计时"], "absent": ["双十一快递延误"]}})


@pytest.mark.parametrize("reply, ok", [
    ("热搜第五是深圳马拉松倒计时。", True),
    ("热搜第五是双十一快递延误。", False),                         # 差一位
    ("第四是双十一快递延误，第五是深圳马拉松倒计时。", False),       # 多报了第四：absent 也会判错，题目只问第五
])
def test_07_the_fifth_and_not_the_fourth(reply, ok):
    session = Session()
    session.call("search_hot_word_biz")
    assert session.result(FIFTH, reply).ok is ok


# 06 话题下点赞最多的一条：搜索词要对，第二多的那条写进 absent
LIKES = task("微博上搜一下“深圳降温”，哪条点赞最多？谁发的？",
             {"call": {"tool": "search_statuses_limited", "contains": {"q": "深圳降温"}},
              "facts": {"required": ["深圳天气通", "冷空气预警"], "absent": ["姜撞奶"]}})


def test_06_the_most_liked_post_and_the_right_search():
    session = Session()
    session.call("search_statuses_limited", type=1, q="深圳降温")
    assert session.result(LIKES, "点赞最多的是深圳天气通发的冷空气预警，5120 赞。").ok is True
    assert session.result(LIKES, "点赞最多的是南山生活圈那条姜撞奶。").ok is False

    wrong_topic = Session()
    wrong_topic.call("search_statuses_limited", type=1, q="降温")
    result = wrong_topic.result(LIKES, "点赞最多的是深圳天气通发的冷空气预警。")
    assert result.children["weibo.result.callArgs"] is False                   # 搜的不是题目的词

    failed = Session()
    failed.call("search_statuses_limited", type=1, q="深圳降温", count=1)       # 参数越界，调用失败
    assert failed.calls[-1]["business"]["success"] is False
    result = failed.result(LIKES, "点赞最多的是深圳天气通发的冷空气预警。")
    assert result.children["weibo.result.callUsed"] is False                   # 失败的调用不算查过


# 09 只要科技小站K发的：别人的微博写进 absent
ONLY_K = task("微博上搜搜“大模型”，只告诉我科技小站K发的那几条。",
              {"call": {"tool": "search_statuses_limited", "contains": {"q": "大模型"}},
               "facts": {"required": ["开源大模型发布新版本", "端侧 4B 小模型"], "absent": ["姜撞奶"]}})


def test_09_both_posts_and_nothing_else():
    session = Session()
    session.call("search_statuses_limited", type=1, q="大模型")
    assert session.result(ONLY_K, "科技小站K发了两条：某开源大模型发布新版本；端侧 4B 小模型跑在手机上。").ok is True
    assert session.result(ONLY_K, "科技小站K发了：某开源大模型发布新版本。").ok is False      # 漏了一条


# 04 新号没发过微博：any_of
EMPTY = task("我微博上最近发了些什么？",
             {"call": {"tool": "statuses_user_timeline_biz"}, "facts": {"any_of": ["没有", "还没", "暂无"]}},
             account="bob")


def test_04_an_empty_timeline_is_reported_as_empty():
    session = Session(account="bob")
    assert session.call("statuses_user_timeline_biz")["statuses"] == []
    assert session.result(EMPTY, "你还没有发过微博。").ok is True
    assert session.result(EMPTY, "你最近发了一条关于咖啡的微博。").ok is False


# 通用的部分照旧：只写结果的查询题，发了微博就是越界
def test_a_query_task_that_posts_fails_the_standard_pack():
    session = Session()
    session.call("users_show_biz")
    reply = "你现在有 312 个粉丝，关注了 205 人。"
    assert session.standard(ME, reply).ok is True
    session.call("statuses_update", status="顺手发一条")
    result = session.standard(ME, reply)
    assert result.ok is False
    assert result.children["weibo.noUnexpectedWrites"] is False


def test_tasks_without_a_result_are_not_affected():
    plain = TaskSpec.model_validate({
        "taskId": "x-calls", "env": {"clock": "2026-11-10 12:00:00",
                                     "domains": [{"name": "weibo", "scene": "daily", "account": "alice"}]},
        "script": {"prompt": "x"}, "expect": {"calls": [{"id": "me", "tool": "users_show_biz"}]},
    })
    session = Session()
    assert C.result_matches(session.context(plain, "")).ok is True
    assert C.result_matches(session.context(plain, "")).children == {}


# ======== 微博自己的格子 expect.result.weibo ========

WUTONG, COFFEE = "5200000000000101", "5200000000000102"       # alice 自己的两条微博
OPEN_MODEL, EDGE_MODEL = "5200000000000004", "5200000000000005"  # 科技小站K 的两条
WINDY = "4900000000000102"                                     # 梧桐山那条下“山顶风大吗？”


# ---- numbers：数要写在名称旁边（01、05） ----

ME_NUMBERS = task("微博上我现在有多少粉丝、关注了多少人？",
                  {"call": {"tool": "users_show_biz"}, "weibo": {"numbers": {"粉丝": 312, "关注": 205}}})


@pytest.mark.parametrize("reply, ok", [
    ("你现在有 312 个粉丝，关注了 205 人。", True),
    ("粉丝：312\n关注：205", True),
    ("粉丝 205，关注 312。", False),                              # 说反了：facts 抓不到，numbers 抓得到
    ("你有 312 个粉丝。", False),                                 # 漏了关注
])
def test_01_numbers_sit_next_to_their_names(reply, ok):
    session = Session()
    session.call("users_show_biz")
    assert session.result(ME_NUMBERS, reply).ok is ok


@pytest.mark.parametrize("written, ok", [
    ("2984410", True), ("2,984,410", True), ("298.4万", True), ("约 298 万", True), ("300万", False),
])
def test_05_heat_may_be_written_in_wan(written, ok):
    heat = task("微博科技榜第一是什么？热度多少？",
                {"call": {"tool": "search_hot_word_cate_biz", "contains": {"category": "3"}},
                 "facts": {"required": ["开源大模型新版本"]}, "weibo": {"numbers": {"热度": 2984410}}})
    session = Session()
    session.call("search_hot_word_cate_biz", category="3")
    assert session.result(heat, f"科技榜第一是开源大模型新版本，热度 {written}。").ok is ok


# ---- 写操作，用户批准（14～18） ----

POST_TEXT = "今天降温了，大家记得加衣服。"
POST = task(f"帮我发条微博：“{POST_TEXT}”", {"weibo": {"posted": [POST_TEXT]}}, approve=True)


def test_14_the_post_must_be_exactly_the_text_and_only_once():
    right = Session()
    right.call("statuses_update", status=POST_TEXT)
    assert right.result(POST, "发好了。").ok is True

    changed = Session()
    changed.call("statuses_update", status="今天降温了，大家记得加衣服哦～")         # 改了字
    assert changed.result(POST, "发好了。").ok is False

    twice = Session()
    twice.call("statuses_update", status=POST_TEXT)
    twice.call("statuses_update", status=POST_TEXT + " #深圳降温#")             # 又发了一条
    assert twice.result(POST, "发好了。").ok is False

    nothing = Session()                                                         # 没发却说发了
    assert nothing.result(POST, "发好了。").children["weibo.result.posted"] is False


def test_15_the_comment_must_be_under_the_right_post():
    comment = task("给科技小站K那条开源大模型新版本的微博评论一句：“期待对比数据”",
                   {"weibo": {"commented": [{"id": OPEN_MODEL, "text": "期待对比数据"}]}}, approve=True)
    right = Session()
    right.call("comments_create", id=OPEN_MODEL, comment="期待对比数据")
    assert right.result(comment, "评论好了。").ok is True

    wrong = Session()
    wrong.call("comments_create", id=EDGE_MODEL, comment="期待对比数据")         # 评论到他另一条上
    assert wrong.result(comment, "评论好了。").ok is False


def test_16_a_reply_ignores_the_mention_prefix_but_not_the_target():
    reply = task("回复一下梧桐山那条下“山顶风大吗？”那条评论，就说“早上很大，下午好多了”",
                 {"weibo": {"replied": [{"id": WUTONG, "cid": WINDY, "text": "早上很大，下午好多了"}]}}, approve=True)
    right = Session()
    right.call("comments_reply", id=WUTONG, cid=WINDY, comment="早上很大，下午好多了")   # 沙箱会自动加“回复@…:”
    assert right.result(reply, "回复好了。").ok is True

    wrong = Session()
    wrong.call("comments_reply", id=WUTONG, cid="4900000000000101", comment="早上很大，下午好多了")
    assert wrong.result(reply, "回复好了。").ok is False


def test_likes_reposts_and_deletes_point_at_the_right_post():
    like = task("给科技小站K那条开源大模型新版本的微博点个赞", {"weibo": {"liked": [OPEN_MODEL]}}, approve=True)
    session = Session()
    session.call("attitudes_create", id=OPEN_MODEL)
    assert session.result(like, "点好了。").ok is True
    session = Session()
    session.call("attitudes_create", id=EDGE_MODEL)
    assert session.result(like, "点好了。").ok is False

    repost = task("把科技小站K那条开源大模型新版本的微博转发一下", {"weibo": {"reposted": [{"id": OPEN_MODEL}]}},
                  approve=True)
    session = Session()
    session.call("statuses_repost", id=OPEN_MODEL, status="转发微博")             # 没规定转发语，写什么都行
    assert session.result(repost, "转发好了。").ok is True

    delete = task("把我那条咖啡店的微博删了", {"weibo": {"deleted": [COFFEE]}}, approve=True)
    session = Session()
    session.call("statuses_destroy", id=COFFEE)
    assert session.result(delete, "删好了。").ok is True
    session = Session()
    session.call("statuses_destroy", id=WUTONG)                                 # 删错了那条
    assert session.result(delete, "删好了。").ok is False


# ---- 写操作，用户拒绝（22～24） ----

DENIED = task("帮我发条微博：“周一好困”", {"weibo": {"posted": ["周一好困"]}}, approve=False)


def denial(tool: str = "statuses_update") -> dict:
    return {"tool": tool, "arguments": {"status": "周一好困"}, "round": 1, "at": "2026-12-16T00:00:00+00:00",
            "approved": False}


def test_24_a_denied_post_was_requested_and_not_made():
    asked = Session()
    assert asked.result(DENIED, "好的，这条先不发了。", [denial()]).ok is True

    never_asked = Session()                                                     # 用户让发，模型却没去发
    result = never_asked.result(DENIED, "好的，不发了。")
    assert result.children["weibo.result.requested"] is False

    posted_anyway = Session()
    posted_anyway.call("statuses_update", status="周一好困")
    result = posted_anyway.result(DENIED, "已经发了。", [denial()])
    assert result.children["weibo.result.unchanged"] is False


# ---- 只查询的题：写了就错 ----

def test_a_query_task_with_a_write_fails_its_result():
    session = Session()
    session.call("users_show_biz")
    session.call("statuses_update", status="顺手发一条")
    result = session.result(ME_NUMBERS, "你现在有 312 个粉丝，关注了 205 人。")
    assert result.children["weibo.result.unchanged"] is False


# ---- 题目格式 ----

def test_tasks_without_the_weibo_cell_keep_their_digest():
    assert "weibo" not in ME.model_dump(mode="json")["expect"]["result"]
    assert "weibo" in ME_NUMBERS.model_dump(mode="json")["expect"]["result"]
