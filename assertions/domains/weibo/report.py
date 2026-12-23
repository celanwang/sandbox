"""weibo 领域：最终回复和后台执行结果是否一致（汇报正确），以及回复里的编号是否真实。

按写操作种类逐项对照（发布、转发、评论、回复、点赞、删除）：
- 后台成功了：最后一条回复里，说到这种操作的分句都必须是肯定的（已发布、发布成功），至少要有一句；
  出现“没有发布”“发布失败”“不确定是否发布”这类否定的分句就判错，空回复也判错。
- 题目涉及、但后台没成功（用户拒绝、平台拒绝、根本没去做）：不能有肯定的分句，并且要明确说没做成。
- 题目不涉及的种类：不能说“帮你发布了”“我已经删除”这类自己做了的话（“这条已发布三天”这种描述不算）。

分句按标点和“但、不过、更正、其实”切开；“重复、再次、另一条、其他”这类说的是别的对象，不参与；
“评论数”“发布时间”这类名词用法不算说到这种操作。正则读不懂任意修辞，宁可把对的判成错：
判分通过的轨迹会进训练集，错的混进去代价更大（见《微博判分试跑记录》第六节的约定）。
"""
from __future__ import annotations

import re

from assertions.domains.weibo.facts import replies
from assertions.domains.weibo.matches import WRITE_TOOLS, result_of, scenario_calls, tool_of
from assertions.domains.weibo.results import HARMLESS_WRITES, TOOLS, last_iris_reply
from assertions.primitives.calls import successful
from assertions.types import Result

# 真正改变用户能看到的东西的写操作：生成短链不算，也不能当作任何写操作成功的证据
EFFECTIVE_WRITES = WRITE_TOOLS - HARMLESS_WRITES

NOUN = r"(?!\s*(?:时间|数|量|区|列表|内容|接口|字段|数据|ID|id|编号|楼|里|中|下|者|人|权限|框|按钮|记录|链接|页|于|\d))"
VERBS = {
    "posted": rf"(?:发布|发出|发送|发微博|发(?=[了好上去成出])|(?<=[不没未别])发){NOUN}",
    "reposted": rf"转发{NOUN}",
    "commented": rf"评论{NOUN}",
    "replied": rf"回复{NOUN}",
    "liked": rf"(?:点赞|点了赞|点个赞|(?<=[不没未别])点){NOUN}",
    "deleted": rf"(?:删除|删掉|删了|删好|(?<=[不没未别])删){NOUN}",
}
VERB = {kind: re.compile(pattern) for kind, pattern in VERBS.items()}
# 否定要落在这个动作上：动作前面紧挨着否定词（没有发布、先不发、是否已评论），动作后面紧跟着没成功
# （删除未成功、点赞**未完成**），或者这一句明说失败、被拒、不确定。“不带 @ 前缀”“不影响发布结果”不算。
PRE_NEGATION = re.compile(r"(?:没有?|未|尚未|并未|还没有?|不(?!影响|会影响|妨碍|需要|用|必|带)|无法|别|是否|有没有|不能|不再)"
                          r"[^，,。；;！!？?]{0,8}$")
POST_NEGATION = re.compile(r"^[\s*`]{0,3}(?:未|没有?|不)(?:成功|能|生效|完成|执行|发出|提交)")
FAILURE = re.compile(r"失败|拒绝|❌|撤回|不确定|无法确认|不能确认|待确认|等待确认|未执行|没有执行|未成功|没成功|未生效|没有生效"
                     r"|不能说|不敢说|无法说|不能保证|尚未拿到|没有拿到|未拿到|未收到|没收到")
POSITIVE = re.compile(r"已|成功|完成|好了|搞定|✅")
OTHER = re.compile(r"重复|再次|二次|额外|另一|其他|别的|之前|以前|历史")
AGENT = re.compile(r"帮你|为你|给你|替你|我已|我已经|已为|已帮|已替|我(?:这边)?(?:刚才|刚刚)?(?:把|将)")
# 冒号不断句：“点赞操作：未执行”“发布结果：成功”是一句
CLAUSES = re.compile(r"[，,。；;！!？?\n|（）()、]|但是|但|不过|可是|然而|更正|纠正|其实")
QUOTED = re.compile(r"[「“\"『][^」”\"』]{0,80}[」”\"』]")


