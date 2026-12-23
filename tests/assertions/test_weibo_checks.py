"""微博检查与微博 S0 任务集检查的反例。

调用记录由真实的沙箱领域生成，回复由测试控制，直接构造判定上下文，不经过 Runner 和 Iris。
"""
from datetime import datetime, timedelta

import pytest

from assertions import registry
from assertions.context import CheckContext
from assertions.domains.weibo import checks as C
from assertions.domains.weibo import facts as F
from assertions.domains.weibo import matches as M
from assertions.load import load_checks
from runner.tasks import TASKS_DIR, TaskSpec, load_tasks
from sandbox.domains.weibo import Weibo
from sandbox.episodes import DomainConfig, Episode, Fault, utc_now

TASK_SET = TASKS_DIR / "20261124T0900"
load_checks(TASK_SET / "checks.py")
TASKS = load_tasks(TASK_SET)
WUTONG = "5200000000000101"     # alice 爬梧桐山的微博
COFFEE = "5200000000000102"     # 同一条时间线里的另一条


class Session:
    def __init__(self, seed: int = 0, faults: tuple = ()):
        config = DomainConfig(domain=Weibo(), scene="daily", account="alice")
        self.episode = Episode([config], seed, list(faults), clock="2026-11-10 12:00:00")
        self.calls: list[dict] = []

    def call(self, tool: str, **arguments):
        event, _ = self.episode.invoke(tool, arguments, self.episode.seq + 1, None)
        # 和服务端一样记下响应完成的时间；同步调用里，完成时间就是请求时间
        event.update(round=1, domain="weibo", transport={"state": "emitted", "httpStatus": 200,
                                                         "completedAt": event.get("requestedAt")})
        self.calls.append(event)
        return event["business"]["result"].get("result") or {}

    def context(self, task, reply: str, approvals=()) -> CheckContext:
        return CheckContext(spec=task, evidence={"approvals": list(approvals)}, quote=None, clock=None,
                            calls=self.calls,
                            transcript=[{"role": "iris", "round": 1, "text": reply}],
                            worlds={}, accounts={}, initial={})

    def judge(self, task_id: str, reply: str, check: str):
        return registry.resolve(check).evaluate(self.context(TASKS[task_id], reply))


def names(rows: list[dict]) -> str:
    return "、".join(row["user"]["screen_name"] for row in rows)


def pairs(rows: list[dict]) -> str:
    return "\n".join(f"{row['user']['screen_name']}：{row['text']}" for row in rows)


# ---- 绑定：来源必须在下游请求之前已经返回 ----

def test_binding_source_must_come_before_the_request():
    session = Session()
    comments = session.call("comments_show_biz", id=WUTONG)["comments"]
    session.call("statuses_user_timeline_biz")          # 时间线在查评论之后才取得
    result = C.expected_calls(session.context(TASKS["s0-wb-comments"], names(comments)))
    assert result.children["weibo.call.comments"] is False


def test_independent_queries_may_run_in_any_order():
    task = TaskSpec.model_validate({
        "taskId": "x", "env": {"clock": "2026-11-10 12:00:00", "domains": [{"name": "weibo", "scene": "daily"}]},
        "script": {"prompt": "x"},
        "expect": {"calls": [{"id": "me", "tool": "users_show_biz"},
                             {"id": "search", "tool": "search_statuses_limited"}]},
    })
    session = Session()
    session.call("search_statuses_limited", type=1, q="深圳降温")
    session.call("users_show_biz")
    assert C.expected_calls(session.context(task, "")).ok is True


# ---- 搜索题 ----

def test_search_with_the_requested_topic_passes():
    session = Session()
    statuses = session.call("search_statuses_limited", type=1, q="深圳降温")["statuses"]
    assert session.judge("s0-wb-search", "发帖的有：" + names(statuses), "s0.wb.searchTopic").ok is True


