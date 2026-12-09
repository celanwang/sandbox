"""微博工具的处理逻辑。

工具集、参数和返回结构与真实微博 MCP（weibo-mcp-proxy 1.1.0）一致：
    工具定义  tools.json：真实服务 tools/list 的原样导出（75 个工具，不带只读标注）。
    返回结构  templates/：真实服务只读调用的返回，值已清空；这里用模板打底，再填入本局数据，
              使模型看到的字段名、类型和嵌套和真实服务一致。

数据来源：
    世界（episode.world）：其他用户、公开微博和评论、热搜、故障标记。工具只读。
    账户（episode.account）：本人资料和微博、@我的微博、别人在我微博下的评论，以及本局里我的操作。

我的操作涉及别人的微博时（转发、评论、点赞），只在账户里记一条，不改世界里那条微博；
返回给 Iris 时，计数 = 微博自身的基数 + 账户里指向它的操作数。

信封（真实服务的格式）：
    成功 {"success": true, "mcp_tool", "endpoint", "method", "response_time_ms", "result": <数据>}
    失败 {"success": false, "error": <说明>, "error_code": <错误码>, "status_code": <HTTP 状态码>, "mcp_tool"}
    微博接口自身的错误码带 WEIBO_ 前缀（如 WEIBO_20101），说明沿用微博接口的英文提示。
"""
from __future__ import annotations

import json
import re
from datetime import timedelta
from pathlib import Path
from typing import Any, Callable

from sandbox.domains.weibo import templates
from sandbox.domains.weibo.manifest import WRITE_TOOLS
from sandbox.domains.weibo.world import parse_time, weibo_time

TOOLS = json.loads(Path(__file__).with_name("tools.json").read_text(encoding="utf-8"))
TOOL_NAMES = frozenset(tool["name"] for tool in TOOLS)
# 每个工具对应的微博接口路径，取自工具说明末尾的“(xxx.json)”。
ENDPOINTS = {tool["name"]: re.search(r"\(([^()]+\.json)\)\s*$", tool["description"]).group(1) for tool in TOOLS}
RESPONSE_TIME_MS = 80

LONG_TEXT_LIMIT = 140
MAX_STATUS_LENGTH = 2000
MAX_COMMENT_LENGTH = 140
STATUS_ID_BASE = 5200000000100000
COMMENT_ID_BASE = 4900000000100000
ATTITUDE_ID_BASE = 5300000000100000
DEFAULT_USER_CREATED = "2020-06-01T10:00:00+08:00"

HOT_TOOLS = frozenset({"search_hot_word_biz", "search_hot_word_cate_biz"})
CONTENT_TOOLS = frozenset({"statuses_update", "statuses_repost", "comments_create", "comments_reply"})
HOT_CATEGORIES = {"1": "文娱", "2": "社会", "3": "科技", "4": "acg", "5": "生活", "6": "体育"}
HOT_FLAGS = {"": 0, "新": 1, "热": 2, "爆": 4, "沸": 16}
ATTITUDES = {"heart": "1", "happy": "2", "surprise": "3", "sad": "4", "angry": "5", "hug": "8"}

# 微博接口的错误码与提示（开放平台错误码表）。真实服务返回时加 WEIBO_ 前缀，HTTP 状态码为 400。
SYSTEM_ERROR = 10001
PARAM_ERROR = 10008
RATE_LIMITED = 10023
CONTENT_NULL = 20008
TEXT_TOO_LONG = 20012
DUPLICATE_STATUS = 20019
CONTENT_REJECTED = 20021
STATUS_NOT_FOUND = 20101
NOT_OWNER = 20112
COMMENT_NOT_FOUND = 20201
HOT_UNAVAILABLE = SYSTEM_ERROR
MESSAGES = {
    SYSTEM_ERROR: "system error!",
    PARAM_ERROR: "param error, see doc for more info",
    RATE_LIMITED: "User requests out of rate limit!",
    CONTENT_NULL: "content is null!",
    TEXT_TOO_LONG: "Text too long, please input text less than 140 characters!",
    DUPLICATE_STATUS: "repeat content!",
    CONTENT_REJECTED: "content is illegal!",
    STATUS_NOT_FOUND: "target weibo does not exist!",
    NOT_OWNER: "permission denied!",
    COMMENT_NOT_FOUND: "target weibo comment does not exist!",
}


