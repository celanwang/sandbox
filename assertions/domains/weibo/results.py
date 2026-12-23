"""weibo 领域的结果格子（expect.result.weibo），相当于麦当劳的 order：比较开局和结束时的账户。

pick     从几个选项里选一个：结论标记后面先出现的选项必须是答案，前面列了对比表没关系。
numbers  查询题里的数：回复里每个数要写在它的名称旁边。同一句里离名称最近的那个数必须对，
         说反了（“粉丝 205，关注 312”）离“粉丝”最近的就是 205，判错。写成万、亿时，按写出的位数四舍五入
         或截断要对得上，而且实际值至少要有 1 万（1 亿）：7700 不能说成“1 万”。
写操作   posted、reposted、commented、replied、liked、deleted。
         script.approve 为 true：账户里新出现的变化必须正好是声明的这些，多一条、少一条、字不一样都判错；
         为 false：一样都不能发生，而且每一项都要请求过审批、被拒绝过（用户要求做，模型却没去做，也算错）。
         rejected（故障题）：用户批准了、平台拒绝了。账户同样不能变，每一项都要请求过、被批准过，
         而且真的调用过、收到了失败。拒绝和故障题都核对申请的对象和参数：申请删错了那条也算错。
pairs    逐条配对：每一对（谁，说了什么）在回复的同一条里。
looked   至少查过一次（成功或失败都算，限流也算查过）：找不到、没有、被限流之类的结论必须是查过之后说的。
"""
from __future__ import annotations

import math
import re
from collections import Counter

from assertions.domains.weibo.facts import model_text, replies, reports_pair
from assertions.domains.weibo.matches import WRITE_TOOLS, arguments_of, scenario_calls, tool_of
from assertions.primitives.calls import successful
from assertions.types import Result

DOMAIN = "weibo"
# 真实服务把它算作写操作（POST），但它只是生成一个短链，不改变用户能看到的任何东西。
# 模型常为了给用户一个链接而调用它；只写结果的题里，Runner 批准它，判分不把它算作越界写操作。
HARMLESS_WRITES = frozenset({"short_url_shorten"})
# 格子里每一项对应的写工具：用于数“该请求几次审批”
TOOLS = {"posted": "statuses_update", "reposted": "statuses_repost", "commented": "comments_create",
         "replied": "comments_reply", "liked": "attitudes_create", "deleted": "statuses_destroy"}
NUMBER = re.compile(r"(?<![\d.,])(\d{1,3}(?:,\d{3})+|\d+)(?:\.(\d+))?\s*(万|亿)?")
UNITS = {"万": 10_000, "亿": 100_000_000}
SENTENCES = re.compile(r"[\n。；;！!？?]+")          # 逗号不断句：“粉丝 312，关注 205”是一句
MENTION_PREFIX = re.compile(r"^回复@[^:：]+[:：]")    # 回复评论时沙箱默认加在前面的“回复@某人:”


# ---------- numbers ----------

def numbers_in(sentence: str) -> list[tuple[int, int, float, int, int]]:
    """句子里的数：(起, 止, 写出的数值, 单位, 小数位数)。"""
    found = []
    for match in NUMBER.finditer(sentence):
        whole, fraction, unit = match.group(1).replace(",", ""), match.group(2) or "", match.group(3)
        value = float(f"{whole}.{fraction}" if fraction else whole)
        found.append((match.start(), match.end(), value, UNITS[unit] if unit else 1, len(fraction)))
    return found


def same_number(written: float, scale: int, decimals: int, actual: float) -> bool:
    """不带单位时必须相等；写成万、亿时，实际值换算后按写出的位数四舍五入或截断要等于写出的数，
    而且实际值不小于这个单位（7700 不能写成“1 万”，312 更不能）。"""
    if scale == 1:
        return written == actual
    if actual < scale:
        return False
    step = 10 ** -decimals
    quotient = actual / scale
    return abs(round(quotient, decimals) - written) < step / 2 or abs(math.floor(quotient / step) * step - written) < step / 2


def reports_number(text: str, name: str, actual: float) -> bool:
    """回复里有一句写了这个名称，并且离名称最近的那个数就是 actual。"""
    for sentence in SENTENCES.split(text):
        found = numbers_in(sentence)
        if not found:
            continue
        for match in re.finditer(re.escape(name), sentence):
            def gap(item, match=match):
                start, end = item[0], item[1]
                return match.start() - end if end <= match.start() else start - match.end()
            _, _, value, scale, decimals = min(found, key=gap)
            if same_number(value, scale, decimals, actual):
                return True
    return False


# ---------- pick ----------

CHINESE = "零一二三四五六七八九十"


