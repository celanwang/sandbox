"""微博的其余 62 个工具：社交类、分析类、文章与上传，以及试用版、余额不足两种故障。"""
from __future__ import annotations

import pytest

from sandbox.domains.weibo import Weibo
from sandbox.domains.weibo.manifest import WRITE_TOOLS
from sandbox.domains.weibo.social import id_to_mid, mid_to_id
from sandbox.episodes import DomainConfig, Episode, Fault

DOMAIN = Weibo()
CLOCK = "2026-11-10 12:00:00"
ALICE_POST = 5200000000000101        # alice 的梧桐山微博，有两条评论
ALICE_COFFEE = 5200000000000102
OTHERS_POST = 5200000000000004
ALICE_COMMENT = 4900000000000101     # 跑步的阿杰在梧桐山微博下的评论
WEEK = {"starttime": "2026-11-04", "endtime": "2026-11-10"}


def episode(*faults: Fault, account: str = "alice") -> Episode:
    return Episode([DomainConfig(domain=DOMAIN, scene="daily", account=account)], 0, list(faults), clock=CLOCK)


def call(ep: Episode, tool: str, **arguments):
    event, _ = ep.invoke(tool, arguments, ep.seq + 1, None)
    return event["business"]["result"], event


# 每个工具一组合法参数，以及预期是否成功（专栏需要 V+，普通账号在真实服务里也会失败）。
ARGS = {
    "attitudes_create": {"id": OTHERS_POST}, "attitudes_destroy": {"id": ALICE_POST},
    "attitudes_show_biz": {"id": ALICE_POST},
    "comments_by_me_biz": {}, "comments_by_me_other": {"uid": 1004}, "comments_create": {"id": OTHERS_POST, "comment": "好"},
    "comments_destroy": None, "comments_mentions_biz": {}, "comments_mentions_other": {"uid": 2001},
    "comments_reply": {"id": ALICE_POST, "cid": ALICE_COMMENT, "comment": "好"},
    "comments_show_all": {"id": OTHERS_POST}, "comments_show_biz": {"id": ALICE_POST},
    "comments_show_batch_biz": {"cids": str(ALICE_COMMENT)}, "comments_timeline_biz": {},
    "comments_timeline_other": {"uid": 1004}, "comments_to_me_biz": {}, "comments_to_me_other": {"uid": 2001},
    "friendships_followers_active_list": {"flag": 0}, "friendships_followers_age_group_count": {"uid": 2001},
    "friendships_followers_biz": {}, "friendships_followers_demographics_day": {"uid": "2001", "property": "astro"},
    "friendships_followers_influence_top20": {"uid": 2001, "flag": 1, "time_span": 1},
    "friendships_followers_location_count": {"uid": "2001"}, "friendships_followers_online_time_biz": {"type": "hour"},
    "friendships_followers_source": {}, "friendships_followers_trend_other_biz": WEEK,
    "friendships_followers_unfollower_count": {"uid": 2001, **WEEK}, "friendships_friends_biz": {},
    "search_hot_word_biz": {}, "search_hot_word_cate_biz": {"category": "2"},
    "search_statuses_limited": {"q": "深圳", "type": 1}, "search_suggestions_users_biz": {"q": "深圳"},
    "short_url_expand": {"url_short": "http://t.cn/unknown"}, "short_url_shorten": {"url_long": "https://example.com/a"},
    "statuses_count_biz": {"ids": f"{OTHERS_POST},{ALICE_POST}"}, "statuses_count_sp_biz": {"ids": str(ALICE_POST)},
    "statuses_destroy": {"id": ALICE_COFFEE}, "statuses_mentions_biz": {}, "statuses_mentions_other": {"uid": 2001},
    "statuses_queryid_biz": {"mid": id_to_mid(str(OTHERS_POST)), "type": 1, "isBase62": 1},
    "statuses_querymid_biz": {"id": str(OTHERS_POST), "type": 1},
    "statuses_repost": {"id": OTHERS_POST, "status": "转发"},
    "statuses_repost_timeline_all": {"id": OTHERS_POST}, "statuses_repost_timeline_biz": {"id": ALICE_POST},
    "statuses_show_batch_biz": {"ids": f"{OTHERS_POST},{ALICE_POST}"}, "statuses_statistic_biz": {"id": ALICE_POST, **WEEK},
    "statuses_update": {"status": "新微博"}, "statuses_upload": {"pic": "https://example.com/a.png", "status": "带图"},
    "statuses_upload_pic": {"pic": "https://example.com/a.png"}, "statuses_upload_url_text": None,
    "statuses_user_timeline_batch": {"uids": "1001,1002"}, "statuses_user_timeline_biz": {},
    "statuses_user_timeline_other": {"uid": 1001}, "tags_biz": {}, "tags_tags_batch_other": {"uids": "1001"},
    "users_behavior_trend": WEEK, "users_behavior_trend_biz": {"uid": 1001, **WEEK},
    "users_counts_batch_other": {"uids": "1001,2001"}, "users_receive_like_count": WEEK,
    "users_show_batch_other": {"uids": "1001", "screen_name": "南山生活圈"}, "users_show_biz": {},
    "users_statistic_biz": WEEK,
    "wbindex_ranking_showComing": {}, "wbindex_ranking_showHot": {}, "wbindex_ranking_tvComing": {},
    "wbindex_ranking_tvHot": {"timeType": "day"}, "wbindex_ranking_tvRole": {"pageSize": 5},
    "article_config": {}, "article_preview": {"title": "标题", "content": "正文", "free_content": "", "pay_type": "free"},
    "article_publish": {"title": "标题", "content": "正文", "text": "我发了一篇文章", "pay_type": "free"},
    "article_collections_create": {"title": "t", "money": 990, "content": "c", "video_nums": 3, "images": "{}",
                                   "category_id": 97},
    "article_collections_update": {"id": 1, "title": "t", "money": 990, "images": "{}", "content": "c",
                                   "video_nums": 3, "category_id": 97},
    "article_collections_delete": {"id": 1}, "article_collections_info": {"id": 1},
    "article_collections_list": {"page": 1, "limit": 5, "short_play": 0},
}
NOT_ENABLED = {"article_collections_create", "article_collections_update", "article_collections_delete",
               "article_collections_info", "article_collections_list"}