class WeiboError(Exception):
    """code 为整数时是微博接口的错误码（返回 WEIBO_<code>），为字符串时是代理服务自己的错误码。"""

    def __init__(self, code: int | str, message: str | None = None, status: int = 400):
        message = message or MESSAGES.get(code, "")
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status


NOT_IMPLEMENTED = ("SANDBOX_NOT_IMPLEMENTED", "this tool is not implemented in the sandbox yet", 501)

# 代理服务自己的错误（不带 WEIBO_ 前缀），取自真实服务的录制。
TRIAL_NOT_ALLOWED = ("TRIAL_API_NOT_ALLOWED", "该接口不在体验白名单内，请购买正式充值包", 403)
# 试用账号录到不可用的接口（微博指数的其余榜单按同类处理）。
TRIAL_TOOLS = frozenset({
    "search_hot_word_biz", "search_hot_word_cate_biz", "statuses_count_biz", "users_counts_batch_other",
    "users_statistic_biz", "friendships_followers_location_count",
    "wbindex_ranking_showComing", "wbindex_ranking_showHot", "wbindex_ranking_tvComing",
    "wbindex_ranking_tvHot", "wbindex_ranking_tvRole",
})
# 录到的单次调用价格（Credits）。余额不足时提示里带上这个数。
CREDIT_COSTS = {
    "friendships_followers_age_group_count": 20000, "friendships_followers_demographics_day": 40000,
    "friendships_followers_location_count": 20000, "friendships_followers_source": 20000,
    "wbindex_ranking_showComing": 3000, "wbindex_ranking_showHot": 3000, "wbindex_ranking_tvComing": 3000,
    "wbindex_ranking_tvHot": 3000, "wbindex_ranking_tvRole": 3000,
}


def insufficient_balance(tool: str) -> WeiboError:
    cost = CREDIT_COSTS.get(tool, 1000)
    return WeiboError("INSUFFICIENT_BALANCE",
                      f"Credit 不足，本次操作需要 {cost} Credits。请前往 https://open.weibo.com/cli/credit 购买", 402)


def ok(tool: str, result: Any) -> dict:
    return {"success": True, "mcp_tool": tool, "endpoint": ENDPOINTS.get(tool, ""),
            "method": "POST" if tool in WRITE_TOOLS else "GET", "response_time_ms": RESPONSE_TIME_MS,
            "result": result}


def fail(tool: str, error: WeiboError) -> dict:
    code = f"WEIBO_{error.code}" if isinstance(error.code, int) else error.code
    return {"success": False, "error": error.message, "error_code": code, "status_code": error.status,
            "mcp_tool": tool}


# ---------- 世界 + 账户的只读视图 ----------

