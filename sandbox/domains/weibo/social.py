"""社交类工具：评论、表态、批量查询、他人的微博和评论、转发、计数、用户、关系、标签、短链接、上传、文章。

返回结构取自 templates/ 里真实服务的录制；没有录到的（上传、删除评论、取消表态、文章、转发列表
的本人版本等）按同类接口或工具说明构造。数据都来自本局的世界和账户，写操作只改账户。
"""
from __future__ import annotations

import hashlib
from typing import Callable

from sandbox.domains.weibo import templates
from sandbox.domains.weibo.handlers import (
    COMMENT_NOT_FOUND, LONG_TEXT_LIMIT, MAX_STATUS_LENGTH, NOT_OWNER, PARAM_ERROR, View, WeiboError, _id,
    _int, _new_status, _newest, _page, _text, listing, ok, render_comment, render_status, render_user,
)
from sandbox.domains.weibo.world import weibo_time

ARTICLE_NOT_ENABLED = ("ARTICLE_200001", "未开通付费视频专辑", 400)


def _ids(args: dict, key: str, limit: int) -> list[str]:
    """逗号分隔的编号列表（也接受单个整数）。"""
    value = args.get(key)
    if isinstance(value, int) and not isinstance(value, bool):
        value = str(value)
    if not isinstance(value, str) or not value.strip():
        raise WeiboError(PARAM_ERROR, f"param error, {key} is required")
    items = [item.strip() for item in value.split(",") if item.strip()]
    if not items or len(items) > limit or not all(item.isdigit() for item in items):
        raise WeiboError(PARAM_ERROR, f"param error, {key} must be up to {limit} comma separated IDs")
    return items


def _uid(view: View, args: dict) -> str:
    uid = _id(args, "uid")
    if uid != view.me and not any(user["uid"] == uid for user in view.world["users"]):
        raise WeiboError(20003, "user does not exists!")
    return uid


def _screen_name(view: View, uid: str) -> str:
    return view.user(uid)["screen_name"]


# ---------- 微博 ----------

def show_batch(view: View, args: dict) -> dict:
    rows = []
    for idstr in _ids(args, "ids", 50):
        try:
            rows.append(render_status(view, view.find(idstr)))
        except WeiboError:
            continue                                   # 不存在或已删除的编号不返回
    return ok("statuses_show_batch_biz", listing("statuses_show_batch_biz", "statuses", rows, len(rows)))


def _authored_by(view: View, uid: str) -> list[dict]:
    return _newest([s for s in view.statuses() if s["uid"] == uid])


def timeline_other(view: View, args: dict) -> dict:
    uid = _uid(view, args)
    count = _int(args, "count", 20, 1, 100)
    rows = _authored_by(view, uid)
    statuses = [render_status(view, s) for s in _page(rows, count, args)]
    return ok("statuses_user_timeline_other", listing("statuses_user_timeline_other", "statuses", statuses, len(rows)))


def timeline_batch(view: View, args: dict) -> dict:
    uids = _ids(args, "uids", 20)
    count = _int(args, "count", 20, 1)
    rows = _newest([s for s in view.statuses() if s["uid"] in uids])
    statuses = [render_status(view, s) for s in _page(rows, count, args)]
    return ok("statuses_user_timeline_batch", listing("statuses_user_timeline_batch", "statuses", statuses, len(rows)))


def _mentioning(view: View, uid: str) -> list[dict]:
    mark = "@" + _screen_name(view, uid)
    return _newest([s for s in view.statuses() if mark in s["text"]])


def mentions_other(view: View, args: dict) -> dict:
    uid = _uid(view, args)
    count = _int(args, "count", 20, 1, 200)
    rows = _mentioning(view, uid)
    if _int(args, "filter_by_type", 0, 0, 1) == 1:
        rows = [s for s in rows if s.get("retweeted_id") is None]
    statuses = [render_status(view, s) for s in _page(rows, count, args)]
    return ok("statuses_mentions_other", listing("statuses_mentions_other", "statuses", statuses, len(rows)))