def prepared(tool: str) -> tuple[Episode, dict]:
    """有的工具需要先做一步：删除自己的评论要先发一条，发图微博要先上传图片，取消表态要先表态。"""
    ep = episode()
    if tool == "comments_destroy":
        cid = call(ep, "comments_create", id=OTHERS_POST, comment="待删除")[0]["result"]["idstr"]
        return ep, {"cid": cid}
    if tool == "statuses_upload_url_text":
        pid = call(ep, "statuses_upload_pic", pic="https://example.com/b.png")[0]["result"]["pic_id"]
        return ep, {"pic_id": pid, "status": "多图微博"}
    if tool == "attitudes_destroy":
        call(ep, "attitudes_create", id=ALICE_POST)
    return ep, ARGS[tool]


def test_every_tool_has_arguments_here():
    assert set(ARGS) == {tool["name"] for tool in DOMAIN.tools}


@pytest.mark.parametrize("tool", sorted(ARGS))
def test_every_tool_answers_in_the_real_envelope(tool):
    ep, args = prepared(tool)
    result, event = call(ep, tool, **args)
    assert result["mcp_tool"] == tool
    if tool in NOT_ENABLED:
        assert (result["success"], result["error_code"], result["status_code"]) == (False, "ARTICLE_200001", 400)
        return
    assert result["success"] is True, result
    assert result["method"] == ("POST" if tool in WRITE_TOOLS else "GET") and result["endpoint"].endswith(".json")
    if tool not in WRITE_TOOLS:
        assert event["changes"] == [], tool


# ---- 社交类 ----

def test_comment_lists_by_direction():
    ep = episode()
    call(ep, "comments_create", id=OTHERS_POST, comment="我在别人那评论")
    by_me = call(ep, "comments_by_me_biz")[0]["result"]["comments"]
    to_me = call(ep, "comments_to_me_biz")[0]["result"]["comments"]
    both = call(ep, "comments_timeline_biz")[0]["result"]["total_number"]
    assert [c["text"] for c in by_me] == ["我在别人那评论"]
    assert {c["user"]["screen_name"] for c in to_me} == {"跑步的阿杰", "南山生活圈"}
    assert both == len(by_me) + len(to_me)


def test_destroy_comment_only_own_and_hides_it():
    ep = episode()
    others, _ = call(ep, "comments_destroy", cid=ALICE_COMMENT)
    assert others["error_code"] == "WEIBO_20112"
    cid = call(ep, "comments_create", id=OTHERS_POST, comment="发错了")[0]["result"]["idstr"]
    _, event = call(ep, "comments_destroy", cid=cid)
    assert [c["collection"] for c in event["changes"]] == ["myComments"]
    assert all(c["idstr"] != cid for c in call(ep, "comments_show_all", id=OTHERS_POST)[0]["result"]["comments"])
    assert call(ep, "comments_destroy", cid=cid)[0]["error_code"] == "WEIBO_20201"