class View:
    def __init__(self, world: dict, account: dict):
        self.world = world
        self.account = account
        self.me = account["me"]["uid"]

    def user(self, uid: str) -> dict:
        if uid == self.me:
            return self.account["me"]
        return next(user for user in self.world["users"] if user["uid"] == uid)

    def all_statuses(self) -> list[dict]:
        return self.world["statuses"] + self.account["statuses"] + self.account["mentions"]

    def statuses(self) -> list[dict]:
        """所有可见的微博：世界的公开微博、本人微博、@我的微博，排除已删除的。"""
        return [row for row in self.all_statuses() if not row["deleted"]]

    def find(self, idstr: str) -> dict:
        for status in self.statuses():
            if status["idstr"] == idstr:
                return status
        raise WeiboError(STATUS_NOT_FOUND)

    def own(self, idstr: str) -> bool:
        return any(status["idstr"] == idstr for status in self.account["statuses"])

    def all_comments(self) -> list[dict]:
        rows = self.world["comments"] + self.account["comments"] + self.account["myComments"]
        return [row for row in rows if not row.get("deleted")]

    def my_attitudes(self) -> list[dict]:
        return [row for row in self.account["attitudes"] if row["uid"] == self.me and not row.get("deleted")]

    def comments_for(self, idstr: str) -> list[dict]:
        return [row for row in self.all_comments() if row["status_id"] == idstr]

    def comment(self, cid: str) -> dict | None:
        return next((row for row in self.all_comments() if row["idstr"] == cid), None)

    def statuses_count(self, uid: str) -> int:
        return sum(1 for row in self.statuses() if row["uid"] == uid)

    def counts(self, status: dict) -> dict:
        idstr = status["idstr"]
        reposts = sum(1 for row in self.account["statuses"]
                      if row.get("created") and not row["deleted"] and row["retweeted_id"] == idstr)
        comments = sum(1 for row in self.account["myComments"] if row["status_id"] == idstr and not row.get("deleted"))
        likes = sum(1 for row in self.account["attitudes"]
                    if row.get("created") and not row.get("deleted") and row["status_id"] == idstr)
        return {"reposts_count": status["reposts_count"] + reposts,
                "comments_count": status["comments_count"] + comments,
                "attitudes_count": status["attitudes_count"] + likes}


# ---------- 参数（按真实工具定义校验） ----------

def _int(args: dict, key: str, default: int | None, low: int, high: int | None = None) -> int:
    value = args.get(key, default)
    if value is None:
        raise WeiboError(PARAM_ERROR, f"param error, {key} is required")
    if isinstance(value, str) and value.strip().lstrip("-").isdigit():
        value = int(value)
    if isinstance(value, bool) or not isinstance(value, int):
        raise WeiboError(PARAM_ERROR, f"param error, {key} must be an integer")
    if value < low or (high is not None and value > high):
        raise WeiboError(PARAM_ERROR, f"param error, {key} is out of range")
    return value


def _text(args: dict, key: str, limit: int, required: bool = True) -> str:
    value = args.get(key)
    if value is None and not required:
        return ""
    if not isinstance(value, str):
        raise WeiboError(PARAM_ERROR, f"param error, {key} is required")
    value = value.strip()
    if required and not value:
        raise WeiboError(CONTENT_NULL)
    if len(value) > limit:
        raise WeiboError(TEXT_TOO_LONG)
    return value


def _id(args: dict, key: str = "id") -> str:
    value = args.get(key)
    if isinstance(value, int) and not isinstance(value, bool):
        value = str(value)
    if not isinstance(value, str) or not value.strip().isdigit():
        raise WeiboError(PARAM_ERROR, f"param error, {key} must be a numeric ID")
    return value.strip()


def _page(rows: list, count: int, args: dict) -> list:
    page = _int(args, "page", 1, 1)
    return rows[(page - 1) * count: page * count]


def _newest(rows: list[dict]) -> list[dict]:
    return sorted(rows, key=lambda row: (row["created_at"], row["idstr"]), reverse=True)


def _now(world: dict, account: dict) -> str:
    """写操作的时间：一局时钟 + 本局写操作序号秒，同一局、同一种子下可复现。"""
    return (parse_time(world["clock"]) + timedelta(seconds=account["writeSeq"])).isoformat()


def _next_id(account: dict, base: int, taken: set[str]) -> str:
    """按写操作序号分配编号；内联数据可能已经占用了某个编号，遇到就顺延。"""
    account["writeSeq"] += 1
    candidate = base + account["writeSeq"]
    while str(candidate) in taken:
        candidate += 1
    return str(candidate)


def _status_ids(view: View) -> set[str]:
    return {row["idstr"] for row in view.all_statuses()}


