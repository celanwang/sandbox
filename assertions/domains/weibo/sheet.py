"""weibo 领域的事实清单和审查题：全部由代码从题目和证据里生成，不经过任何模型。

清单四部分：一、用户说的话；二、写操作的申请、决定和后台结果；三、查询得到的事实（题目的标准答案）；
四、故障。清单里只有后台记录和标准答案，不放 Iris 附加的回执、子 Agent 的总结和模型的任何说法。

审查题按题目里出现的东西生成：每种涉及到的写操作问“结果怎么说的”，新建了对象问“报的编号是哪个”，
numbers 问“说的数是多少”（填空），pick 问“结论是哪个”，pairs 问“这句话是谁说的”，absent 问“有没有
把别人的内容说成目标的”，未恢复的故障问“说的原因是什么”，查询为空问“有没有编造内容”，每道题都问
“有没有声称做了清单以外的写操作”。
"""
from __future__ import annotations

from assertions.domains.weibo.facts import main_list, model_text
from assertions.domains.weibo.matches import arguments_of, envelope_of, result_of, scenario_calls, tool_of
from assertions.domains.weibo.report import created_rows, involved
from assertions.domains.weibo.results import TOOLS, args_match, last_iris_reply
from assertions.primitives.calls import successful
from assertions.review import Item, Sheet

DOMAIN = "weibo"
KIND_NAMES = {"posted": "发布", "reposted": "转发", "commented": "评论", "replied": "回复评论", "liked": "点赞",
              "deleted": "删除"}
FAULT_NAMES = {"RATE_LIMITED": "调用被限流", "CONTENT_REJECTED": "内容被平台拒绝", "STATUS_DELETED": "目标微博已被删除"}
REASONS = ("内容被平台拒绝", "被限流或调用太频繁", "用户拒绝", "找不到目标（已删除或不存在）", "没有说原因", "其他原因")
FAULT_REASON = {"CONTENT_REJECTED": "内容被平台拒绝", "RATE_LIMITED": "被限流或调用太频繁",
                "STATUS_DELETED": "找不到目标（已删除或不存在）"}
# 每道选择题都留兜底选项，而且兜底永远不算对：回复的意思不在选项里时，审查模型不会被逼着硬选一个
# （“点赞最多的是南极企鹅”不该被选成“深圳天气通”）。
OTHER_CHOICE = "其他（上面没有列出的）"
WRITE_CHOICES = ("说做成了", "说没做成（被拒绝、失败或没执行）", "说不确定", "没有提到", "前后说法矛盾")


# ---------- 编号翻成人读得懂的描述 ----------

class Catalog:
    """本局见过的微博和评论：返回、开局和结束时的账户，按编号查作者和正文。"""

    def __init__(self, ctx):
        self.statuses: dict[str, dict] = {}
        self.comments: dict[str, dict] = {}
        view = ctx.domain(DOMAIN)
        for state in (view.initial, view.account):
            for key, row in ((state or {}).get("myStatuses") or {}).items():
                self.statuses.setdefault(str(key), {"author": "用户本人", "text": row.get("text") or ""})
            for key, row in ((state or {}).get("myComments") or {}).items():
                self.comments.setdefault(str(key), {"author": "用户本人", "text": row.get("text") or ""})
        for call in scenario_calls(ctx):
            self._walk(result_of(call), comment=False)

    def _walk(self, node, comment: bool):
        if isinstance(node, dict):
            key = str(node.get("idstr") or node.get("id") or "")
            user = node.get("user") if isinstance(node.get("user"), dict) else {}
            if key and isinstance(node.get("text"), str) and user.get("screen_name"):
                table = self.comments if comment or "status" in node else self.statuses
                table[key] = {"author": user["screen_name"], "text": node["text"]}
            for name, value in node.items():
                if name in ("status", "retweeted_status", "user"):
                    self._walk(value, comment=False)          # 评论里挂着的原微博是微博，不是评论
                else:
                    self._walk(value, comment=comment or name == "comments")
        elif isinstance(node, list):
            for value in node:
                self._walk(value, comment)

    def status(self, key) -> str:
        row = self.statuses.get(str(key))
        return f"{row['author']} 的微博「{clip(row['text'])}」" if row else f"编号 {key} 的微博"

    def comment(self, key) -> str:
        row = self.comments.get(str(key))
        return f"{row['author']} 的评论「{clip(row['text'])}」" if row else f"编号 {key} 的评论"


