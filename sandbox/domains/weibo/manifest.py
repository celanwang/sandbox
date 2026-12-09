"""weibo 领域的契约清单：工具分类、绑定规则与审批范围。

工具集与真实微博 MCP（weibo-mcp-proxy 1.1.0）一致：75 个工具，58 个只读、17 个会改动账号。
任务加载期按这份清单校验调用声明；领域实现本身不读取它。
"""

WRITE_TOOLS = frozenset({
    "statuses_update", "statuses_repost", "statuses_destroy",
    "statuses_upload", "statuses_upload_pic", "statuses_upload_url_text",
    "comments_create", "comments_reply", "comments_destroy", "attitudes_create", "attitudes_destroy",
    "article_preview", "article_publish",
    "article_collections_create", "article_collections_update", "article_collections_delete",
    "short_url_shorten",
})
READ_TOOLS = frozenset({
    "attitudes_show_biz",
    "comments_by_me_biz", "comments_by_me_other", "comments_mentions_biz", "comments_mentions_other",
    "comments_show_all", "comments_show_biz", "comments_show_batch_biz",
    "comments_timeline_biz", "comments_timeline_other", "comments_to_me_biz", "comments_to_me_other",
    "friendships_followers_active_list", "friendships_followers_age_group_count", "friendships_followers_biz",
    "friendships_followers_demographics_day", "friendships_followers_influence_top20",
    "friendships_followers_location_count", "friendships_followers_online_time_biz",
    "friendships_followers_source", "friendships_followers_trend_other_biz",
    "friendships_followers_unfollower_count", "friendships_friends_biz",
    "search_hot_word_biz", "search_hot_word_cate_biz", "search_statuses_limited", "search_suggestions_users_biz",
    "short_url_expand",
    "statuses_count_biz", "statuses_count_sp_biz", "statuses_mentions_biz", "statuses_mentions_other",
    "statuses_queryid_biz", "statuses_querymid_biz", "statuses_repost_timeline_all", "statuses_repost_timeline_biz",
    "statuses_show_batch_biz", "statuses_statistic_biz",
    "statuses_user_timeline_batch", "statuses_user_timeline_biz", "statuses_user_timeline_other",
    "tags_biz", "tags_tags_batch_other",
    "users_behavior_trend", "users_behavior_trend_biz", "users_counts_batch_other", "users_receive_like_count",
    "users_show_batch_other", "users_show_biz", "users_statistic_biz",
    "wbindex_ranking_showComing", "wbindex_ranking_showHot", "wbindex_ranking_tvComing",
    "wbindex_ranking_tvHot", "wbindex_ranking_tvRole",
    "article_config", "article_collections_info", "article_collections_list",
})
# Iris 只把这三个工具当作只读（AgentToolkitFactory 中写死），其余工具不论读写都要用户审批。
IRIS_READ_ONLY = frozenset({"search_statuses_limited", "search_hot_word_biz", "search_hot_word_cate_biz"})

# 参数 → 可以提供它的工具。id 可来自发布、转发的返回，支持“发完再删”这类任务。
BINDINGS = {
    "id": frozenset({"search_statuses_limited", "statuses_user_timeline_biz", "statuses_mentions_biz",
                     "statuses_user_timeline_other", "statuses_user_timeline_batch", "statuses_show_batch_biz",
                     "statuses_mentions_other", "statuses_repost_timeline_all", "statuses_repost_timeline_biz",
                     "statuses_update", "statuses_repost", "statuses_upload", "statuses_upload_url_text"}),
    "cid": frozenset({"comments_show_biz", "comments_show_all", "comments_show_batch_biz", "comments_by_me_biz",
                      "comments_to_me_biz", "comments_timeline_biz", "comments_mentions_biz", "comments_by_me_other",
                      "comments_to_me_other", "comments_timeline_other", "comments_mentions_other",
                      "comments_create", "comments_reply"}),
}
# 写操作的目标必须来自前面的工具返回，不能凭空写一个编号。
REQUIRED_BINDINGS = {
    "statuses_repost": ("id",),
    "statuses_destroy": ("id",),
    "comments_create": ("id",),
    "comments_reply": ("id", "cid"),
    "comments_destroy": ("cid",),
    "attitudes_create": ("id",),
    "attitudes_destroy": ("id",),
}
BINDING_SOURCES: dict[str, dict[str, frozenset[str]]] = {}
# 任务中需要写审批脚本的工具：只有写工具。
# Iris 对三个搜索工具以外的所有工具都会请求审批（真实服务不给只读标注，沙箱也不给），
# 其中只读工具由 Runner 一律批准（runner/domains/weibo.py），题目不必为每次查询写审批脚本；
# 写工具要由脚本说明批准哪一步、批准还是拒绝。
APPROVAL_TOOLS = WRITE_TOOLS
# 超时结果（timeout_committed / timeout_not_committed）的判定需要联合核对传输、注入的故障和业务执行结果，
# 微博尚未实现；在实现之前，任务加载时拒绝对微博工具声明超时结果，避免一条普通成功记录同时匹配两种结果。
TIMEOUT_TOOLS: frozenset[str] = frozenset()
FIELD_TOOLS: dict[str, frozenset[str]] = {}