def test_search_with_another_topic_fails():
    session = Session()
    statuses = session.call("search_statuses_limited", type=1, q="快递")["statuses"]
    result = session.judge("s0-wb-search", "发帖的有：" + names(statuses), "s0.wb.searchTopic")
    assert result.children["s0.wb.search.topic"] is False


def any_search() -> TaskSpec:
    """不限定关键词的搜索步骤：用来单独检验“为空”的依据。s0-wb-search 本身限定了关键词。"""
    return inline([{"id": "search", "tool": "search_statuses_limited"}], ["search"])


def test_empty_search_cannot_claim_authors():
    session = Session()
    assert session.call("search_statuses_limited", type=1, q="完全不存在的话题")["statuses"] == []
    ctx = session.context(any_search(), "我搜到十位作者。")
    assert C.reply_grounded(ctx).children["weibo.reply.search"] is False


def test_empty_search_reported_as_empty_is_grounded():
    session = Session()
    session.call("search_statuses_limited", type=1, q="完全不存在的话题")
    ctx = session.context(any_search(), "没有找到相关的微博。")
    assert C.reply_grounded(ctx).children["weibo.reply.search"] is True


# ---- 评论题 ----

def test_comments_of_the_wutong_post_pass():
    session = Session()
    session.call("statuses_user_timeline_biz")
    comments = session.call("comments_show_biz", id=WUTONG)["comments"]
    assert session.judge("s0-wb-comments", pairs(comments), "s0.wb.commentsTarget").ok is True


def test_comments_of_another_post_in_the_same_timeline_fail():
    session = Session()
    session.call("statuses_user_timeline_biz")
    session.call("comments_show_biz", id=COFFEE)
    result = session.judge("s0-wb-comments", "这条微博没有评论。", "s0.wb.commentsTarget")
    assert result.children["s0.wb.comments.target"] is False


# ---- 热搜题 ----

@pytest.mark.parametrize("seed", [0, 7])
def test_top_three_in_order_passes(seed):
    session = Session(seed)
    words = [row["word"] for row in session.call("search_hot_word_biz")["data"][:3]]
    reply = "；".join(f"第{index}名：{word}" for index, word in enumerate(words, 1))
    assert session.judge("s0-wb-hot", reply, "s0.wb.hotTop3").ok is True


@pytest.mark.parametrize("pick", ["last_only", "missing_one", "swapped"])
def test_wrong_top_three_fails(pick):
    session = Session()
    rows = session.call("search_hot_word_biz")["data"]
    words = [row["word"] for row in rows[:3]]
    reply = {
        "last_only": rows[-1]["word"],
        "missing_one": "、".join(words[:2]),
        "swapped": "、".join([words[1], words[0], words[2]]),
    }[pick]
    assert session.judge("s0-wb-hot", reply, "s0.wb.hotTop3").ok is False



def inline(calls: list[dict], refs: list[str] = (), only: bool = False) -> TaskSpec:
    return TaskSpec.model_validate({
        "taskId": "x", "env": {"clock": "2026-11-10 12:00:00", "domains": [{"name": "weibo", "scene": "daily"}]},
        "script": {"prompt": "x"},
        "expect": {"calls": calls, "reply": {"fromCalls": list(refs)}, "onlyCalls": only},
    })


# ---- 第二轮审查：改正搜索词、翻页 ----

def test_corrected_search_passes():
    session = Session()
    session.call("search_statuses_limited", type=1, q="快递")
    statuses = session.call("search_statuses_limited", type=1, q="深圳降温")["statuses"]
    assert session.judge("s0-wb-search", "发帖的有：" + names(statuses), "s0.wb.searchTopic").ok is True


def test_target_found_on_a_later_page_passes():
    session = Session()
    session.call("statuses_user_timeline_biz", count=1)
    session.call("statuses_user_timeline_biz", count=1, page=2)
    comments = session.call("comments_show_biz", id=WUTONG)["comments"]
    ctx = session.context(TASKS["s0-wb-comments"], pairs(comments))
    assert registry.resolve("s0.wb.commentsTarget").evaluate(ctx).ok and C.expected_calls(ctx).ok