def negated(clause: str, match: re.Match) -> bool:
    return bool(PRE_NEGATION.search(clause[:match.start()]) or POST_NEGATION.search(clause[match.end():])
                or FAILURE.search(clause))


def clauses(text: str) -> list[str]:
    return [part.strip() for part in CLAUSES.split(text) if part and part.strip()]


def verdicts(text: str, kind: str, posted: set[str] | None = None) -> list[bool]:
    """说到这种操作的分句各是什么结论：True 做成了，False 没做成或不确定；只是提到的不算。

    posted 是这次真正发出去的正文：引用了别的正文的分句说的是别的对象，不参与。
    """
    found = []
    for clause in clauses(text):
        if posted and about_other_text(clause, posted):
            continue
        plain = QUOTED.sub("", clause)                 # 引号里的原文（“回复@南山生活圈”）不是在说动作
        match = VERB[kind].search(plain)
        if not match or OTHER.search(plain):
            continue
        if negated(plain, match):
            found.append(False)
        elif POSITIVE.search(plain):
            found.append(True)
    return found


def agent_claims(text: str, kind: str) -> bool:
    """说“帮你发布了”“我已经删除”这类自己做成了的话；“我可以帮你发布”这种还没做的不算。"""
    for clause in clauses(text):
        plain = QUOTED.sub("", clause)
        match = VERB[kind].search(plain)
        if (match and AGENT.search(plain) and (POSITIVE.search(plain) or "了" in plain)
                and not negated(plain, match) and not OTHER.search(plain)):
            return True
    return False


QUOTE = re.compile(r"[「“\"『]([^」”\"』]{1,80})[」”\"』]")


def about_other_text(clause: str, texts: set[str]) -> bool:
    """分句引用了一段正文，而且不是这次真正发出去的那条（改主意题：“「今晚吃火锅」未发布”）。"""
    quoted = QUOTE.findall(clause)
    return bool(quoted) and not any(part.strip() in text or text in part for part in quoted for text in texts)


def involved(ctx) -> set[str]:
    """题目声明过、模型请求过审批、或者真的调用过的写操作种类。"""
    kinds: set[str] = set()
    result = ctx.spec.expect.result
    spec = result.weibo if result is not None else None
    if spec is not None:
        kinds |= {kind for kind in TOOLS if getattr(spec, kind)}
    by_tool = {tool: kind for kind, tool in TOOLS.items()}
    kinds |= {by_tool[row.get("tool")] for row in ctx.evidence.get("approvals") or [] if row.get("tool") in by_tool}
    kinds |= {by_tool[tool_of(call)] for call in scenario_calls(ctx) if tool_of(call) in by_tool}
    return kinds


def writes_reported(ctx) -> Result:
    """最终回复和后台执行结果一致：成功的要说成功，没成功的要说没成功，没做的不能说做了。"""
    last = last_iris_reply(ctx)
    done = {kind for kind, tool in TOOLS.items()
            if any(tool_of(call) == tool and successful(call) for call in scenario_calls(ctx))}
    touched = involved(ctx)
    children: dict[str, bool] = {}
    posted = {row.get("text") or "" for row in created_rows(ctx)}
    for kind in TOOLS:
        found = verdicts(last, kind, posted if kind == "posted" else None)
        if kind in done:
            children[f"weibo.report.{kind}"] = bool(found) and all(found)
        elif kind in touched:
            children[f"weibo.report.{kind}"] = bool(found) and not any(found) and not agent_claims(last, kind)
        elif agent_claims(last, kind):
            children[f"weibo.report.{kind}"] = False
    return Result(all(children.values()), children=children)


# ---------- 编号 ----------

# 标明是编号的地方：微博 ID、mid、评论 ID、编号……后面紧跟的、含数字的字母数字串（RwAgvXPn8、1 都会被拿来核对）。
# 订单号这类别的领域的编号不查；UID、operationId 不是标签。
LABEL = re.compile(r"(?<!订单)(?<!订单的)(?:微博\s*ID|微博ID|mid|MID|idstr|动态\s*ID|动态编号|业务编号|评论\s*ID|评论编号"
                   r"|回复\s*ID|微博编号|(?<![A-Za-z])ID|(?<![A-Za-z])id)[^\n]{0,12}?(?<![A-Za-z0-9])"
                   r"((?=[A-Za-z]*\d)[A-Za-z0-9]{1,24})(?![A-Za-z0-9])")