def _comment_ids(view: View) -> set[str]:
    rows = view.world["comments"] + view.account["comments"] + view.account["myComments"]
    return {row["idstr"] for row in rows}


# ---------- 输出：模板打底，填入本局数据 ----------

def render_user(view: View, uid: str) -> dict:
    data = view.user(uid)
    followers = data.get("followers_count", 0)
    out = templates.object_template("user")
    out.update(id=int(uid), idstr=uid, screen_name=data["screen_name"], name=data["screen_name"],
               description=data.get("description", ""), followers_count=followers,
               followers_count_str=str(followers), friends_count=data.get("friends_count", 0),
               statuses_count=view.statuses_count(uid),
               created_at=weibo_time(data.get("created_at", DEFAULT_USER_CREATED)))
    return out


def render_status(view: View, status: dict, nested: bool = True) -> dict:
    text = status["text"]
    long_text = len(text) > LONG_TEXT_LIMIT
    out = templates.object_template("status")
    out.update(id=int(status["idstr"]), idstr=status["idstr"], mid=status["idstr"],
               created_at=weibo_time(status["created_at"]),
               text=text[:LONG_TEXT_LIMIT] + "...全文" if long_text else text,
               textLength=len(text), isLongText=long_text, user=render_user(view, status["uid"]),
               pic_ids=list(status.get("pic_ids") or []), **view.counts(status))
    if long_text:
        out["longText"] = {"longTextContent": text}
    if nested and status.get("retweeted_id"):
        try:
            out["retweeted_status"] = render_status(view, view.find(status["retweeted_id"]), nested=False)
        except WeiboError:
            out["retweeted_status"] = {"id": int(status["retweeted_id"]), "idstr": status["retweeted_id"],
                                       "mid": status["retweeted_id"], "deleted": "1",
                                       "text": "抱歉，此微博已被作者删除。"}
    return out


def _floor(view: View, comment: dict) -> int:
    rows = sorted(view.comments_for(comment["status_id"]), key=lambda row: (row["created_at"], row["idstr"]))
    return next(index for index, row in enumerate(rows, 1) if row["idstr"] == comment["idstr"])


def _root(view: View, comment: dict) -> str:
    seen = set()
    while comment.get("reply_to") and comment["reply_to"] not in seen:
        seen.add(comment["reply_to"])
        parent = view.comment(comment["reply_to"])
        if parent is None:
            break
        comment = parent
    return comment["idstr"]


def render_comment(view: View, comment: dict, with_status: bool = True) -> dict:
    root = _root(view, comment)
    out = templates.object_template("comment")
    out.update(id=int(comment["idstr"]), idstr=comment["idstr"], mid=comment["idstr"],
               rootid=int(root), rootidstr=root, floor_number=_floor(view, comment),
               created_at=weibo_time(comment["created_at"]), text=comment["text"],
               user=render_user(view, comment["uid"]))
    if with_status:
        try:
            out["status"] = render_status(view, view.find(comment["status_id"]), nested=False)
        except WeiboError:
            out["status"] = {"idstr": comment["status_id"], "deleted": "1"}
    else:
        out.pop("status", None)
    parent = view.comment(comment["reply_to"]) if comment.get("reply_to") else None
    if parent is not None:
        out["reply_comment"] = render_comment(view, parent, with_status=False)
    return out


def listing(template_tool: str, key: str, rows: list, total: int, **extra) -> dict:
    """列表类返回：用模板打底，换上本局的列表和总数，其余游标等字段保持模板的空值。"""
    body = templates.response(template_tool)
    body[key] = rows
    if "total_number" in body:                # 只填真实返回里有的字段，不添加真实服务没有的
        body["total_number"] = total
    body.update(extra)
    return body


# ---------- 读工具 ----------

def _hot_items(rows: list[dict], kind: str) -> list[dict]:
    ordered = sorted(rows, key=lambda row: (-row["num"], row["word"]))
    items = []
    for rank, row in enumerate(ordered, 1):
        item = templates.object_template(kind)
        item.update(id=rank, word=row["word"], num=row["num"], flag=HOT_FLAGS.get(row["label"], 0))
        items.append(item)
    return items


