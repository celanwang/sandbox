"""分析类工具：粉丝画像与趋势、用户与微博的每日统计、微博指数榜单。

真实服务里这些工具按 Credit 计费，部分很贵；沙箱默认正常返回，“余额不足”和“试用版不可用”
作为可注入的故障（见 __init__.py）。沙箱没有真实的统计数据，数值由账户、日期和工具名确定地生成：
同一局、同一参数，结果总是一样。与真实服务一致，统计值是字符串。
"""
from __future__ import annotations

import hashlib
from datetime import date, timedelta
from typing import Callable

from sandbox.domains.weibo import templates
from sandbox.domains.weibo.handlers import NOT_OWNER, PARAM_ERROR, View, WeiboError, _id, _int, ok, render_user
from sandbox.domains.weibo.world import parse_time

MAX_DAYS = 90
PROVINCES = ("广东", "北京", "上海", "浙江", "江苏", "四川", "湖北", "其他")
AGES = ("6-12", "13-18", "19-22", "23-25", "26-29", "30-39", "40-59", "60-80", "其他")
ASTROS = ("白羊座", "金牛座", "双子座", "巨蟹座", "狮子座", "处女座", "天秤座", "天蝎座", "射手座", "摩羯座", "水瓶座", "双鱼座")
INTERESTS = ("美食", "旅行", "数码", "运动", "电影", "财经", "汽车", "读书")
FAN_LEVELS = ("0-100", "100-1000", "1000-1万", "1万-10万", "10万以上")
SOURCES = ("搜索", "推荐", "微博正文", "评论", "转发", "热搜", "其他")


def _number(*parts: object, low: int = 0, high: int = 100) -> int:
    digest = hashlib.md5("|".join(map(str, parts)).encode()).hexdigest()
    return low + int(digest[:8], 16) % (high - low + 1)


def _today(view: View) -> date:
    return parse_time(view.world["clock"]).date()


def _day(args: dict, key: str) -> date:
    value = args.get(key)
    try:
        return date.fromisoformat(str(value).strip())
    except (TypeError, ValueError):
        raise WeiboError(PARAM_ERROR, f"param error, {key} must be YYYY-MM-DD") from None


def _days(view: View, args: dict) -> list[str]:
    """starttime～endtime 之间的每一天；不能晚于今天，跨度不超过 90 天。"""
    start, end = _day(args, "starttime"), _day(args, "endtime")
    if start > end or end > _today(view) or (end - start).days >= MAX_DAYS:
        raise WeiboError(PARAM_ERROR, "param error, the range must end today or earlier and span at most 90 days")
    return [(start + timedelta(days=offset)).isoformat() for offset in range((end - start).days + 1)]


def _target(view: View, args: dict, required: bool = True) -> str:
    if args.get("uid") is None and not required:
        return view.me
    uid = _id(args, "uid")
    if uid != view.me and not any(user["uid"] == uid for user in view.world["users"]):
        raise WeiboError(20003, "user does not exists!")
    return uid


def _rows(tool: str, view: View, uid: str, days: list[str], fields: dict[str, int]) -> dict:
    """按天生成统计：字段名取自录制模板的第一行，数值为字符串。"""
    body = templates.response(tool)
    sample = body["result"][0] if body.get("result") else {}
    day_key = "day_key" if "day_key" in sample else "day"
    rows = []
    for day in days:
        row = dict(sample)
        row[day_key] = day
        for field, high in fields.items():
            row[field] = str(_number(tool, uid, day, field, high=high))
        rows.append(row)
    body["uid"] = uid if isinstance(body.get("uid"), str) else int(uid)
    body["result"] = rows
    return body


# ---------- 用户与微博的每日统计 ----------

def users_statistic(view: View, args: dict) -> dict:
    fields = {"link_click_count": 30, "picture_click_count": 50, "video_click_count": 20,
              "receive_read_count": 800, "receive_reach_count": 600}
    return ok("users_statistic_biz", _rows("users_statistic_biz", view, view.me, _days(view, args), fields))