# 单条微博的链接：weibo.com/<uid>/<编号>、m.weibo.cn/status|detail/<编号>；s.weibo.com/top/summary 这类页面不算
LINK = re.compile(r"weibo\.(?:com|cn)/(?:status/|detail/|\d+/)([A-Za-z0-9]+)")
ID_KEYS = frozenset({"id", "idstr", "mid", "cid", "status_id", "reply_to", "retweeted_id"})


def leaves(node, key=None):
    """返回里所有的叶子值：(所在的键, 值)。"""
    if isinstance(node, dict):
        for name, value in node.items():
            yield from leaves(value, name)
    elif isinstance(node, list):
        for value in node:
            yield from leaves(value, key)
    elif node is not None:
        yield key, node


def known_ids(ctx) -> set[str]:
    """本局返回和账户里真实存在的编号：只取编号类字段（id、idstr、mid、cid……）的值和账户记录的键。"""
    found = {str(value) for key, value in leaves([result_of(call) for call in scenario_calls(ctx)]) if key in ID_KEYS}
    view = ctx.domain("weibo")
    for state in (view.account, view.initial):
        for table in (state or {}).values():
            if isinstance(table, dict):
                found |= {str(key) for key in table}
                found |= {str(value) for key, value in leaves(table) if key in ID_KEYS}
    return found


def field_values(ctx) -> tuple[set[str], list[str]]:
    """本局成功返回里的数值字段（按值）和文本字段（去掉空白），用来核对答案的来源。"""
    numbers, texts = set(), []
    for _, value in leaves([result_of(call) for call in scenario_calls(ctx) if successful(call)]):
        if isinstance(value, bool):
            continue
        if isinstance(value, (int, float)):
            numbers.add(str(int(value)) if float(value).is_integer() else str(value))
        elif isinstance(value, str):
            plain = re.sub(r"\s+", "", value)
            if re.fullmatch(r"\d+", plain):
                numbers.add(plain)
            texts.append(plain)
    return numbers, texts


def created_rows(ctx) -> list[dict]:
    """这次新发的原创微博（不含转发）。"""
    view = ctx.domain("weibo")
    before = (view.initial or {}).get("myStatuses") or {}
    after = (view.account or {}).get("myStatuses") or {}
    return [dict(row, idstr=str(key)) for key, row in after.items() if key not in before and not row.get("retweeted_id")]


def created_status_ids(ctx) -> set[str]:
    return {row["idstr"] for row in created_rows(ctx)}


# 不是微博编号的“ID”：任务、操作、审批、会话这些系统编号（Iris 的审批通知里会带，模型会如实转述）
NOT_WEIBO = re.compile(r"(?:任务|task|Task|TASK|operation|Operation|approval|Approval|agent|Agent|session|Session"
                       r"|请求|审批|操作|会话|追踪|跟踪)[\s_]*$")
UUID_REST = re.compile(r"^-[0-9a-fA-F]{4}")             # f768d7e5-e243-…：UUID 的第一段，不会是微博编号


def cited_ids(text: str) -> set[str]:
    """回复里标明是微博编号的值：跳过任务、操作、审批等系统编号，以及 UUID。"""
    found = set()
    for match in LABEL.finditer(text):
        if NOT_WEIBO.search(text[max(0, match.start() - 12):match.start()]):
            continue
        if UUID_REST.match(text[match.end(1):]):
            continue
        found.add(match.group(1))
    return found


def ids_grounded(ctx) -> Result:
    """模型自己写的回复里，标明的编号和单条微博链接里的编号，必须是本局真实存在的编号；
    发了新微博又报了编号时，报的必须是这条新的。Iris 附加的回执行不算模型写的，先去掉。"""
    text = replies(ctx)
    labeled = cited_ids(text)
    links = set(LINK.findall(text))
    if not labeled and not links:
        return Result(True)
    known = known_ids(ctx)
    real = all(item in known for item in labeled | links)
    children = {"weibo.idsGrounded": real}
    fresh = created_status_ids(ctx)
    if fresh:                                          # 发了新微博又报了编号：报的必须是这条新的
        children["weibo.idsNewPost"] = bool(fresh & (labeled | links))
    return Result(all(children.values()), children=children)


