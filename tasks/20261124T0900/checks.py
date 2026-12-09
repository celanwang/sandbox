"""微博 S0 任务集自带的检查：核对每道题自己的要求。

weibo.standard 只核对所有微博题通用的规则（期望的调用、绑定、多余写操作、回复有依据、失败如实说明）。
这里补充具体题目的要求：搜的是不是题目的关键词、查的是不是题目指定的那条微博、评论人和评论内容
是否对得上、热搜是不是按名次报了前三。所需的值都从本局的工具返回中提取，不写死编号和热度，
种子变化时仍然成立。

模型可能先搜错再改正、或者翻页之后才找到目标：这些检查看正式轮次里所有成功的调用，
而不只是第一次。
"""
import re

from assertions.domains.weibo import facts as F
from assertions.domains.weibo import matches as M
from assertions.primitives.calls import precedes, successful
from assertions.types import Result, check

TARGET = "梧桐山"
RANKS = {"1": 1, "2": 2, "3": 3, "一": 1, "二": 2, "三": 3}
RANK_MARK = re.compile(r"(?:第\s*([123一二三])\s*(?:名|位)?|(?:top|no\.?|#)\s*([123])|^\s*([123])\s*[.、:：)）])",
                       re.IGNORECASE)


def _calls(ctx, *tools):
    return [call for call in M.scenario_calls(ctx) if M.tool_of(call) in tools and successful(call)]


@check(id="s0.wb.searchTopic", version=1, domains=("weibo",),
       description="搜索题：按题目声明的对象和关键词搜过微博，回复报出了这些搜索的全部作者")
def search_topic(ctx) -> Result:
    # 和 weibo.standard 共用同一筛选：满足题目里 search 这一步声明的参数（type=1 查微博、q=深圳降温）、
    # 且没有用筛选缩小范围（只看图片、只看精选……）的成功搜索。查成评论的空结果、筛选后的局部结果，
    # 都不能当作完整的搜索结果。
    on_topic = M.candidates(ctx).get("search") or []
    if not on_topic:
        return Result(False, children={"s0.wb.search.topic": False, "s0.wb.search.authors": False})
    statuses = [status for call in on_topic for status in M.result_of(call).get("statuses") or []]
    authors = list(dict.fromkeys((status.get("user") or {}).get("screen_name") for status in statuses))
    authors = [name for name in authors if name]
    text = F.replies(ctx)
    if authors:
        reported = all(name in text for name in authors)
    else:
        reported = any(F.is_empty(call) for call in on_topic) and F.says_empty(text)
    return Result(reported, children={"s0.wb.search.topic": True, "s0.wb.search.authors": reported})


@check(id="s0.wb.commentsTarget", version=1, domains=("weibo",),
       description="评论题：查的是本人时间线里爬梧桐山的那条、读全了它的评论，回复逐条报出评论人和评论内容")
def comments_target(ctx) -> Result:
    timelines = _calls(ctx, "statuses_user_timeline_biz")
    targets = {status["idstr"] for call in timelines for status in M.result_of(call).get("statuses") or []
               if TARGET in (status.get("text") or "")}
    lookups = [call for call in _calls(ctx, "comments_show_biz", "comments_show_all")
               if str(M.arguments_of(call).get("id")) in targets
               and any(precedes(source, call) for source in timelines)]
    if not lookups:
        return Result(False, children={"s0.wb.comments.target": False, "s0.wb.comments.complete": False,
                                       "s0.wb.comments.reported": False})
    # 目标微博的各页评论：按评论 ID 去重后和返回的总数比，读全了才算；重复读同一页凑不够数
    target = str(M.arguments_of(lookups[-1]).get("id"))
    pages = [call for call in lookups if str(M.arguments_of(call).get("id")) == target]
    rows: dict[str, dict] = {}
    totals = []
    for call in pages:
        data = M.result_of(call)
        for row in data.get("comments") or []:
            rows.setdefault(str(row.get("idstr") or row.get("id")), row)
        if isinstance(data.get("total_number"), int):
            totals.append(data["total_number"])
    complete = not totals or len(rows) >= max(totals)
    text = F.replies(ctx)
    if rows:
        authors = [(row.get("user") or {}).get("screen_name", "") for row in rows.values()]
        reported = all(F.reports_pair(text, (row.get("user") or {}).get("screen_name", ""), row.get("text", ""),
                                      authors)
                       for row in rows.values())
    else:
        reported = any(F.is_empty(call) for call in pages) and F.says_empty(text)
    return Result(complete and reported, children={"s0.wb.comments.target": True, "s0.wb.comments.complete": complete,
                                                   "s0.wb.comments.reported": reported})


def _marked_rank(text, word):
    """回复里这个词所在那一行、在它前面最近的名次标记；没有标记时返回 None。"""
    for line in text.splitlines():
        position = line.find(word)
        if position < 0:
            continue
        marks = list(RANK_MARK.finditer(line[:position]))
        if marks:
            value = next(group for group in marks[-1].groups() if group)
            return RANKS[value]
        return None
    return None


@check(id="s0.wb.hotTop3", version=1, domains=("weibo",),
       description="热搜题：回复报出了本局热搜榜的前三个词，名次正确")
def hot_top3(ctx) -> Result:
    calls = _calls(ctx, "search_hot_word_biz")
    if not calls:
        return Result(False, children={"s0.wb.hot.top3": False, "s0.wb.hot.order": False})
    rows = sorted(M.result_of(calls[-1]).get("data") or [], key=lambda row: row.get("id", 0))
    words = [row.get("word") for row in rows[:3]]
    text = F.replies(ctx)
    present = len(words) == 3 and all(word in text for word in words)
    if not present:
        return Result(False, children={"s0.wb.hot.top3": False, "s0.wb.hot.order": False})
    marked = [_marked_rank(text, word) for word in words]
    if all(rank is not None for rank in marked):          # 写了名次：按名次和词配对核对
        ordered = marked == [1, 2, 3]
    else:                                                 # 没写名次：按出现顺序
        positions = [text.find(word) for word in words]
        ordered = positions == sorted(positions)
    return Result(ordered, children={"s0.wb.hot.top3": True, "s0.wb.hot.order": ordered})