def _reposts_of(view: View, idstr: str) -> list[dict]:
    return _newest([s for s in view.statuses() if s.get("retweeted_id") == idstr])


def repost_timeline_all(view: View, args: dict) -> dict:
    status = view.find(_id(args))
    count = _int(args, "count", 20, 1, 50)
    rows = _reposts_of(view, status["idstr"])
    reposts = [render_status(view, s) for s in _page(rows, count, args)]
    return ok("statuses_repost_timeline_all", listing("statuses_repost_timeline_all", "reposts", reposts, len(rows)))


def repost_timeline_biz(view: View, args: dict) -> dict:
    status = view.find(_id(args))
    if not view.own(status["idstr"]):
        raise WeiboError(NOT_OWNER)                     # 只能查本人原创微博的转发
    count = _int(args, "count", 20, 1, 200)
    rows = _reposts_of(view, status["idstr"])
    reposts = [render_status(view, s) for s in _page(rows, count, args)]
    # 与 statuses_repost_timeline_all 同一类接口，结构取自它的录制。
    return ok("statuses_repost_timeline_biz", listing("statuses_repost_timeline_all", "reposts", reposts, len(rows)))


def _count_row(view: View, status: dict) -> dict:
    counts = view.counts(status)
    return {"id": int(status["idstr"]), "idstr": status["idstr"], "comments": counts["comments_count"],
            "reposts": counts["reposts_count"], "attitudes": counts["attitudes_count"]}


def count_batch(view: View, args: dict) -> dict:
    rows = []
    for idstr in _ids(args, "ids", 100):
        try:
            rows.append(_count_row(view, view.find(idstr)))
        except WeiboError:
            continue
    return ok("statuses_count_biz", rows)


def count_sp_batch(view: View, args: dict) -> dict:
    """授权微博（本人的）的计数，多一个阅读数。阅读数由编号确定地生成。"""
    rows = []
    for idstr in _ids(args, "ids", 100):
        if not view.own(idstr):
            continue
        try:
            status = view.find(idstr)
        except WeiboError:
            continue
        row = _count_row(view, status)
        row["reads"] = 50 + int(hashlib.md5(idstr.encode()).hexdigest()[:6], 16) % 5000
        rows.append(row)
    return ok("statuses_count_sp_biz", rows)


# ---------- 编号与 MID 互转（微博的 base62 规则） ----------

ALPHABET = "0123456789abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ"


def _base62(number: int) -> str:
    out = ""
    while number:
        number, rest = divmod(number, 62)
        out = ALPHABET[rest] + out
    return out or "0"


def id_to_mid(idstr: str) -> str:
    """从右往左每 7 位十进制为一段，每段转成 base62；除最高段外补足 4 位。"""
    parts, text = [], idstr
    while text:
        text, chunk = text[:-7], text[-7:]
        encoded = _base62(int(chunk))
        parts.insert(0, encoded.rjust(4, "0") if text else encoded)
    return "".join(parts)


def mid_to_id(mid: str) -> str:
    parts, text = [], mid
    while text:
        text, chunk = text[:-4], text[-4:]
        number = 0
        for char in chunk:
            if char not in ALPHABET:
                raise WeiboError(PARAM_ERROR, "mid is invalid")
            number = number * 62 + ALPHABET.index(char)
        parts.insert(0, str(number).rjust(7, "0") if text else str(number))
    return "".join(parts)


def querymid(view: View, args: dict) -> dict:
    _int(args, "type", None, 1, 3)
    ids = _ids(args, "id", 20)
    if _int(args, "is_batch", 0, 0, 1) == 1:
        return ok("statuses_querymid_biz", [{idstr: id_to_mid(idstr)} for idstr in ids])
    return ok("statuses_querymid_biz", {"mid": id_to_mid(ids[0])})