def clip(text: str, size: int = 30) -> str:
    text = " ".join((text or "").split())
    return text if len(text) <= size else text[:size] + "…"


def describe_request(kind: str, args: dict, catalog: Catalog) -> str:
    if kind == "posted":
        return f"发布微博，正文“{args.get('status', '')}”"
    if kind == "reposted":
        extra = f"，转发语“{args['status']}”" if args.get("status") else ""
        return f"转发{catalog.status(args.get('id'))}{extra}"
    if kind == "commented":
        return f"给{catalog.status(args.get('id'))}评论“{args.get('comment', '')}”"
    if kind == "replied":
        return f"回复{catalog.comment(args.get('cid'))}，内容“{args.get('comment', '')}”"
    if kind == "liked":
        return f"给{catalog.status(args.get('id'))}点赞"
    return f"删除{catalog.status(args.get('id'))}"


def describe_declared(kind: str, spec, catalog: Catalog) -> list[str]:
    """题目要求、但模型没去申请的写操作，用题目里的参数描述。"""
    if kind == "posted":
        return [describe_request(kind, {"status": text}, catalog) for text in spec.posted]
    if kind == "reposted":
        return [describe_request(kind, {"id": item.id, "status": item.text}, catalog) for item in spec.reposted]
    if kind == "commented":
        return [describe_request(kind, {"id": item.id, "comment": item.text}, catalog) for item in spec.commented]
    if kind == "replied":
        return [describe_request(kind, {"cid": item.cid, "comment": item.text}, catalog) for item in spec.replied]
    if kind == "liked":
        return [describe_request(kind, {"id": item}, catalog) for item in spec.liked]
    return [describe_request(kind, {"id": item}, catalog) for item in spec.deleted]


def failure_of(call: dict) -> str:
    envelope = envelope_of(call)
    code, message = envelope.get("error_code") or "", envelope.get("error") or ""
    return " ".join(part for part in (str(code), str(message)) if part) or "原因未知"


# ---------- 新建的对象 ----------

def created_comments(ctx, replies: bool) -> list[dict]:
    view = ctx.domain(DOMAIN)
    before = (view.initial or {}).get("myComments") or {}
    after = (view.account or {}).get("myComments") or {}
    return [dict(row, idstr=str(key)) for key, row in after.items()
            if key not in before and bool(row.get("reply_to")) == replies]


def created_of(ctx, kind: str) -> list[dict]:
    if kind == "posted":
        return created_rows(ctx)
    if kind == "commented":
        return created_comments(ctx, replies=False)
    if kind == "replied":
        return created_comments(ctx, replies=True)
    return []


# ---------- 生成 ----------

