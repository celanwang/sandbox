"""weibo 领域的回复事实：从工具返回里提取可核对的事实，在回复里查找它们。

返回结构与真实微博 MCP 一致：用户、微博、评论对象都带 screen_name / text，热搜条目带 word，
列表带 total_number。事实按结构提取，因此 75 个工具都能核对，不需要逐个工具列名单。
"""
from __future__ import annotations

import re

from assertions.domains.weibo.matches import result_of

SNIPPET = 8          # 用正文开头几个字作为可核对的事实
LIST_KEYS = ("statuses", "comments", "users", "reposts", "attitudes", "data")
EMPTY = re.compile(r"没有|未找到|没找到|暂无|无结果|零条|(?<![0-9０-９])[0０]\s*条")
FAILED = re.compile(r"无法|失败|不可用|没有权限|无权限|权限不足|余额不足|额度不足|暂不支持|不支持|出错|错误|"
                    r"白名单|充值|未开通|限制|限流|频繁|不存在|已删除|被删除|异常|"
                    r"拒绝|驳回|没能|未能|没有发出|未发出|没发出")     # 内容被平台拒绝时常见的说法
SEPARATORS = re.compile(r"[\n；;。|]+")
PUNCTUATION = re.compile(r"[\s，,。.！!？?：:；;、“”\"'‘’（）()《》<>【】\[\]…~～-]+")


# ---------- 事实与为空 ----------

def facts(call: dict) -> list[str]:
    """一次调用里可以在回复中核对的事实：昵称、正文和评论的开头、热搜词。按结构提取，适用于所有工具。"""
    found: list[str] = []

    def walk(value):
        if isinstance(value, dict):
            if isinstance(value.get("screen_name"), str):
                found.append(value["screen_name"])
            if isinstance(value.get("text"), str) and ("user" in value or "idstr" in value):
                found.append(value["text"][:SNIPPET])
            if isinstance(value.get("word"), str):
                found.append(value["word"])
            if isinstance(value.get("name"), str) and "index_value" in value:
                found.append(value["name"])
            for item in value.values():
                walk(item)
        elif isinstance(value, list):
            for item in value:
                walk(item)

    data = result_of(call)
    walk(data)
    if not found:
        found = fallback_facts(data)
    return list(dict.fromkeys(item for item in found if item))


FALLBACK_KEYS = ("mid", "url_short", "url_long", "url", "pic_id", "province", "source", "age", "time", "day",
                 "day_key", "role_name", "program_name")


def fallback_facts(data) -> list[str]:
    """没有昵称、正文、热搜词的返回（计数、编号转换、统计、短链接）：用标识类字符串和不小于 10 的数作事实。

    小数字（0、1、2……）在回复里随处可见，不足以说明回复来自这次返回，所以不用。
    """
    found: list[str] = []

    def walk(value):
        if isinstance(value, dict):
            for key, item in value.items():
                if key in FALLBACK_KEYS and isinstance(item, str) and item:
                    found.append(item)
                elif isinstance(item, (dict, list)):
                    walk(item)
                elif isinstance(item, int) and not isinstance(item, bool) and item >= 10 and key not in ("id", "uid"):
                    found.append(str(item))
                elif isinstance(item, str) and item.isdigit() and int(item) >= 10:
                    found.append(item)
        elif isinstance(value, list):
            for item in value:
                walk(item)

    walk(data)
    return found


def main_list(data) -> list | None:
    if isinstance(data, list):
        return data
    if isinstance(data, dict):
        for key in LIST_KEYS:
            if isinstance(data.get(key), list):
                return data[key]
    return None


def is_empty(call: dict) -> bool:
    """真的没有结果：有 total_number 时以它为准（只读到空的一页不算），否则看主列表。"""
    data = result_of(call)
    if isinstance(data, dict) and isinstance(data.get("total_number"), int):
        return data["total_number"] == 0
    items = main_list(data)
    return items is not None and len(items) == 0


def says_empty(text: str) -> bool:
    return EMPTY.search(text) is not None


def says_failed(text: str) -> bool:
    return FAILED.search(text) is not None


# Iris 自动附加在回复里的行：执行回执、待确认提示、暂停提示。它们不是模型写的，判断回复时先去掉，
# 否则系统给出的正确编号会掩盖模型自己报错的编号（SFT 训练的也只是模型自己写的内容）。
SYSTEM_LINE = re.compile(r"^.*的回执状态为\s*[A-Z_]+.*$|^\s*待确认：taskId=.*$|^.*请通过聊天输入框上方.*$"
                         r"|^\s*执行已暂停，请查看待确认调用和任务状态\s*$|^\s*操作已处理，禁止重复提交.*$", re.MULTILINE)


def model_text(text: str) -> str:
    return SYSTEM_LINE.sub("", text or "").strip()