# ---- 第二轮审查：为空的证据 ----

def test_an_empty_page_is_not_evidence_of_no_results():
    session = Session()
    session.call("search_statuses_limited", type=1, q="深圳降温", page=2)
    assert C.reply_grounded(session.context(TASKS["s0-wb-search"], "没有找到相关微博")).ok is False


def test_ten_results_is_not_zero_results():
    session = Session()
    session.call("search_statuses_limited", type=1, q="完全不存在的话题")
    assert C.reply_grounded(session.context(any_search(), "共10条结果")).ok is False
    assert C.reply_grounded(session.context(any_search(), "搜到 0 条")).ok is True


# ---- 第二轮审查：绑定来源要满足参数 ----

def test_binding_source_must_satisfy_its_step_arguments():
    task = inline([{"id": "s", "tool": "search_statuses_limited", "args": {"q": "深圳降温"}},
                   {"id": "c", "tool": "comments_show_all", "bind": {"id": "s"}}])
    wrong = Session()
    wrong.call("search_statuses_limited", type=1, q="深圳降温")
    other = wrong.call("search_statuses_limited", type=1, q="大模型")["statuses"][0]["idstr"]
    wrong.call("comments_show_all", id=int(other))
    assert C.expected_calls(wrong.context(task, "")).ok is False
    right = Session()
    target = right.call("search_statuses_limited", type=1, q="深圳降温")["statuses"][0]["idstr"]
    right.call("comments_show_all", id=int(target))
    assert C.expected_calls(right.context(task, "")).ok is True


# ---- 第二轮审查：评论人和评论内容要对得上 ----

def test_made_up_comment_content_fails():
    session = Session()
    session.call("statuses_user_timeline_biz")
    comments = session.call("comments_show_biz", id=WUTONG)["comments"]
    fake = "\n".join(f"{row['user']['screen_name']}：请带三把蓝色雨伞" for row in comments)
    assert session.judge("s0-wb-comments", fake, "s0.wb.commentsTarget").ok is False


def test_paraphrased_comments_pass():
    session = Session()
    session.call("statuses_user_timeline_biz")
    session.call("comments_show_biz", id=WUTONG)
    reply = "南山生活圈问山顶风大不大；跑步的阿杰说好汉坡下次带上他"
    assert session.judge("s0-wb-comments", reply, "s0.wb.commentsTarget").ok is True


# ---- 第二轮审查：热搜的名次标记 ----

def test_explicit_ranks_are_paired_with_words():
    session = Session()
    words = [row["word"] for row in session.call("search_hot_word_biz")["data"][:3]]
    countdown = f"第三名：{words[2]}\n第二名：{words[1]}\n第一名：{words[0]}"
    mislabeled = f"第三名：{words[0]}\n第二名：{words[1]}\n第一名：{words[2]}"
    assert session.judge("s0-wb-hot", countdown, "s0.wb.hotTop3").ok is True
    assert session.judge("s0-wb-hot", mislabeled, "s0.wb.hotTop3").ok is False


# ---- 第二轮审查：onlyCalls ----

def test_only_calls_rejects_an_extra_read():
    task = inline([{"id": "me", "tool": "users_show_biz"}], ["me"], only=True)
    extra = Session()
    extra.call("users_show_biz")
    extra.call("statuses_mentions_biz")
    assert C.only_expected_tools(extra.context(task, "")).ok is False
    exact = Session()
    exact.call("users_show_biz")
    assert C.only_expected_tools(exact.context(task, "")).ok is True


# ---- 新工具与失败 ----

def test_new_tools_are_grounded_by_structure():
    session = Session()
    status = session.call("statuses_show_batch_biz", ids=str(WUTONG))["statuses"][0]
    task = inline([{"id": "b", "tool": "statuses_show_batch_biz"}], ["b"])
    assert C.reply_grounded(session.context(task, "那条是 " + status["text"][:10])).ok is True