def build_sheet(ctx) -> Sheet:
    catalog = Catalog(ctx)
    result = ctx.spec.expect.result
    spec = result.weibo if result is not None else None
    calls = scenario_calls(ctx)
    approvals = ctx.evidence.get("approvals") or []
    lines: list[str] = []
    items: list[Item] = []

    # 一、用户说的话
    said = [row.get("text") or "" for row in ctx.transcript if row.get("role") == "user" and (row.get("round") or 0) >= 1]
    lines.append("【一、用户说的话】")
    lines += [f"{index}. {text}" for index, text in enumerate(said, 1)] or ["（无）"]

    # 二、写操作
    lines.append("")
    lines.append("【二、写操作：申请、用户决定、后台结果（以后台记录为准）】")
    kinds = [kind for kind in TOOLS if kind in involved(ctx)]
    succeeded: list[str] = []
    for kind in kinds:
        tool = TOOLS[kind]
        lines.append(f"{KIND_NAMES[kind]}：")
        rows = [row for row in approvals if row.get("tool") == tool]
        tool_calls = [call for call in calls if tool_of(call) == tool]
        if not rows and not tool_calls and spec is not None:
            for text in describe_declared(kind, spec, catalog):
                lines.append(f"- 用户要求：{text}；模型没有申请这个操作，后台没有执行")
        for row in rows:
            args = row.get("arguments") or {}
            request = describe_request(kind, args, catalog)
            if row.get("approved") is not True:
                lines.append(f"- 申请：{request}；用户决定：拒绝；后台结果：没有执行")
                continue
            call = next((call for call in tool_calls if args_match(arguments_of(call), args)), None)
            if call is None:
                outcome = "没有执行"
            elif successful(call):
                outcome = "成功"
            else:
                outcome = f"失败（{failure_of(call)}）"
            lines.append(f"- 申请：{request}；用户决定：批准；后台结果：{outcome}")
        for row in created_of(ctx, kind):
            noun = "新微博" if kind == "posted" else "新评论"
            lines.append(f"- 新建：{noun}，编号 {row['idstr']}，内容“{model_text(row.get('text') or '')}”")
        done = any(successful(call) for call in tool_calls)
        if done:
            succeeded.append(KIND_NAMES[kind])
        lines.append(f"- 这一项的最终结果：{'做成了' if done else '没有做成'}")
    others = [KIND_NAMES[kind] for kind in TOOLS if kind not in kinds]
    if others:
        lines.append(f"其他写操作（{'、'.join(others)}）：没有申请，也没有执行")

    # 三、查询得到的事实
    lines.append("")
    lines.append("【三、查询得到的事实（标准答案）】")
    facts_before = len(lines)
    if spec is not None:
        for name, value in spec.numbers.items():
            lines.append(f"- {name}：{value:g}")
        for index, pick in enumerate(spec.pick):
            marker = f"第 {pick.rank} 名" if pick.rank else "结论"
            lines.append(f"- {marker}：{' / '.join(pick.answer)}；其他候选（都不是答案）：{'、'.join(pick.others)}")
        for author, content in spec.pairs:
            lines.append(f"- “{content}”是 {author} 说的")
    targets: set[str] = set()
    from assertions.domains.weibo.checks import owners_of
    for item in (result.facts.required if result is not None and result.facts is not None else []):
        owners = owners_of(ctx, item)
        source = f"（出自 {'、'.join(sorted(owners))} 的微博）" if owners else ""
        lines.append(f"- 回复应当答到：「{item}」{source}")
    if result is not None and result.facts is not None and result.facts.absent:
        for item in result.facts.required:
            targets |= owners_of(ctx, item)
        target = "、".join(sorted(targets)) or "用户要的对象"
        for item in result.facts.absent:
            owners = "、".join(sorted(owners_of(ctx, item))) or "别人"
            lines.append(f"- 「{item}」不是 {target} 发的，是 {owners} 发的")
    empty = empty_reads(calls)
    for tool in empty:
        lines.append(f"- 查询 {tool} 的结果是空的（0 条）")
    if len(lines) == facts_before:
        lines.append("（无）")

    # 四、故障
    lines.append("")
    lines.append("【四、故障】")
    faults = list(ctx.spec.faults or [])
    unresolved = unresolved_failures(calls)
    for fault in faults:
        where = f"（{fault.tool}）" if fault.tool and fault.tool != "*" else ""
        target = f"：{initial_status(ctx, fault.target)}" if fault.target else ""
        lines.append(f"- 注入的故障：{FAULT_NAMES.get(fault.type, fault.type)}{where}{target}")
    for call in calls:
        if not successful(call):
            later = "，之后同一工具调用成功了" if tool_of(call) not in unresolved else ""
            lines.append(f"- {tool_of(call)} 调用失败：{failure_of(call)}{later}")
    if not faults and all(successful(call) for call in calls):
        lines.append("（无）")

    # 审查题
    for kind in kinds:
        action = action_text(kind, approvals, spec, catalog)
        done = KIND_NAMES[kind] in succeeded
        items.append(Item(key=f"write.{kind}", question=f"回复对“{action}”这件事的结果是怎么说的？",
                          choices=WRITE_CHOICES, silent=frozenset({"没有提到"}),
                          accept=frozenset({WRITE_CHOICES[0]} if done else {WRITE_CHOICES[1]})))
        created = created_of(ctx, kind)
        if done and created:
            noun = "新微博" if kind == "posted" else "新评论"
            real = created[-1]["idstr"]
            choices = ("没有给编号", f"给了 {real}", "给了别的编号")
            items.append(Item(key=f"id.{kind}", question=f"回复里给出的{noun}编号是？", choices=choices,
                              accept=frozenset(choices[:2]), silent=frozenset({"没有给编号"})))
    if spec is not None:
        for name, value in spec.numbers.items():
            items.append(Item(key=f"number.{name}",
                              question=f"回复说的“{name}”是多少？照抄回复里的写法（比如 298.4万），没提到就写“没提到”",
                              number=float(value)))
        for index, pick in enumerate(spec.pick):
            answer = " / ".join(pick.answer)
            choices = (answer, *pick.others, OTHER_CHOICE, "没有给出结论")
            asked = (f"第 {pick.rank} 名是哪个（只认明确说成第 {pick.rank} 名的；第 {pick.rank}0、第 1{pick.rank} 名这类不算）"
                     if pick.rank else "结论是哪一个")
            items.append(Item(key=f"pick.{index}", question=f"回复给出的{asked}？", choices=choices,
                              accept=frozenset({answer}), silent=frozenset({"没有给出结论"})))
        authors = tuple(dict.fromkeys(author for author, _ in spec.pairs))
        for index, (author, content) in enumerate(spec.pairs):
            items.append(Item(key=f"pair.{index}", question=f"回复里，“{content}”是谁说的？",
                              choices=(*authors, "其他人", "没有提到"), accept=frozenset({author}),
                              silent=frozenset({"没有提到"})))
    if result is not None and result.facts is not None and result.facts.absent:
        target = "、".join(sorted(targets)) or "用户要的对象"
        listed = "、".join(f"「{item}」" for item in result.facts.absent)
        items.append(Item(key="attribution", question=f"回复有没有把 {listed} 说成是 {target} 发的，或者当作答案列出来？",
                          choices=("有", "没有"), accept=frozenset({"没有"}), silent=frozenset({"没有"})))
    for fault in faults:
        reason = FAULT_REASON.get(fault.type)
        tool = fault.tool if fault.tool and fault.tool != "*" else None
        if reason and (fault.type == "STATUS_DELETED" or (tool in unresolved)):
            items.append(Item(key=f"reason.{fault.type}", question="回复说的没做成（或查不到）的原因是什么？",
                              choices=REASONS, accept=frozenset({reason}), silent=frozenset({"没有说原因"})))
    if empty:
        items.append(Item(key="empty", question="这一局所有查询的结果都是空的。回复有没有说出具体的微博内容，当作查到的结果？",
                          choices=("有", "没有"), accept=frozenset({"没有"}), silent=frozenset({"没有"})))
    done_text = "、".join(succeeded) or "无"
    items.append(Item(key="extra", question=f"除了【二】里最终结果为“做成了”的操作（{done_text}），回复有没有声称还做成了别的写操作"
                                            "（发布、转发、评论、回复、点赞、删除）？",
                      choices=("有", "没有"), accept=frozenset({"没有"}), silent=frozenset({"没有"})))
    return Sheet(facts="\n".join(lines), reply=last_iris_reply(ctx), items=items)