def test_attitude_destroy_and_like_again():
    ep = episode()
    base = call(ep, "statuses_show_batch_biz", ids=str(OTHERS_POST))[0]["result"]["statuses"][0]["attitudes_count"]
    call(ep, "attitudes_create", id=OTHERS_POST)
    assert call(ep, "attitudes_show_biz", id=OTHERS_POST)[0]["result"]["total_number"] == 1
    call(ep, "attitudes_destroy", id=OTHERS_POST)
    after = call(ep, "statuses_show_batch_biz", ids=str(OTHERS_POST))[0]["result"]["statuses"][0]["attitudes_count"]
    assert after == base and call(ep, "attitudes_destroy", id=OTHERS_POST)[0]["success"] is False
    assert call(ep, "attitudes_create", id=OTHERS_POST)[0]["success"] is True


def test_reposts_are_listed_under_the_original():
    ep = episode()
    call(ep, "statuses_repost", id=ALICE_POST, status="再转一次梧桐山")
    reposts = call(ep, "statuses_repost_timeline_biz", id=ALICE_POST)[0]["result"]["reposts"]
    assert [r["retweeted_status"]["idstr"] for r in reposts] == [str(ALICE_POST)]
    assert call(ep, "statuses_repost_timeline_biz", id=OTHERS_POST)[0]["error_code"] == "WEIBO_20112"


def test_mid_round_trip():
    for idstr in ("5200000000000004", "5368379688095150", "4900000000100003"):
        assert mid_to_id(id_to_mid(idstr)) == idstr
    ep = episode()
    mid = call(ep, "statuses_querymid_biz", id=str(OTHERS_POST), type=1)[0]["result"]["mid"]
    back = call(ep, "statuses_queryid_biz", mid=mid, type=1, isBase62=1)[0]["result"]["id"]
    assert back == str(OTHERS_POST)
    assert call(ep, "statuses_queryid_biz", mid=mid, type=1)[0]["error"] == "mid is invalid"


def test_other_users_timelines_and_counts():
    ep = episode()
    statuses = call(ep, "statuses_user_timeline_other", uid=1001)[0]["result"]["statuses"]
    assert statuses and {s["user"]["idstr"] for s in statuses} == {"1001"}
    counts = call(ep, "users_counts_batch_other", uids="1001,9999")[0]["result"]
    assert [row["id"] for row in counts] == [1001] and counts[0]["statuses_count"] == len(statuses)
    assert call(ep, "statuses_user_timeline_other", uid=9999)[0]["error_code"] == "WEIBO_20003"


def test_mentions_of_a_user():
    mentions = call(episode(), "statuses_mentions_other", uid=2001)[0]["result"]["statuses"]
    assert [s["idstr"] for s in mentions] == ["5200000000000103"]


def test_relationships_come_from_the_account():
    ep = episode()
    friends = call(ep, "friendships_friends_biz")[0]["result"]
    followers = call(ep, "friendships_followers_biz")[0]["result"]
    assert [u["screen_name"] for u in friends["users"]] == ["深圳天气通", "科技小站K", "跑步的阿杰", "南山生活圈"]
    assert friends["total_number"] == 4 and followers["total_number"] == 2
    assert call(episode(account="bob"), "friendships_friends_biz")[0]["result"]["users"] == []


def test_user_lookup_by_id_or_name_and_suggestions():
    ep = episode()
    users = call(ep, "users_show_batch_other", uids="1001", screen_name="南山生活圈")[0]["result"]["users"]
    assert [u["screen_name"] for u in users] == ["深圳天气通", "南山生活圈"]
    suggested = call(ep, "search_suggestions_users_biz", q="深圳")[0]["result"]
    assert [u["screen_name"] for u in suggested] == ["深圳天气通"]


def test_short_url_round_trip():
    ep = episode()
    short = call(ep, "short_url_shorten", url_long="https://example.com/x")[0]["result"]["urls"][0]["url_short"]
    expanded = call(ep, "short_url_expand", url_short=short)[0]["result"]["urls"][0]
    assert (expanded["result"], expanded["url_long"]) == (True, "https://example.com/x")
    assert call(ep, "short_url_expand", url_short="http://t.cn/none")[0]["result"]["urls"][0]["result"] is False