def _behavior_fields() -> dict[str, int]:
    sample = templates.response("users_behavior_trend")["result"][0]
    return {key: 200 for key in sample if key != "day_key"}


def behavior_trend(view: View, args: dict) -> dict:
    return ok("users_behavior_trend",
              _rows("users_behavior_trend", view, view.me, _days(view, args), _behavior_fields()))


def behavior_trend_other(view: View, args: dict) -> dict:
    uid = _target(view, args)
    return ok("users_behavior_trend_biz",
              _rows("users_behavior_trend_biz", view, uid, _days(view, args), _behavior_fields()))


def receive_like_count(view: View, args: dict) -> dict:
    uid = _target(view, args, required=False)
    return ok("users_receive_like_count",
              _rows("users_receive_like_count", view, uid, _days(view, args), {"receive_like_count": 60}))


def status_statistic(view: View, args: dict) -> dict:
    status = view.find(_id(args))
    if not view.own(status["idstr"]):
        raise WeiboError(NOT_OWNER)                    # 只能查授权（本人）的微博
    days = _days(view, args)
    fields = ("repost_count", "comment_count", "attitude_count", "link_click_count", "picture_click_count",
              "video_click_count")
    rows = [{"day": day, **{field: str(_number(status["idstr"], day, field, high=40)) for field in fields}}
            for day in days]
    return ok("statuses_statistic_biz", {"id": int(status["idstr"]), "result": rows})


# ---------- 粉丝 ----------

def followers_trend(view: View, args: dict) -> dict:
    fields = {"followers_incr": 12, "followers_decr": 5}
    return ok("friendships_followers_trend_other_biz",
              _rows("friendships_followers_trend_other_biz", view, view.me, _days(view, args), fields))


def unfollower_count(view: View, args: dict) -> dict:
    uid = _target(view, args)
    rows = [{"day": day, "unfollower_count": str(_number("unfollow", uid, day, high=4))} for day in _days(view, args)]
    return ok("friendships_followers_unfollower_count", {"uid": int(uid), "result": rows})


def online_time(view: View, args: dict) -> dict:
    kind = args.get("type")
    if kind not in ("hour", "day"):
        raise WeiboError(PARAM_ERROR, "param error, type must be hour or day")
    slots = [str(hour) for hour in range(24)] if kind == "hour" else [str(day) for day in range(1, 8)]
    weights = [_number("online", view.me, kind, slot, low=1, high=50) for slot in slots]
    total = sum(weights)
    rows = [{"time": slot, "ratio": f"{weight / total:.4f}"} for slot, weight in zip(slots, weights)]
    return ok("friendships_followers_online_time_biz", {"uid": int(view.me), "result": rows})


def active_list(view: View, args: dict) -> dict:
    flag = _int(args, "flag", None, 0, 1)
    ranked = sorted(view.account["followers"], key=lambda uid: -_number("active", flag, uid, high=1000))
    rows = [render_user(view, uid) for uid in ranked[:20]]
    return ok("friendships_followers_active_list", {"errno": 0, "msg": "", "code": "", "result": rows})


def influence_top20(view: View, args: dict) -> dict:
    uid = _target(view, args)
    _int(args, "flag", None, 1, 2)
    _int(args, "time_span", None, 1, 3)
    return ok("friendships_followers_influence_top20", {"uid": uid, "result": []})    # 仅蓝 V 有数据


def _shares(names: tuple[str, ...], *seed: object) -> list[tuple[str, str]]:
    weights = [_number(*seed, name, low=1, high=100) for name in names]
    total = sum(weights)
    return [(name, f"{weight / total:.4f}") for name, weight in zip(names, weights)]


def age_group(view: View, args: dict) -> dict:
    uid = _target(view, args)
    rows = [{"age": age, "male": share, "female": f"{1 - float(share):.4f}"}
            for age, share in _shares(AGES, "age", uid)]
    return ok("friendships_followers_age_group_count", {"uid": int(uid), "result": rows})