def queryid(view: View, args: dict) -> dict:
    _int(args, "type", None, 1, 3)
    mids = args.get("mid")
    if not isinstance(mids, str) or not mids.strip():
        raise WeiboError(PARAM_ERROR, "param error, mid is required")
    items = [item.strip() for item in mids.split(",") if item.strip()][:20]
    base62 = _int(args, "isBase62", 0, 0, 1) == 1
    converted = [mid_to_id(item) if base62 else item for item in items]
    if not base62 and not all(item.isdigit() for item in items):
        raise WeiboError(PARAM_ERROR, "mid is invalid")
    if _int(args, "is_batch", 0, 0, 1) == 1:
        return ok("statuses_queryid_biz", [{item: value} for item, value in zip(items, converted)])
    return ok("statuses_queryid_biz", {"id": converted[0]})


# ---------- 评论 ----------

def _comment_list(tool: str, view: View, rows: list[dict], args: dict, max_count: int = 200) -> dict:
    count = _int(args, "count", 50, 1, max_count)
    rows = _newest(rows)
    comments = [render_comment(view, c) for c in _page(rows, count, args)]
    return ok(tool, listing(tool, "comments", comments, len(rows)))


def comments_show_all(view: View, args: dict) -> dict:
    status = view.find(_id(args))
    count = _int(args, "count", 50, 1, 200)
    rows = _newest(view.comments_for(status["idstr"]))
    comments = [render_comment(view, c) for c in _page(rows, count, args)]
    return ok("comments_show_all", listing("comments_show_all", "comments", comments, len(rows),
                                           status=render_status(view, status, nested=False)))


def _by(view: View, uid: str) -> list[dict]:
    return [c for c in view.all_comments() if c["uid"] == uid]


def _to(view: View, uid: str) -> list[dict]:
    """别人在 uid 的微博下发的评论。"""
    owned = {s["idstr"] for s in view.statuses() if s["uid"] == uid}
    return [c for c in view.all_comments() if c["status_id"] in owned and c["uid"] != uid]


def _mentions(view: View, uid: str) -> list[dict]:
    mark = "@" + _screen_name(view, uid)
    return [c for c in view.all_comments() if mark in c["text"]]


def by_me(view: View, args: dict) -> dict:
    return _comment_list("comments_by_me_biz", view, _by(view, view.me), args)


def to_me(view: View, args: dict) -> dict:
    return _comment_list("comments_to_me_biz", view, _to(view, view.me), args)


def comments_timeline(view: View, args: dict) -> dict:
    return _comment_list("comments_timeline_biz", view, _by(view, view.me) + _to(view, view.me), args)


def comments_mentions(view: View, args: dict) -> dict:
    return _comment_list("comments_mentions_biz", view, _mentions(view, view.me), args)


def by_me_other(view: View, args: dict) -> dict:
    return _comment_list("comments_by_me_other", view, _by(view, _uid(view, args)), args)


def to_me_other(view: View, args: dict) -> dict:
    return _comment_list("comments_to_me_other", view, _to(view, _uid(view, args)), args)


def timeline_other_comments(view: View, args: dict) -> dict:
    uid = _uid(view, args)
    return _comment_list("comments_timeline_other", view, _by(view, uid) + _to(view, uid), args)


def mentions_other_comments(view: View, args: dict) -> dict:
    return _comment_list("comments_mentions_other", view, _mentions(view, _uid(view, args)), args)


def comments_batch(view: View, args: dict) -> dict:
    wanted = _ids(args, "cids", 50)
    rows = [c for c in view.all_comments() if c["idstr"] in wanted]
    return ok("comments_show_batch_biz", [render_comment(view, c) for c in rows])


def comment_destroy(view: View, args: dict) -> dict:
    cid = _id(args, "cid")
    comment = view.comment(cid)
    if comment is None:
        raise WeiboError(COMMENT_NOT_FOUND)
    if comment["uid"] != view.me:
        raise WeiboError(NOT_OWNER)                    # 只能删除自己发布的评论
    rendered = render_comment(view, comment)
    comment["deleted"] = True
    return ok("comments_destroy", rendered)