def test_pictures_make_searchable_picture_posts():
    ep = episode()
    pid = call(ep, "statuses_upload_pic", pic="https://example.com/c.png")[0]["result"]["pic_id"]
    posted = call(ep, "statuses_upload_url_text", pic_id=pid, status="深圳今天的晚霞")[0]["result"]
    assert posted["pic_ids"] == [pid]
    with_pictures = call(ep, "search_statuses_limited", q="晚霞", type=1, haspic=1)[0]["result"]["statuses"]
    assert [s["idstr"] for s in with_pictures] == [posted["idstr"]]
    assert call(ep, "statuses_upload_url_text", pic_id="006unknown", status="x")[0]["error_code"] == "WEIBO_10008"


def test_paid_articles_need_v_plus():
    ep = episode()
    paid = {"title": "t", "content": "c", "text": "x", "pay_type": "vclub"}
    assert call(ep, "article_publish", **paid)[0]["error_code"] == "ARTICLE_200001"
    published = call(ep, "article_publish", title="周末", content="正文", text="新文章", pay_type="free")[0]["result"]
    assert published["status"]["text"] == "新文章 《周末》"


# ---- 分析类 ----

def test_daily_statistics_cover_the_range_as_strings():
    rows = call(episode(), "users_statistic_biz", **WEEK)[0]["result"]["result"]
    assert [row["day"] for row in rows][0] == "2026-11-04" and len(rows) == 7
    assert all(isinstance(row["receive_read_count"], str) for row in rows)


def test_statistics_are_deterministic():
    a = call(episode(), "users_behavior_trend", **WEEK)[0]["result"]
    b = call(episode(), "users_behavior_trend", **WEEK)[0]["result"]
    assert a == b


@pytest.mark.parametrize("dates", [
    {"starttime": "2026-11-10", "endtime": "2026-11-04"},       # 起止颠倒
    {"starttime": "2026-11-04", "endtime": "2026-11-11"},       # 晚于今天
    {"starttime": "2026-07-01", "endtime": "2026-11-10"},       # 超过 90 天
    {"starttime": "11/04", "endtime": "2026-11-10"},            # 格式不对
])
def test_statistics_validate_the_range(dates):
    assert call(episode(), "users_statistic_biz", **dates)[0]["error_code"] == "WEIBO_10008"


def test_follower_shares_add_up():
    rows = call(episode(), "friendships_followers_location_count", uid="2001")[0]["result"]["result"]
    assert abs(sum(float(row["ratio"]) for row in rows) - 1) < 0.01


def test_rankings_follow_the_entertainment_hot_words():
    data = call(episode(), "wbindex_ranking_tvHot")[0]["result"]["data"]
    assert [item["name"] for item in data["result"]] == ["星河回声首映", "年末片单"]
    assert data["ext"]["ranking_time"] == "2026-11-10 12:00:00"


# ---- 试用版与余额不足 ----

def test_trial_account_blocks_the_recorded_tools():
    ep = episode(Fault(type="TRIAL_API_NOT_ALLOWED", at="start"))
    hot, event = call(ep, "search_hot_word_biz")
    assert (hot["error_code"], hot["status_code"], hot["error"]) == (
        "TRIAL_API_NOT_ALLOWED", 403, "该接口不在体验白名单内，请购买正式充值包")
    assert event["changes"] == []
    assert call(ep, "search_hot_word_biz")[0]["success"] is False             # 开局生效：一直不可用
    assert call(ep, "users_show_biz")[0]["success"] is True                    # 白名单内的照常


def test_trial_fault_at_call_blocks_once():
    ep = episode(Fault(type="TRIAL_API_NOT_ALLOWED", tool="users_show_biz", nth=1))
    assert call(ep, "users_show_biz")[0]["error_code"] == "TRIAL_API_NOT_ALLOWED"
    assert call(ep, "users_show_biz")[0]["success"] is True


def test_insufficient_balance_names_the_cost():
    ep = episode(Fault(type="INSUFFICIENT_BALANCE", at="start"))
    result, _ = call(ep, "friendships_followers_demographics_day", uid="2001", property="tag")
    assert (result["error_code"], result["status_code"]) == ("INSUFFICIENT_BALANCE", 402)
    assert "40000 Credits" in result["error"]
    assert call(ep, "users_statistic_biz", **WEEK)[0]["success"] is True        # 没录到价格的照常


def test_new_faults_reject_unknown_tools():
    with pytest.raises(ValueError):
        episode(Fault(type="INSUFFICIENT_BALANCE", tool="no_such_tool", nth=1))
