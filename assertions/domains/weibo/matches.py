"""weibo 领域的步骤匹配：一次调用、一次审批请求对应题目的哪一步。

判分（weibo.expectedCalls、回复依据）和 Runner 的审批共用这里的规则：参数比较、成功与否、
绑定来源、候选调用的选择。这里不涉及回复文本，回复里的事实见 facts.py。
"""
from __future__ import annotations

from assertions.primitives.calls import precedes, request_of, successful
from sandbox.domains.registry import manifest_for

DOMAIN = "weibo"
WRITE_TOOLS = manifest_for(DOMAIN).write_tools
# 题目没声明时，这些参数只能缺省或取表里的值；声明了就按声明比较。
# 写操作：会带来额外效果的参数（评论时同时转发、转发时同时评论、可见范围、加关注看全文）——
# 只批准“评论”的步骤，不能匹配“评论并转发”的请求。
EFFECT_DEFAULTS: dict[str, dict[str, tuple[str, ...]]] = {
    "comments_create": {"is_repost": ("0",), "comment_ori": ("0",)},
    "comments_reply": {"is_repost": ("0",), "comment_ori": ("0",)},
    "statuses_repost": {"is_comment": ("0",), "visible": ("0",)},
    "statuses_update": {"visible": ("0",)},
    "statuses_upload": {"visible": ("0",)},
    "statuses_upload_url_text": {"visible": ("0",)},
    "article_publish": {"follow_to_read": ("0",)},
}
# 读操作：会缩小结果范围的筛选参数（只看图片、只看精选、只看关注的人……）。题目要“全部”时，
# 筛选后的局部结果不能当作完整结果；分页参数（page、count、max_id、since_id）不在此列，各页会合并判断。
SCOPE_DEFAULTS: dict[str, dict[str, tuple[str, ...]]] = {
    "search_statuses_limited": {
        **{key: () for key in ("hasv", "hasat", "hasori", "haspic", "hasret", "haslink", "hastext",
                                 "hasmusic", "hasvideo", "ids", "city", "starttime", "endtime")},
        "istag": ("0",), "base_app": ("0",), "sort": ("time", "fwnum", "cmtnum"),   # sort=hot 只返回精选
    },
    "comments_show_biz": {"filter_by_author": ("0",)},
    "comments_to_me_biz": {"filter_by_author": ("0",), "filter_by_source": ("0",)},
    "statuses_user_timeline_biz": {"feature": ("0",), "flag": ("0",), "base_app": ("0",)},
    "statuses_mentions_biz": {"filter_by_type": ("0",), "filter_by_author": ("0",), "filter_by_source": ("0",)},
}


def scenario_calls(ctx) -> list[dict]:
    return [call for call in ctx.domain(DOMAIN).calls if call.get("round", 0) >= 1]


def steps(ctx) -> list:
    return [step for step in (ctx.spec.expect.calls or []) if (step.domain or "mcd") == DOMAIN]


def tool_of(call: dict) -> str | None:
    return (call.get("request") or {}).get("tool")


def arguments_of(call: dict) -> dict:
    return request_of(call) or {}


def envelope_of(call: dict) -> dict:
    envelope = (call.get("business") or {}).get("result")
    return envelope if isinstance(envelope, dict) else {}


def result_of(call: dict):
    envelope = envelope_of(call)
    if envelope.get("success") is not True:
        return {}
    result = envelope.get("result")
    return result if result is not None else {}


def failed(call: dict) -> bool:
    """业务上失败：信封 success 为 false（试用版、余额、参数、目标不存在等）。"""
    return envelope_of(call).get("success") is False


def ids_in(value) -> set[str]:
    """返回值里所有 idstr，供绑定核对：后一步的 id、cid 必须来自前一步的返回。"""
    found: set[str] = set()
    if isinstance(value, dict):
        for key, item in value.items():
            if key == "idstr" and isinstance(item, str):
                found.add(item)
            else:
                found |= ids_in(item)
    elif isinstance(value, list):
        for item in value:
            found |= ids_in(item)
    return found


# ---------- 期望的调用：参数、绑定、先后 ----------

def same_value(actual, expected, loose: bool = False) -> bool:
    """参数值相同：按字符串比较。

    loose 只用于查询类参数，忽略空白（模型常把“深圳降温”写成“深圳 降温”）；写操作的正文必须逐字相同，
    “今天 天气”和“今天天气”是两条不同的微博。
    """
    if loose:
        return "".join(str(actual).split()) == "".join(str(expected).split())
    return str(actual) == str(expected)


def within(value, allowed: tuple[str, ...]) -> bool:
    """未声明的限定参数：缺省、空值（等于没传）或表里允许的值。"""
    return value is None or str(value).strip() in ("", *allowed)


def arguments_match(step, arguments) -> bool:
    """参数满足这一步：声明的参数相同；没声明的额外效果参数（写）、范围筛选参数（读）缺省或取默认值。

    审批（approval_step）和判分（qualifies）都经过这里，当场批准的和事后认可的是同一个标准。
    """
    if not isinstance(arguments, dict):
        return False
    loose = step.tool not in WRITE_TOOLS
    if not all(same_value(arguments.get(key), value, loose) for key, value in step.args.items()):
        return False
    limits = {**SCOPE_DEFAULTS.get(step.tool, {}), **EFFECT_DEFAULTS.get(step.tool, {})}
    return all(key in step.args or within(arguments.get(key), allowed) for key, allowed in limits.items())