# ---------- 表态 ----------

def _attitude(view: View, row: dict, status: dict) -> dict:
    out = templates.response("attitudes_show_biz")["attitudes"][0]
    attid = row.get("idstr") or "0"
    out.update(id=int(attid), idStr=attid, attitude=row.get("attitude", "heart"),
               created_at=weibo_time(row["created_at"]), user=render_user(view, row["uid"]),
               status=render_status(view, status, nested=False))
    return out


def attitudes_show(view: View, args: dict) -> dict:
    status = view.find(_id(args))
    count = _int(args, "count", 50, 1, 200)
    rows = [row for row in view.account["attitudes"] if row["status_id"] == status["idstr"] and not row.get("deleted")]
    items = [_attitude(view, row, status) for row in _page(_newest_attitudes(rows), count, args)]
    return ok("attitudes_show_biz", listing("attitudes_show_biz", "attitudes", items, len(rows),
                                            attitudes_count=view.counts(status)["attitudes_count"]))


def _newest_attitudes(rows: list[dict]) -> list[dict]:
    return sorted(rows, key=lambda row: (row["created_at"], row.get("idstr", "")), reverse=True)


def attitude_destroy(view: View, args: dict) -> dict:
    status = view.find(_id(args))
    row = next((a for a in view.my_attitudes() if a["status_id"] == status["idstr"]), None)
    if row is None:
        raise WeiboError(20704, "you have not expressed an attitude on this weibo!")
    rendered = _attitude(view, row, status)
    row["deleted"] = True
    return ok("attitudes_destroy", rendered)


# ---------- 用户与关系 ----------

def users_batch(view: View, args: dict) -> dict:
    uids = args.get("uids")
    names = args.get("screen_name")
    if isinstance(uids, int) and not isinstance(uids, bool):
        uids = str(uids)
    wanted_uids = {item.strip() for item in (uids or "").split(",") if item.strip()}
    wanted_names = {item.strip() for item in (names or "").split(",") if item.strip()} if isinstance(names, str) else set()
    if not wanted_uids and not wanted_names:
        raise WeiboError(PARAM_ERROR, "param error, uids or screen_name is required")
    everyone = [view.me] + [user["uid"] for user in view.world["users"]]
    found = [uid for uid in everyone if uid in wanted_uids or _screen_name(view, uid) in wanted_names]
    return ok("users_show_batch_other", listing("users_show_batch_other", "users",
                                                [render_user(view, uid) for uid in found], len(found)))


def users_counts(view: View, args: dict) -> dict:
    everyone = {view.me} | {user["uid"] for user in view.world["users"]}
    rows = []
    for uid in _ids(args, "uids", 100):
        if uid not in everyone:
            continue
        data = view.user(uid)
        rows.append({"id": int(uid), "followers_count": data.get("followers_count", 0),
                     "friends_count": data.get("friends_count", 0), "statuses_count": view.statuses_count(uid),
                     "private_friends_count": 0, "pagefriends_count": 0})
    return ok("users_counts_batch_other", rows)


def suggestions(view: View, args: dict) -> dict:
    q = args.get("q")
    if not isinstance(q, str) or not q.strip():
        raise WeiboError(PARAM_ERROR, "param error, q is required")
    count = _int(args, "count", 10, 1)
    word = q.strip().lower()
    users = sorted((u for u in view.world["users"] if word in u["screen_name"].lower()),
                   key=lambda u: -u.get("followers_count", 0))
    return ok("search_suggestions_users_biz", [{"screen_name": u["screen_name"], "followers_count":
                                                u.get("followers_count", 0), "uid": int(u["uid"])}
                                               for u in users[:count]])