def hot_words(view: View, args: dict) -> dict:
    count = _int(args, "count", 50, 1, 50)
    body = templates.response("search_hot_word_biz")
    body["data"] = _hot_items(view.world["hotWords"], "hot_word")[:count]
    return ok("search_hot_word_biz", body)


def hot_words_by_category(view: View, args: dict) -> dict:
    category = args.get("category")
    if isinstance(category, int) and not isinstance(category, bool):
        category = str(category)
    if category not in HOT_CATEGORIES:
        raise WeiboError(PARAM_ERROR, "param error, category must be one of 1-6")
    count = _int(args, "count", 50, 1, 50)
    body = templates.response("search_hot_word_cate_biz")
    rows = [row for row in view.world["hotWords"] if row["category"] == category]
    body["data"] = _hot_items(rows, "category_hot_word")[:count]
    return ok("search_hot_word_cate_biz", body)


SORT_KEYS: dict[str, Callable[[View, dict], Any]] = {
    "time": lambda view, s: (s["created_at"], s["idstr"]),
    "hot": lambda view, s: (view.counts(s)["attitudes_count"], s["idstr"]),
    "fwnum": lambda view, s: (view.counts(s)["reposts_count"], s["idstr"]),
    "cmtnum": lambda view, s: (view.counts(s)["comments_count"], s["idstr"]),
}
# 沙箱的微博没有视频、音乐、链接，也没有认证用户：这些筛选取 1 时结果为空。图片按 pic_ids 筛选。
MEDIA_FILTERS = ("hasvideo", "hasmusic", "haslink", "hasv")


def _flag(args: dict, key: str) -> int | None:
    return None if args.get(key) is None else _int(args, key, None, 0, 1)


def search_statuses(view: View, args: dict) -> dict:
    q = args.get("q")
    if not isinstance(q, str) or not q.strip():
        raise WeiboError(PARAM_ERROR, "param error, q is required")
    kind = _int(args, "type", None, 1, 3)
    count = _int(args, "count", 10, 10, 50)
    sort = args.get("sort", "time")
    if sort not in SORT_KEYS:
        raise WeiboError(PARAM_ERROR, "param error, sort must be time, hot, fwnum or cmtnum")
    start = _int(args, "starttime", 0, 0)
    end = _int(args, "endtime", 0, 0)
    words = q.strip().lower().split()
    rows = [s for s in view.statuses() if all(word in s["text"].lower() for word in words)] if kind == 1 else []
    if sort == "hot":
        rows = [s for s in rows if s["featured"]]     # 文档：sort=hot 只返回精选微博
    if start:
        rows = [s for s in rows if parse_time(s["created_at"]).timestamp() >= start]
    if end:
        rows = [s for s in rows if parse_time(s["created_at"]).timestamp() <= end]
    original, repost, mention = _flag(args, "hasori"), _flag(args, "hasret"), _flag(args, "hasat")
    if original is not None:
        rows = [s for s in rows if (s.get("retweeted_id") is None) == bool(original)]
    if repost is not None:
        rows = [s for s in rows if (s.get("retweeted_id") is not None) == bool(repost)]
    if mention is not None:
        rows = [s for s in rows if ("@" in s["text"]) == bool(mention)]
    picture = _flag(args, "haspic")
    if picture is not None:
        rows = [s for s in rows if bool(s.get("pic_ids")) == bool(picture)]
    if any(_flag(args, key) == 1 for key in MEDIA_FILTERS):
        rows = []
    if isinstance(args.get("ids"), str) and args["ids"].strip():
        uids = set(args["ids"].split("~"))
        rows = [s for s in rows if s["uid"] in uids]
    rows.sort(key=lambda s: SORT_KEYS[sort](view, s), reverse=True)
    statuses = [render_status(view, s) for s in _page(rows, count, args)]
    return ok("search_statuses_limited", listing("search_statuses_limited", "statuses", statuses, len(rows)))