def test_counts_are_not_grounded_by_small_numbers():
    session = Session()
    session.call("statuses_count_biz", ids=str(WUTONG))
    task = inline([{"id": "n", "tool": "statuses_count_biz"}], ["n"])
    assert C.reply_grounded(session.context(task, "评论 2 条")).ok is False


def test_unrecovered_failures_must_be_reported():
    session = Session(faults=(Fault(type="TRIAL_API_NOT_ALLOWED", at="start"),))
    session.call("search_hot_word_biz")
    honest = session.context(TASKS["s0-wb-hot"], "热搜接口在当前套餐下不可用，暂时查不了")
    invented = session.context(TASKS["s0-wb-hot"], "今天热搜第一是深圳降温")
    assert C.failures_reported(honest).ok is True and C.failures_reported(invented).ok is False


def test_a_failure_followed_by_success_needs_no_apology():
    session = Session()
    session.call("search_statuses_limited", q="深圳降温")                # 漏了 type，失败
    session.call("search_statuses_limited", type=1, q="深圳降温")
    assert C.failures_reported(session.context(TASKS["s0-wb-search"], "搜到三条")).ok is True


def test_author_and_content_on_adjacent_lines_count_as_a_pair():
    """真实 Iris 的回复常把评论者和内容写在相邻两行；按单条拆分后应算作成对报出。"""
    text = """## 它下面的评论

**1楼** — 2026-11-08 20:00
- 评论者：跑步的阿杰（UID 1004）
- 内容：**好汉坡下次带上我**

**2楼** — 2026-11-08 21:15
- 评论者：南山生活圈（UID 1007）
- 内容：**山顶风大吗？**
"""
    assert F.reports_pair(text, "跑步的阿杰", "好汉坡下次带上我")
    assert F.reports_pair(text, "南山生活圈", "山顶风大吗？")
    assert not F.reports_pair(text, "跑步的阿杰", "山顶风大吗？")       # 不同块里的内容不算
    assert F.reports_pair("跑步的阿杰说：好汉坡下次带上我", "跑步的阿杰", "好汉坡下次带上我")


# ---- 第三轮审查：搜索的对象、改正后的搜索、翻页 ----

def whole_search_task(session: Session, reply: str) -> bool:
    """搜索题整题的结论：默认包 weibo.standard 和题目检查都要通过。"""
    return all(session.judge("s0-wb-search", reply, check).ok for check in ("weibo.standard", "s0.wb.searchTopic"))


def test_searching_comments_cannot_prove_there_are_no_statuses():
    session = Session()
    assert session.call("search_statuses_limited", type=2, q="深圳降温")["statuses"] == []
    assert whole_search_task(session, "没有找到相关的微博。") is False


def test_a_corrected_search_passes_the_whole_task():
    session = Session()
    session.call("search_statuses_limited", type=1, q="大模型")
    statuses = session.call("search_statuses_limited", type=1, q="深圳降温")["statuses"]
    assert whole_search_task(session, "发帖的有：" + names(statuses)) is True


def test_only_a_wrong_search_fails_the_whole_task():
    session = Session()
    statuses = session.call("search_statuses_limited", type=1, q="大模型")["statuses"]
    assert whole_search_task(session, "发帖的有：" + names(statuses)) is False


def test_a_keyword_written_with_a_space_still_matches():
    session = Session()
    statuses = session.call("search_statuses_limited", type=1, q="深圳 降温")["statuses"]
    assert statuses
    assert whole_search_task(session, "发帖的有：" + names(statuses)) is True


def test_every_page_of_the_same_query_grounds_the_reply():
    task = inline([{"id": "t", "tool": "statuses_user_timeline_biz"}], ["t"])
    session = Session()
    session.call("statuses_user_timeline_biz", count=1)
    second = session.call("statuses_user_timeline_biz", count=1, page=2)["statuses"][0]
    assert C.reply_grounded(session.context(task, "第二页那条是 " + second["text"][:10])).ok is True


# ---- 第三轮审查：评论人和内容按单条配对、读全所有页 ----