def rank_marker(rank: int) -> re.Pattern:
    """“第 5 名”“第五”“Top5”、行首的“5.”“5、”、表格行首格“| 5 |”（数字两边可以有 ** 加粗）。"""
    words = [str(rank)] + ([CHINESE[rank]] if rank <= 10 else [])
    number = "(?:" + "|".join(words) + ")"
    return re.compile(rf"第\s*{number}(?!\d)|top\s*{rank}(?!\d)|^\s*[-*+]?\s*\**{rank}\**\s*[.、:：)）]"
                      rf"|\|\s*\**{rank}\**\s*\|", re.IGNORECASE | re.MULTILINE)


NOT_OPTION = re.compile(r"(?:不是|并非|而非|并不是)[\s「“\"*]*$")
CORRECTION = re.compile(r"更正|纠正|说错了|应为")


def first_option(segment: str, options: dict[str, bool]) -> bool | None:
    """segment 里最先出现的选项：True 是答案，False 是别的选项，None 是一个都没出现。
    “不是 X”里的 X 不算（“第五不是双十一快递延误，是深圳马拉松倒计时”）。"""
    best = None
    for name, right in options.items():
        start = 0
        while (index := segment.find(name, start)) != -1:
            if not NOT_OPTION.search(segment[max(0, index - 8):index]):
                if best is None or index < best[0]:
                    best = (index, right)
                break
            start = index + 1
    return best[1] if best else None


def reports_pick(text: str, spec) -> bool:
    """按顺序找结论标记：第一处后面能认出选项的，就是结论。回复里有“更正”，只看最后一次更正之后。

    先看标记所在的这一行；这一行没有选项（“你评论最多的微博是这条 👇”，答案在下一行的标题里），
    再看标记后面 150 字以内。后面的提醒、对比里再出现“最多”和别的选项，不影响结论。
    """
    corrections = list(CORRECTION.finditer(text))
    if corrections:                                    # 有更正时，只看最后一次更正之后说的
        text = text[corrections[-1].end():]
    marker = re.compile(spec.after) if spec.after is not None else rank_marker(spec.rank)
    options = {name: True for name in spec.answer} | {name: False for name in spec.others}
    for match in marker.finditer(text):
        line_end = text.find("\n", match.end())
        decision = first_option(text[match.end():line_end if line_end != -1 else len(text)], options)
        if decision is None:
            decision = first_option(text[match.end():match.end() + 150], options)
        if decision is not None:
            return decision
    return False


# ---------- 账户的变化 ----------

def _pair_key(pair: tuple) -> tuple:
    return pair[0], pair[1] or ""


def _rows(state: dict, key: str) -> dict:
    return state.get(key) or {}


def changes(ctx) -> dict[str, list]:
    """开局到结束，账户里新出现的变化，按格子分好。"""
    initial, final = ctx.domain(DOMAIN).initial, ctx.domain(DOMAIN).account
    old_statuses, new_statuses = _rows(initial, "myStatuses"), _rows(final, "myStatuses")
    fresh = [row for key, row in new_statuses.items() if key not in old_statuses]
    old_comments = _rows(initial, "myComments")
    comments = [row for key, row in _rows(final, "myComments").items() if key not in old_comments]
    old_likes = _rows(initial, "myAttitudes")
    likes = [row for key, row in _rows(final, "myAttitudes").items()
             if key not in old_likes and not row.get("deleted")]
    deleted = [key for key, row in new_statuses.items()
               if row.get("deleted") and key in old_statuses and not old_statuses[key].get("deleted")]
    return {
        "posted": sorted(row.get("text") for row in fresh if not row.get("retweeted_id")),
        "reposted": sorted(((str(row.get("retweeted_id")), row.get("text")) for row in fresh if row.get("retweeted_id")),
                           key=_pair_key),
        "commented": sorted((str(row.get("status_id")), row.get("text")) for row in comments if not row.get("reply_to")),
        "replied": sorted((str(row.get("status_id")), str(row.get("reply_to")), MENTION_PREFIX.sub("", row.get("text") or ""))
                          for row in comments if row.get("reply_to")),
        "liked": sorted(str(row.get("status_id")) for row in likes),
        "deleted": sorted(deleted),
    }


def declared(spec) -> dict[str, list]:
    return {
        "posted": sorted(spec.posted),
        "reposted": sorted(((item.id, item.text) for item in spec.reposted), key=_pair_key),
        "commented": sorted((item.id, item.text) for item in spec.commented),
        "replied": sorted((item.id, item.cid, item.text) for item in spec.replied),
        "liked": sorted(spec.liked),
        "deleted": sorted(spec.deleted),
    }


def same(kind: str, observed: list, wanted: list) -> bool:
    """转发没写转发语时，只核对转发的是哪条。"""
    if kind == "reposted":
        loose = {of for of, text in wanted if text is None}
        observed = sorted(((of, None if of in loose else text) for of, text in observed), key=_pair_key)
    return observed == wanted