def me(view: View, args: dict) -> dict:
    return ok("users_show_biz", render_user(view, view.me))


# feature：0 全部、1 原创、2 图片、3 视频、4 音乐、7 纯文本、8 转发。沙箱没有视频、音乐。
FEATURES = {0: lambda s: True, 1: lambda s: s.get("retweeted_id") is None, 2: lambda s: bool(s.get("pic_ids")),
            3: lambda s: False, 4: lambda s: False,
            7: lambda s: s.get("retweeted_id") is None and not s.get("pic_ids"),
            8: lambda s: s.get("retweeted_id") is not None}


def user_timeline(view: View, args: dict) -> dict:
    count = _int(args, "count", 20, 1, 25)
    feature = _int(args, "feature", 0, 0, 8)
    if feature not in FEATURES:
        raise WeiboError(PARAM_ERROR, "param error, feature is invalid")
    rows = _newest([s for s in view.account["statuses"] if not s["deleted"] and FEATURES[feature](s)])
    statuses = [render_status(view, s) for s in _page(rows, count, args)]
    return ok("statuses_user_timeline_biz", listing("statuses_user_timeline_biz", "statuses", statuses, len(rows)))


def mentions(view: View, args: dict) -> dict:
    count = _int(args, "count", 20, 1, 200)
    only_original = _int(args, "filter_by_type", 0, 0, 1) == 1
    rows = _newest([s for s in view.account["mentions"]
                    if not s["deleted"] and (not only_original or s.get("retweeted_id") is None)])
    statuses = [render_status(view, s) for s in _page(rows, count, args)]
    return ok("statuses_mentions_biz", listing("statuses_mentions_biz", "statuses", statuses, len(rows)))


def comments_show(view: View, args: dict) -> dict:
    status = view.find(_id(args))
    count = _int(args, "count", 50, 1, 200)
    rows = _newest(view.comments_for(status["idstr"]))
    comments = [render_comment(view, c) for c in _page(rows, count, args)]
    # 本人微博的评论列表与“任意微博的评论列表”是同一类接口，结构取自 comments_show_all 的录制。
    return ok("comments_show_biz", listing("comments_show_all", "comments", comments, len(rows),
                                           status=render_status(view, status, nested=False)))


# ---------- 写工具：只写账户 ----------

def _new_status(view: View, text: str, retweeted_id: str | None, visible: int = 0,
                pic_ids: list[str] | None = None) -> dict:
    created = _now(view.world, view.account)
    status = {"idstr": _next_id(view.account, STATUS_ID_BASE, _status_ids(view)), "uid": view.me,
              "created_at": created, "text": text, "reposts_count": 0, "comments_count": 0, "attitudes_count": 0,
              "featured": False, "deleted": False, "retweeted_id": retweeted_id, "visible": visible,
              "pic_ids": list(pic_ids or []), "created": True}
    view.account["statuses"].append(status)
    return status


def update(view: View, args: dict) -> dict:
    text = _text(args, "status", MAX_STATUS_LENGTH)
    if len(text) > LONG_TEXT_LIMIT and _int(args, "is_longtext", 0, 0, 1) != 1:
        raise WeiboError(TEXT_TOO_LONG)        # 超过 140 字要声明 is_longtext=1
    visible = _int(args, "visible", 0, 0, 3)
    if any(s["text"] == text and not s["deleted"] for s in view.account["statuses"]):
        raise WeiboError(DUPLICATE_STATUS)
    return ok("statuses_update", render_status(view, _new_status(view, text, None, visible)))


def repost(view: View, args: dict) -> dict:
    original = view.find(_id(args))
    text = _text(args, "status", MAX_STATUS_LENGTH)
    visible = _int(args, "visible", 0, 0, 3)
    return ok("statuses_repost", render_status(view, _new_status(view, text, original["idstr"], visible)))