def demographics(view: View, args: dict) -> dict:
    uid = _target(view, args)
    names = {"tag": INTERESTS, "astro": ASTROS, "fan": FAN_LEVELS}.get(args.get("property"))
    if names is None:
        raise WeiboError(PARAM_ERROR, "param error, property must be tag, astro or fan")
    rows = [{"name": name, "ratio": share} for name, share in _shares(names, "demo", uid, args["property"])]
    return ok("friendships_followers_demographics_day", {"uid": uid, "property": args["property"], "result": rows})


def location(view: View, args: dict) -> dict:
    uid = _target(view, args, required=False)
    rows = [{"province": name, "ratio": share} for name, share in _shares(PROVINCES, "location", uid)]
    return ok("friendships_followers_location_count", {"uid": uid, "result": rows})


def source(view: View, args: dict) -> dict:
    uid = _target(view, args, required=False)
    rows = [{"source": name, "ratio": share} for name, share in _shares(SOURCES, "source", uid)]
    return ok("friendships_followers_source", {"uid": int(uid), "result": rows})


# ---------- 微博指数榜单 ----------

TIME_TYPES = ("min", "hour", "day", "week", "month")


def _ranking(tool: str, role: bool) -> Callable[[View, dict], dict]:
    """榜单条目取自世界里文娱类（分类 1）的热搜词：节目名即热搜词，指数由热度换算。"""

    def handler(view: View, args: dict) -> dict:
        page = _int(args, "pageNum", 1, 1)
        size = _int(args, "pageSize", 20, 1, 50)
        time_type = args.get("timeType", "hour")
        if time_type not in TIME_TYPES:
            raise WeiboError(PARAM_ERROR, "param error, timeType must be min, hour, day, week or month")
        words = sorted((row for row in view.world["hotWords"] if row["category"] == "1"), key=lambda row: -row["num"])
        items = []
        for rank, row in enumerate(words, 1):
            item = {"sort": rank, "trend": _number(tool, row["word"], low=-1, high=1),
                    "index_value": round(row["num"] / 1000, 2), "chart": [], "mapp_scheme": ""}
            if role:
                item.update(role_id=_number(tool, row["word"], high=99999), role_name=row["word"],
                            program_name=row["word"], actor_name="", role_status=1)
            else:
                item.update(id=_number(tool, row["word"], high=99999), name=row["word"], program_type=[],
                            platform=[], actor_info=[], subscribe_num=_number(row["word"], high=100000))
            items.append(item)
        shown = items[(page - 1) * size: page * size]
        ranking_time = args.get("timeRange") or view.world["clock"][:13] + ":00:00"
        return ok(tool, {"data": {"result": shown, "total": len(items), "pageIndex": page, "pageSize": size,
                                  "pageTotal": (len(items) + size - 1) // size,
                                  "ext": {"ranking_time_type": time_type, "ranking_time": ranking_time}}})

    return handler


HANDLERS: dict[str, Callable[[View, dict], dict]] = {
    "users_statistic_biz": users_statistic,
    "users_behavior_trend": behavior_trend,
    "users_behavior_trend_biz": behavior_trend_other,
    "users_receive_like_count": receive_like_count,
    "statuses_statistic_biz": status_statistic,
    "friendships_followers_trend_other_biz": followers_trend,
    "friendships_followers_unfollower_count": unfollower_count,
    "friendships_followers_online_time_biz": online_time,
    "friendships_followers_active_list": active_list,
    "friendships_followers_influence_top20": influence_top20,
    "friendships_followers_age_group_count": age_group,
    "friendships_followers_demographics_day": demographics,
    "friendships_followers_location_count": location,
    "friendships_followers_source": source,
    "wbindex_ranking_showComing": _ranking("wbindex_ranking_showComing", role=False),
    "wbindex_ranking_showHot": _ranking("wbindex_ranking_showHot", role=False),
    "wbindex_ranking_tvComing": _ranking("wbindex_ranking_tvComing", role=False),
    "wbindex_ranking_tvHot": _ranking("wbindex_ranking_tvHot", role=False),
    "wbindex_ranking_tvRole": _ranking("wbindex_ranking_tvRole", role=True),
}