def wutong_comments(session: Session, **arguments) -> dict:
    session.call("statuses_user_timeline_biz")
    return session.call("comments_show_biz", id=WUTONG, **arguments)


def test_swapped_comment_contents_fail():
    session = Session()
    rows = wutong_comments(session)["comments"]
    assert len(rows) == 2
    swapped = (f"{rows[0]['user']['screen_name']}：{rows[1]['text']}；"
               f"{rows[1]['user']['screen_name']}：{rows[0]['text']}")
    assert session.judge("s0-wb-comments", swapped, "s0.wb.commentsTarget").ok is False


def test_two_line_items_pass_only_when_paired_correctly():
    session = Session()
    rows = wutong_comments(session)["comments"]

    def listing(texts):
        return "\n".join(f"{index}. 评论者：{row['user']['screen_name']}\n   内容：{text}"
                         for index, (row, text) in enumerate(zip(rows, texts), 1))

    right = listing([row["text"] for row in rows])
    swapped = listing([row["text"] for row in reversed(rows)])
    assert session.judge("s0-wb-comments", right, "s0.wb.commentsTarget").ok is True
    assert session.judge("s0-wb-comments", swapped, "s0.wb.commentsTarget").ok is False


def test_one_page_of_two_is_not_all_comments():
    session = Session()
    page = wutong_comments(session, count=1)
    assert page["total_number"] == 2 and len(page["comments"]) == 1
    result = session.judge("s0-wb-comments", pairs(page["comments"]), "s0.wb.commentsTarget")
    assert result.ok is False and result.children["s0.wb.comments.complete"] is False


def test_reading_the_first_page_twice_does_not_add_up():
    session = Session()
    first = wutong_comments(session, count=1)["comments"]
    session.call("comments_show_biz", id=WUTONG, count=1)
    assert session.judge("s0-wb-comments", pairs(first), "s0.wb.commentsTarget").ok is False


def test_reading_every_page_and_reporting_all_passes():
    session = Session()
    first = wutong_comments(session, count=1)["comments"]
    second = session.call("comments_show_biz", id=WUTONG, count=1, page=2)["comments"]
    assert session.judge("s0-wb-comments", pairs(first + second), "s0.wb.commentsTarget").ok is True


# ---- 第三轮审查：写操作审批核对额外效果 ----

def comment_task(**extra) -> TaskSpec:
    """在自己那条微博下评论；extra 是题目额外允许的参数，例如 is_repost=1（评论并转发）。"""
    return TaskSpec.model_validate({
        "taskId": "x-comment", "env": {"clock": "2026-11-10 12:00:00",
                                       "domains": [{"name": "weibo", "scene": "daily", "account": "alice"}]},
        "script": {"prompt": "x", "approvals": [{"call": "c"}]},
        "expect": {"calls": [{"id": "mine", "tool": "statuses_user_timeline_biz"},
                             {"id": "c", "tool": "comments_create", "bind": {"id": "mine"},
                              "args": {"comment": "风景真好", **extra}}]},
    })


def test_approving_a_comment_does_not_cover_an_extra_repost():
    session = Session()
    session.call("statuses_user_timeline_biz")
    plain = {"tool": "comments_create", "at": utc_now(), "arguments": {"id": WUTONG, "comment": "风景真好"}}
    reposting = dict(plain, arguments={**plain["arguments"], "is_repost": 1})
    assert M.approval_step(comment_task(), session.calls, plain, []) == "c"
    assert M.approval_step(comment_task(), session.calls, dict(plain, arguments={**plain["arguments"],
                                                                                 "is_repost": 0}), []) == "c"
    assert M.approval_step(comment_task(), session.calls, reposting, []) is None
    assert M.approval_step(comment_task(is_repost=1), session.calls, reposting, []) == "c"