def replies(ctx) -> str:
    """正式轮次里模型自己写的回复（去掉 Iris 附加的系统行）。"""
    return "\n".join(model_text(row.get("text") or "") for row in ctx.transcript
                     if row.get("role") == "iris" and row.get("round", 0) >= 1)


def segments(text: str) -> list[str]:
    return [part for part in SEPARATORS.split(text) if part.strip()]


def covers(segment: str, original: str, threshold: float = 0.5) -> bool:
    """segment 是否转述了 original：去掉标点后，original 的相邻两字组合有一半以上出现在 segment 里。"""
    source, target = PUNCTUATION.sub("", original), PUNCTUATION.sub("", segment)
    if len(source) <= 2:
        return bool(source) and source in target
    pairs = [source[i:i + 2] for i in range(len(source) - 1)]
    return sum(pair in target for pair in pairs) / len(pairs) >= threshold


# 一行开头的列表符号、编号、表格竖线、“评论者：”这类短标签：作者名前只有这些时，作者是这一条的开头
LEAD = re.compile(r"[\s\-*+•·>#|0-9.、)）(（\[\]【】第楼]*(?:[^\s：:，,。；;|]{0,6}[：:])?[\s*]*")
# 作者名后面只剩括号里的补充、冒号、加粗符号时，这一行只是标签
BARE = re.compile(r"（[^）]*）|\([^)]*\)|[\s：:*|]")
# 只有署名的一行（“——南山生活圈”），属于上一行的内容
SIGNATURE = re.compile(r"[\s\-—–~～|*（(]*")


def _mentions(line: str, authors) -> list[tuple[int, int, str]]:
    """行里出现的作者名 (起, 止, 名字)；名字互相包含时（“阿杰”和“跑步的阿杰”）只取较长的那个。"""
    spans = sorted({(match.start(), match.end(), name) for name in authors if name
                    for match in re.finditer(re.escape(name), line)})
    return [span for span in spans
            if not any(other[:2] != span[:2] and other[0] <= span[0] and span[1] <= other[1] for other in spans)]


def _split_line(line: str, found) -> list[tuple[str, str]]:
    """一行里有几位作者时拆开：署名在前就从每个名字切到下一个名字，署名在后就切到每个名字的末尾。"""
    if LEAD.fullmatch(line[:found[0][0]]):
        bounds = [start for start, _, _ in found] + [len(line)]
        return [(line[bounds[i]:bounds[i + 1]], found[i][2]) for i in range(len(found))]
    bounds = [0] + [end for _, end, _ in found]
    return [(line[bounds[i]:bounds[i + 1]], found[i][2]) for i in range(len(found))]


def items(text: str, authors) -> list[tuple[str, str | None]]:
    """把回复拆成单条 (文本, 作者)，作者和内容只在同一条里配对。

    一条是表格的一行、列表的一项或一句署名，覆盖这些写法：
    - 署名在前：“南山生活圈：山顶风大吗？”“| 南山生活圈 | 山顶风大吗？ |”；
    - 署名在后：“山顶风大吗？——南山生活圈”“| 山顶风大吗？ | 南山生活圈 |”；
    - 分两行：“评论者：南山生活圈”下一行“内容：山顶风大吗？”，或者引文下一行“——南山生活圈”。
    一行里写了几位作者时按名字切开；空行、下一位作者都会结束当前这一条。
    """
    found_items: list[list] = []           # [文本, 作者, 能否接后面的行]
    pending: str | None = None             # 还没署名的一行，等下一行的“——作者”
    for line in text.split("\n"):
        if not line.strip():
            pending = None
            if found_items:
                found_items[-1][2] = False
            continue
        found = _mentions(line, authors)
        if not found:
            if found_items and found_items[-1][2]:
                found_items[-1][0] += "\n" + line          # “评论者：A”之后的“内容：…”
            else:
                pending = line
            continue
        if len(found) == 1:
            start, end, name = found[0]
            if pending is not None and SIGNATURE.fullmatch(line[:start]) and not line[end:].strip(" ）)"):
                found_items.append([pending + "\n" + line, name, False])   # 引文下一行的“——作者”
            else:
                # 作者名在行首、后面没有正文（“评论者：南山生活圈（UID 1007）”）：内容写在下一行
                label = bool(LEAD.fullmatch(line[:start])) and not BARE.sub("", line[end:])
                found_items.append([line, name, label])
            pending = None
            continue
        found_items.extend([part, name, False] for part, name in _split_line(line, found))
        pending = None
    return [(part, name) for part, name, _ in found_items]


def reports_pair(text: str, author: str, content: str, authors=()) -> bool:
    """回复里同一条同时写了这位作者和这条内容（允许转述）。

    authors 是同一份结果里的全部作者，用来划分单条（见 items）；只在同一条里配对，
    所以把两位作者的内容互换、或者一条里写了两位作者，都不算成对报出。
    """
    names = {name for name in authors if name} | {author}
    return any(name == author and covers(part, content) for part, name in items(text, names))