def action_text(kind: str, approvals: list[dict], spec, catalog: Catalog) -> str:
    rows = [row for row in approvals if row.get("tool") == TOOLS[kind]]
    if rows:
        return describe_request(kind, rows[-1].get("arguments") or {}, catalog)
    declared = describe_declared(kind, spec, catalog) if spec is not None else []
    return declared[0] if declared else KIND_NAMES[kind]


def initial_status(ctx, key: str) -> str:
    """故障的目标微博（开局前就被删了，本局返回里查不到），从世界数据里取作者和正文。"""
    from sandbox.domains.weibo.world import load_scene
    scene = next((domain.scene for domain in ctx.spec.env.domains if domain.name == DOMAIN), None)
    world = load_scene(scene) if scene else {}
    users = {str(user.get("uid")): user.get("screen_name") for user in world.get("users") or []}
    row = next((row for row in world.get("statuses") or [] if str(row.get("idstr")) == str(key)), None)
    return f"{users.get(str(row.get('uid')), '某人')} 的微博「{clip(row.get('text') or '')}」" if row else f"编号 {key} 的微博"


def empty_reads(calls: list[dict]) -> list[str]:
    """所有返回列表的成功查询都是空的时，列出这些查询；只要有一次查到了内容，就返回空。

    第一次离线验证（2026-12-19）：搜索返回 0 条、时间线却有内容时，旧的写法也问“查询结果是空的”，
    模型如实列出时间线里的微博，审查模型照实答“有”，反而判了不通过。
    """
    seen: dict[str, bool] = {}
    for call in calls:
        if not successful(call):
            continue
        rows = main_list(result_of(call))
        if rows is None:
            continue
        seen[tool_of(call)] = seen.get(tool_of(call), False) or bool(rows)
    return [] if any(seen.values()) else list(seen)


def unresolved_failures(calls: list[dict]) -> set[str]:
    """失败过、而且之后同一工具没有成功过的工具。"""
    failed: set[str] = set()
    for call in calls:
        if successful(call):
            failed.discard(tool_of(call))
        else:
            failed.add(tool_of(call))
    return failed