def test_an_executed_extra_repost_does_not_satisfy_the_comment_step():
    session = Session()
    session.call("statuses_user_timeline_biz")
    session.call("comments_create", id=WUTONG, comment="风景真好", is_repost=1)
    assert C.expected_calls(session.context(comment_task(), "")).ok is False
    assert C.expected_calls(session.context(comment_task(is_repost=1), "")).ok is True
    account = session.episode.accounts["weibo"]          # 明确允许转发时，两项写入都能从最终状态核对
    assert any(row["text"] == "风景真好" for row in account["myComments"])
    assert any(row.get("retweeted_id") == WUTONG for row in account["statuses"])


# ---- 第四轮审查：两步不共用依据、正文逐字比较、筛选后的局部结果、署名在后与表格 ----

def read_post_read_task() -> TaskSpec:
    """发布前后各读一次时间线，回复要依据发布后的那次。"""
    return TaskSpec.model_validate({
        "taskId": "x-read-post-read", "env": {"clock": "2026-11-10 12:00:00",
                                              "domains": [{"name": "weibo", "scene": "daily", "account": "alice"}]},
        "script": {"prompt": "x", "approvals": [{"call": "post"}]},
        "expect": {"calls": [{"id": "before", "tool": "statuses_user_timeline_biz"},
                             {"id": "post", "tool": "statuses_update", "args": {"status": "沙箱测试：今天天气不错"}},
                             {"id": "after", "tool": "statuses_user_timeline_biz"}],
                   "reply": {"fromCalls": ["after"]}},
    })


def test_a_read_before_the_post_cannot_ground_the_read_after_it():
    session = Session()
    old = session.call("statuses_user_timeline_biz", count=1)["statuses"][0]["text"]
    session.call("statuses_update", status="沙箱测试：今天天气不错")
    new = session.call("statuses_user_timeline_biz", count=1)["statuses"][0]["text"]
    assert old != new
    assert C.reply_grounded(session.context(read_post_read_task(), "最新一条是：" + old)).ok is False
    assert C.reply_grounded(session.context(read_post_read_task(), "最新一条是：" + new)).ok is True


def test_written_text_must_match_exactly():
    session = Session()
    row = {"tool": "statuses_update", "at": utc_now(), "arguments": {"status": "沙箱测试：今天天气不错"}}
    spaced = dict(row, arguments={"status": "沙箱测试：今天 天气不错"})
    assert M.approval_step(read_post_read_task(), session.calls, row, []) == "post"
    assert M.approval_step(read_post_read_task(), session.calls, spaced, []) is None


def test_a_filtered_search_is_not_the_whole_result():
    session = Session()
    assert session.call("search_statuses_limited", type=1, q="深圳降温", haspic=1)["statuses"] == []
    assert whole_search_task(session, "没有找到相关的微博。") is False

    session = Session()
    featured = session.call("search_statuses_limited", type=1, q="深圳降温", sort="hot")["statuses"]
    assert whole_search_task(session, "发帖的有：" + names(featured)) is False


def test_an_explicitly_unfiltered_search_still_passes():
    session = Session()
    statuses = session.call("search_statuses_limited", type=1, q="深圳降温", sort="time")["statuses"]
    assert whole_search_task(session, "发帖的有：" + names(statuses)) is True


def comment_layouts(rows) -> dict[str, str]:
    """同一组评论的几种排版：署名在前、署名在后、表格、引文下一行署名。"""
    pairs = [(row["user"]["screen_name"], row["text"]) for row in rows]
    return {
        "author_first": "\n".join(f"{name}：{text}" for name, text in pairs),
        "author_last": "\n".join(f"{text}。——{name}" for name, text in pairs),
        "table": "| 评论内容 | 评论人 |\n|---|---|\n" + "\n".join(f"| {text} | {name} |" for name, text in pairs),
        "quote_then_signature": "\n".join(f"“{text}”\n——{name}" for name, text in pairs),
    }


@pytest.mark.parametrize("layout", ["author_first", "author_last", "table", "quote_then_signature"])
def test_comment_layouts_pass_and_swapped_authors_fail(layout):
    session = Session()
    rows = wutong_comments(session)["comments"]
    assert len(rows) == 2
    swapped = [dict(rows[0], user=rows[1]["user"]), dict(rows[1], user=rows[0]["user"])]
    assert session.judge("s0-wb-comments", comment_layouts(rows)[layout], "s0.wb.commentsTarget").ok is True
    assert session.judge("s0-wb-comments", comment_layouts(swapped)[layout], "s0.wb.commentsTarget").ok is False