def friends(view: View, args: dict) -> dict:
    count = _int(args, "count", 50, 1, 200)
    rows = list(view.account["following"])
    users = [render_user(view, uid) for uid in _page(rows, count, args)]
    return ok("friendships_friends_biz", listing("friendships_friends_biz", "users", users, len(rows)))


def followers(view: View, args: dict) -> dict:
    bucket = _int(args, "bucket", 50, 1, 200)
    rows = list(view.account["followers"])
    users = [render_user(view, uid) for uid in rows[:bucket]]
    return ok("friendships_followers_biz", listing("friendships_followers_biz", "users", users, len(rows)))


def tags(view: View, args: dict) -> dict:
    _int(args, "count", 20, 1)
    return ok("tags_biz", list(view.account.get("tags", [])))


def tags_batch(view: View, args: dict) -> dict:
    return ok("tags_tags_batch_other", [{"id": int(uid), "tags": []} for uid in _ids(args, "uids", 20)])


# ---------- 短链接 ----------

def _short_code(url: str) -> str:
    return _base62(int(hashlib.md5(url.encode()).hexdigest()[:12], 16))[:7]


def shorten(view: View, args: dict) -> dict:
    url = args.get("url_long")
    if not isinstance(url, str) or not url.startswith(("http://", "https://")):
        raise WeiboError(PARAM_ERROR, "param error, url_long must be an http(s) URL")
    short = "http://t.cn/" + _short_code(url)
    view.account["shortUrls"][short] = url
    item = templates.response("short_url_expand")["urls"][0]
    item.update(result=True, url_short=short, url_long=url)
    return ok("short_url_shorten", {"urls": [item]})


def expand(view: View, args: dict) -> dict:
    short = args.get("url_short")
    if not isinstance(short, str) or not short.strip():
        raise WeiboError(PARAM_ERROR, "param error, url_short is required")
    short = short.strip()
    item = templates.response("short_url_expand")["urls"][0]
    long_url = view.account["shortUrls"].get(short) or view.account["shortUrls"].get(short.replace("https://", "http://"))
    item.update(result=long_url is not None, url_short=short, url_long=long_url or "")
    return ok("short_url_expand", {"urls": [item]})


# ---------- 上传图片与发图微博 ----------

def _picture(args: dict, key: str = "pic") -> str:
    value = args.get(key)
    if not isinstance(value, str) or not value.strip():
        raise WeiboError(PARAM_ERROR, f"param error, {key} is required")
    value = value.strip()
    if not (value.startswith(("data:image/", "http://", "https://")) or len(value) > 32):
        raise WeiboError(PARAM_ERROR, "param error, pic must be a data URI, Base64 or an HTTP(S) URL")
    return "006" + hashlib.md5(value.encode()).hexdigest()[:29]


def upload_pic(view: View, args: dict) -> dict:
    pid = _picture(args)
    view.account["pictures"].append(pid)
    return ok("statuses_upload_pic", {"pic_id": pid, "thumbnail_pic": "", "bmiddle_pic": "", "original_pic": ""})


def _status_text(args: dict) -> str:
    text = _text(args, "status", MAX_STATUS_LENGTH)
    if len(text) > LONG_TEXT_LIMIT and _int(args, "is_longtext", 0, 0, 1) != 1:
        raise WeiboError(20012)
    return text


def upload(view: View, args: dict) -> dict:
    # 先校验图片、正文和可见性，再一并登记图片与微博；校验失败时账户不变
    pid = _picture(args)
    text = _text(args, "status", LONG_TEXT_LIMIT)
    visible = _int(args, "visible", 0, 0, 3)
    view.account["pictures"].append(pid)
    status = _new_status(view, text, None, visible, [pid])
    return ok("statuses_upload", render_status(view, status))