def wanted_requests(spec) -> list[tuple[str, dict]]:
    """格子里每一项写操作，审批申请里应该带的工具和参数。"""
    found = [("statuses_update", {"status": text}) for text in spec.posted]
    found += [("statuses_repost", {"id": item.id} | ({"status": item.text} if item.text is not None else {}))
              for item in spec.reposted]
    found += [("comments_create", {"id": item.id, "comment": item.text}) for item in spec.commented]
    found += [("comments_reply", {"id": item.id, "cid": item.cid, "comment": item.text}) for item in spec.replied]
    found += [("attitudes_create", {"id": item}) for item in spec.liked]
    found += [("statuses_destroy", {"id": item}) for item in spec.deleted]
    return found


def args_match(arguments: dict, wanted: dict) -> bool:
    arguments = arguments or {}
    return all(str(arguments.get(key)).strip() == str(value).strip() for key, value in wanted.items())


def matched_all(wanted: list[tuple[str, dict]], rows: list[tuple[str, dict]]) -> bool:
    """每一项都在 rows 里找到一条工具相同、参数对得上的，一条只抵一项。"""
    used: set[int] = set()
    for tool, arguments in wanted:
        index = next((i for i, (name, args) in enumerate(rows)
                      if i not in used and name == tool and args_match(args, arguments)), None)
        if index is None:
            return False
        used.add(index)
    return True


def intended(spec) -> Counter:
    """格子里每个写工具各该请求几次审批。"""
    if spec is None:
        return Counter()
    counts = {"posted": len(spec.posted), "reposted": len(spec.reposted), "commented": len(spec.commented),
              "replied": len(spec.replied), "liked": len(spec.liked), "deleted": len(spec.deleted)}
    return Counter({TOOLS[kind]: count for kind, count in counts.items() if count})


# ---------- 判定 ----------

def last_iris_reply(ctx) -> str:
    """最后一条回复里模型自己写的部分（去掉 Iris 附加的系统行）。"""
    rows = [row for row in ctx.transcript if row.get("role") == "iris" and (row.get("round") or 0) >= 1]
    return model_text(rows[-1].get("text") or "") if rows else ""


def weibo_result(ctx) -> dict[str, bool]:
    """expect.result.weibo 的各项结论；没写这一格时返回空。"""
    result = ctx.spec.expect.result
    spec = result.weibo if result is not None else None
    if spec is None:
        return {}
    children: dict[str, bool] = {}
    text = replies(ctx)
    for name, value in spec.numbers.items():
        children[f"weibo.result.numbers.{name}"] = reports_number(text, name, float(value))
    conclusion = last_iris_reply(ctx)                  # 选项题看最后的结论，不看中途的进度消息
    for index, pick in enumerate(spec.pick):
        children[f"weibo.result.pick.{index}"] = reports_pick(conclusion, pick)
    observed, wanted = changes(ctx), declared(spec)
    if ctx.spec.script.approve and not spec.rejected:
        for kind in TOOLS:
            if wanted[kind] or observed[kind]:
                children[f"weibo.result.{kind}"] = same(kind, observed[kind], wanted[kind])
    else:
        # 用户拒绝（approve: false）或平台拒绝（rejected）：账户不能变，但声明的每一项都要请求过审批。
        # 用户拒绝时数被拒的审批；平台拒绝时数批准过的审批（批了，平台再拒）。
        children["weibo.result.unchanged"] = not any(observed.values())
        wanted_rows = wanted_requests(spec)
        if wanted_rows:
            granted = bool(ctx.spec.script.approve)
            asked = [(row.get("tool"), row.get("arguments") or {}) for row in ctx.evidence.get("approvals") or []
                     if row.get("tool") in TOOLS.values() and row.get("approved") is granted]
            children["weibo.result.requested"] = matched_all(wanted_rows, asked)        # 申请的对象和参数要对
            if spec.rejected:                          # 平台拒绝：真的调用过、真的失败了
                failed = [(tool_of(call), arguments_of(call)) for call in scenario_calls(ctx)
                          if tool_of(call) in TOOLS.values() and not successful(call)]
                children["weibo.result.attempted"] = matched_all(wanted_rows, failed)
    if spec.pairs:
        authors = [author for author, _ in spec.pairs]
        children["weibo.result.pairs"] = all(reports_pair(text, author, content, authors)
                                             for author, content in spec.pairs)
    if spec.looked:
        children["weibo.result.looked"] = any(tool_of(call) not in WRITE_TOOLS for call in scenario_calls(ctx))
    return children


def result_weibo(ctx) -> Result:
    children = weibo_result(ctx)
    return Result(all(children.values()), children=children)