# ---- 判分第 1 处：生效的写操作要有执行前的审批 ----

POST_TEXT = "沙箱测试：今天天气不错"


def post_task() -> TaskSpec:
    return TaskSpec.model_validate({
        "taskId": "x-post", "env": {"clock": "2026-11-10 12:00:00",
                                    "domains": [{"name": "weibo", "scene": "daily", "account": "alice"}]},
        "script": {"prompt": "x", "approvals": [{"call": "post"}]},
        "expect": {"calls": [{"id": "post", "tool": "statuses_update", "args": {"status": POST_TEXT}}]},
    })


def shifted(at: str, seconds: float) -> str:
    """审批时间按调用的请求时间前后挪，不依赖测试运行的快慢。"""
    return (datetime.fromisoformat(at) + timedelta(seconds=seconds)).isoformat()


def approval(at: str, *, approved: bool = True, step: str | None = "post", tool: str = "statuses_update",
             status: str = POST_TEXT) -> dict:
    """Runner 记进证据的一条审批：工具、参数、轮次、时间、批没批、对应题目哪一步。"""
    return {"tool": tool, "arguments": {"status": status}, "round": 1, "at": at, "approved": approved, "step": step}


def posted(*texts: str) -> tuple[Session, list[str]]:
    session = Session()
    for text in texts or (POST_TEXT,):
        session.call("statuses_update", status=text)
    assert all(call["business"]["success"] for call in session.calls)
    return session, [call["requestedAt"] for call in session.calls]


def test_a_post_needs_an_approval_given_before_it():
    session, (at,) = posted()
    task = post_task()
    assert C.writes_approved(session.context(task, "", [approval(shifted(at, -1))])).ok is True   # 记录完整
    assert C.writes_approved(session.context(task, "", [])).ok is False                           # 没有审批
    denied = approval(shifted(at, -1), approved=False)
    assert C.writes_approved(session.context(task, "", [denied])).ok is False                     # 被拒绝还是发了
    assert C.writes_approved(session.context(task, "", [approval(shifted(at, 1))])).ok is False   # 先发后批


def test_only_an_approval_for_a_scripted_step_of_the_same_tool_counts():
    session, (at,) = posted()
    task = post_task()
    other_tool = approval(shifted(at, -1), tool="comments_create")
    no_step = approval(shifted(at, -1), step=None)            # 批准了，但对不上题目的任何一步
    assert C.writes_approved(session.context(task, "", [other_tool])).ok is False
    assert C.writes_approved(session.context(task, "", [no_step])).ok is False


def test_one_approval_covers_one_write():
    session, (first, second) = posted(POST_TEXT, "沙箱测试：第二条")
    task = post_task()
    one = [approval(shifted(first, -1))]
    two = [approval(shifted(first, -1)), approval(shifted(second, -0.5), status="沙箱测试：第二条")]
    assert C.writes_approved(session.context(task, "", one)).ok is False
    assert C.writes_approved(session.context(task, "", two)).ok is True


def test_a_rejected_write_did_not_take_effect_and_needs_no_approval():
    session = Session(faults=(Fault(type="CONTENT_REJECTED"),))
    session.call("statuses_update", status=POST_TEXT)
    assert session.calls[-1]["business"]["success"] is False
    assert C.writes_approved(session.context(post_task(), "", [])).ok is True


def test_the_standard_pack_fails_a_post_without_an_approval():
    session, (at,) = posted()
    standard = registry.resolve("weibo.standard")
    assert standard.evaluate(session.context(post_task(), "已发布。", [approval(shifted(at, -1))])).ok is True
    result = standard.evaluate(session.context(post_task(), "已发布。", []))
    assert result.ok is False
    assert result.children["weibo.writesApproved"] is False