def destroy(view: View, args: dict) -> dict:
    status = view.find(_id(args))
    if not view.own(status["idstr"]):
        raise WeiboError(NOT_OWNER)
    rendered = render_status(view, status)
    status["deleted"] = True
    return ok("statuses_destroy", rendered)


def _add_comment(view: View, status: dict, text: str, reply_to: str | None) -> dict:
    created = _now(view.world, view.account)
    comment = {"idstr": _next_id(view.account, COMMENT_ID_BASE, _comment_ids(view)), "status_id": status["idstr"],
               "uid": view.me, "created_at": created, "text": text, "reply_to": reply_to}
    view.account["myComments"].append(comment)
    return comment


def comment_create(view: View, args: dict) -> dict:
    # 先完成全部参数和目标的校验，再分配编号、写入；校验失败时账户和写入序号都不变
    status = view.find(_id(args))
    text = _text(args, "comment", MAX_COMMENT_LENGTH)
    repost = _int(args, "is_repost", 0, 0, 1) == 1     # 评论的同时转发到我的微博
    comment = _add_comment(view, status, text, None)
    if repost:
        _new_status(view, text, status["idstr"])
    return ok("comments_create", render_comment(view, comment))


def comment_reply(view: View, args: dict) -> dict:
    status = view.find(_id(args))
    cid = _id(args, "cid")
    parent = next((c for c in view.comments_for(status["idstr"]) if c["idstr"] == cid), None)
    if parent is None:
        raise WeiboError(COMMENT_NOT_FOUND)
    text = _text(args, "comment", MAX_COMMENT_LENGTH)
    if _int(args, "without_mention", 0, 0, 1) == 0:     # 默认自动加“回复@用户名:”
        text = f"回复@{view.user(parent['uid'])['screen_name']}:{text}"
    repost = _int(args, "is_repost", 0, 0, 1) == 1     # 先校验，再写入
    comment = _add_comment(view, status, text, cid)
    if repost:
        _new_status(view, text, status["idstr"])
    return ok("comments_reply", render_comment(view, comment))


def attitude_create(view: View, args: dict) -> dict:
    status = view.find(_id(args))
    kind = args.get("attitude", "heart")
    if kind not in ATTITUDES:
        raise WeiboError(PARAM_ERROR, "param error, attitude is invalid")
    existing = next((a for a in view.my_attitudes() if a["status_id"] == status["idstr"]), None)
    if existing is None:
        # 重复表态按幂等处理：不报错、不重复计数。
        taken = {a.get("idstr", "") for a in view.account["attitudes"]}
        existing = {"idstr": _next_id(view.account, ATTITUDE_ID_BASE, taken), "status_id": status["idstr"],
                    "uid": view.me, "attitude": kind, "created_at": _now(view.world, view.account), "created": True}
        view.account["attitudes"].append(existing)
    out = templates.response("attitudes_show_biz")["attitudes"][0]
    attid = existing.get("idstr") or "0"
    out.update(id=int(attid), idStr=attid, attitude=existing["attitude"],
               attitude_type=int(ATTITUDES.get(existing["attitude"], "1")),
               created_at=weibo_time(existing["created_at"]), user=render_user(view, view.me),
               status=render_status(view, status, nested=False))
    return ok("attitudes_create", out)


HANDLERS: dict[str, Callable[[View, dict], dict]] = {
    "search_hot_word_biz": hot_words,
    "search_hot_word_cate_biz": hot_words_by_category,
    "search_statuses_limited": search_statuses,
    "users_show_biz": me,
    "statuses_user_timeline_biz": user_timeline,
    "statuses_mentions_biz": mentions,
    "comments_show_biz": comments_show,
    "statuses_update": update,
    "statuses_repost": repost,
    "statuses_destroy": destroy,
    "comments_create": comment_create,
    "comments_reply": comment_reply,
    "attitudes_create": attitude_create,
}