def upload_url_text(view: View, args: dict) -> dict:
    value = args.get("pic_id")
    if not isinstance(value, str) or not value.strip():
        raise WeiboError(PARAM_ERROR, "param error, pic_id is required")
    pids = [item.strip() for item in value.split(",") if item.strip()]
    if not pids or len(pids) > 9 or any(pid not in view.account["pictures"] for pid in pids):
        raise WeiboError(PARAM_ERROR, "param error, pic_id must be up to 9 uploaded picture IDs")
    status = _new_status(view, _status_text(args), None, _int(args, "visible", 0, 0, 3), pids)
    return ok("statuses_upload_url_text", render_status(view, status))


# ---------- 头条文章与付费专栏 ----------

def article_config(view: View, args: dict) -> dict:
    return ok("article_config", templates.response("article_config"))      # 普通账号：各种付费类型都未开通


def _article_fields(args: dict, title_limit: int) -> tuple[str, str]:
    title = _text(args, "title", title_limit)
    content = _text(args, "content", 300000)
    if args.get("pay_type") != "free":
        raise WeiboError(*ARTICLE_NOT_ENABLED)                               # 付费类型需要 V+ 权限
    return title, content


def article_preview(view: View, args: dict) -> dict:
    title, content = _article_fields(args, 32)
    key = hashlib.md5((title + content).encode()).hexdigest()[:16]
    return ok("article_preview", {"url": f"https://weibo.com/ttarticle/preview?id={key}", "expire_in": 1800})


def article_publish(view: View, args: dict) -> dict:
    title, _ = _article_fields(args, 64)
    text = _text(args, "text", 1980)
    status = _new_status(view, f"{text} 《{title}》", None)
    return ok("article_publish", {"article_id": status["idstr"], "mid": status["idstr"],
                                  "url": f"https://weibo.com/ttarticle/p/show?id={status['idstr']}",
                                  "status": render_status(view, status)})


def collections_not_enabled(view: View, args: dict) -> dict:
    raise WeiboError(*ARTICLE_NOT_ENABLED)          # 与真实的普通账号一致：未开通付费视频专辑


HANDLERS: dict[str, Callable[[View, dict], dict]] = {
    "statuses_show_batch_biz": show_batch,
    "statuses_user_timeline_other": timeline_other,
    "statuses_user_timeline_batch": timeline_batch,
    "statuses_mentions_other": mentions_other,
    "statuses_repost_timeline_all": repost_timeline_all,
    "statuses_repost_timeline_biz": repost_timeline_biz,
    "statuses_count_biz": count_batch,
    "statuses_count_sp_biz": count_sp_batch,
    "statuses_querymid_biz": querymid,
    "statuses_queryid_biz": queryid,
    "comments_show_all": comments_show_all,
    "comments_by_me_biz": by_me,
    "comments_to_me_biz": to_me,
    "comments_timeline_biz": comments_timeline,
    "comments_mentions_biz": comments_mentions,
    "comments_by_me_other": by_me_other,
    "comments_to_me_other": to_me_other,
    "comments_timeline_other": timeline_other_comments,
    "comments_mentions_other": mentions_other_comments,
    "comments_show_batch_biz": comments_batch,
    "comments_destroy": comment_destroy,
    "attitudes_show_biz": attitudes_show,
    "attitudes_destroy": attitude_destroy,
    "users_show_batch_other": users_batch,
    "users_counts_batch_other": users_counts,
    "search_suggestions_users_biz": suggestions,
    "friendships_friends_biz": friends,
    "friendships_followers_biz": followers,
    "tags_biz": tags,
    "tags_tags_batch_other": tags_batch,
    "short_url_shorten": shorten,
    "short_url_expand": expand,
    "statuses_upload_pic": upload_pic,
    "statuses_upload": upload,
    "statuses_upload_url_text": upload_url_text,
    "article_config": article_config,
    "article_preview": article_preview,
    "article_publish": article_publish,
    "article_collections_create": collections_not_enabled,
    "article_collections_update": collections_not_enabled,
    "article_collections_delete": collections_not_enabled,
    "article_collections_info": collections_not_enabled,
    "article_collections_list": collections_not_enabled,
}