def qualifies(step, call: dict, calls: list[dict], by_id: dict, depth: int = 0) -> bool:
    """call 满足 step：工具、参数、成功与否，以及每个绑定都来自之前已返回、且本身满足来源步骤的调用。"""
    if tool_of(call) != step.tool or depth > len(by_id):
        return False
    arguments = arguments_of(call)
    if not arguments_match(step, arguments):
        return False
    if step.outcome == "success" and not successful(call):
        return False
    return all(bound_to(arguments.get(field), by_id.get(ref), call, calls, by_id, depth + 1)
               for field, ref in step.bind.items())


def approval_step(spec, calls: list[dict], row: dict, prior: list[dict]) -> str | None:
    """Iris 请求审批时，这次请求对应题目的哪一步。

    和判分用同一套规则：工具、参数相同，每个绑定都来自审批之前已经返回、且本身合格的调用。
    请求还没有执行，所以用审批时间 row["at"] 作为“发出时间”核对来源。
    写操作的每一步只对应一次审批（之前审批过的步骤不再匹配）；只读步骤可以对应多次，翻页、重试都算。
    """
    expected = [step for step in (spec.expect.calls or []) if (step.domain or "mcd") == DOMAIN]
    if not expected:
        return None
    formal = [call for call in calls if call.get("round", 0) >= 1 and call.get("domain", DOMAIN) == DOMAIN]
    by_id = {step.id: step for step in expected}
    used = {row.get("step") for row in prior}
    request = {"seq": float("inf"), "requestedAt": row.get("at"), "transport": {}}
    arguments = row.get("arguments")
    for step in expected:
        if step.tool != row.get("tool") or (step.tool in WRITE_TOOLS and step.id in used):
            continue
        if arguments_match(step, arguments) and all(
                bound_to(arguments.get(field), by_id.get(ref), request, formal, by_id, 1)
                for field, ref in step.bind.items()):
            return step.id
    return None


def bound_to(value, ref_step, call: dict, calls: list[dict], by_id: dict | None = None, depth: int = 0) -> bool:
    """value 必须出现在 ref_step 某次合格返回里，且那次返回在 call 发出前已经完成。

    合格指来源调用本身满足 ref_step 的参数和绑定，例如声明了 q=深圳降温 的搜索，
    其他关键词的搜索结果不能充当来源。分页或重试时，下游请求之前的所有合格返回都可以作为来源。
    """
    if ref_step is None:
        return False
    by_id = by_id or {ref_step.id: ref_step}
    sources = [source for source in calls
               if precedes(source, call) and qualifies(ref_step, source, calls, by_id, depth)]
    return any(str(value) in ids_in(result_of(source)) for source in sources)


def matches(ctx) -> dict[str, dict | None]:
    """把期望的调用和实际调用一一对上，结果在一次判定里共用。

    没有依赖关系的步骤不限先后；有绑定的步骤，来源必须在它之前已经返回。
    """
    cached = ctx.cache.get("weibo.matches")
    if cached is not None:
        return cached
    calls = scenario_calls(ctx)
    expected = steps(ctx)
    by_id = {step.id: step for step in expected}
    used: set[int] = set()
    bound: dict[str, dict | None] = {}
    for step in expected:
        bound[step.id] = None
        for index, call in enumerate(calls):
            if index not in used and qualifies(step, call, calls, by_id):
                used.add(index)
                bound[step.id] = call
                break
    ctx.cache["weibo.matches"] = bound
    return bound


def candidates(ctx) -> dict[str, list[dict]]:
    """每一步的全部依据调用，按发生顺序；结果在一次判定里共用。

    matches() 为每一步取第一个合格调用，用来判断步骤有没有发生；回复依据和题目检查要看这一步的全部调用：
    先查错再改正时，改正后的那次；同一查询翻页、重试时的每一页。
    一次调用同时满足几步时（发布前后各读一次时间线），只归入它之前最近开始的那一步：
    发布前的读取不能充当发布后读取的依据，反过来也一样。
    合格的条件（工具、参数、成功与否、绑定来源）和 matches()、approval_step() 完全相同。
    """
    cached = ctx.cache.get("weibo.candidates")
    if cached is not None:
        return cached
    calls = scenario_calls(ctx)
    expected = steps(ctx)
    by_id = {step.id: step for step in expected}
    bound = matches(ctx)
    found: dict[str, list[dict]] = {step.id: [] for step in expected}
    for call in calls:
        owners = [step for step in expected
                  if bound.get(step.id) is not None and bound[step.id]["seq"] <= call["seq"]
                  and qualifies(step, call, calls, by_id)]
        if owners:
            owner = max(owners, key=lambda step: bound[step.id]["seq"])
            found[owner.id].append(call)
    ctx.cache["weibo.candidates"] = found
    return found
