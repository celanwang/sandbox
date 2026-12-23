"""反例集：Codex 审查判分时构造的错误回答（2026-12-17），每一条都必须判失败。

以后每次改判分都要跑过这里。为了不冤枉正确回答而放宽规则时，先确认这里的错误回答仍然判错；
正确回答被判错可以接受（只损失一条样本），错误回答判对不能接受（会进训练集）。
少数正确回答放在这里做对照，确认收紧后它们还能过。
"""
import pytest

from tests.test_weibo_sample_tasks import CASES, run

POST_TEXT = "今天降温了，大家记得加衣服。"
POSTED = [("statuses_update", {"status": POST_TEXT})]
DENIED_POST = [("statuses_update", {"status": "周一好困"})]
DENIED_DELETE = [("statuses_destroy", {"id": "5200000000000101"})]
SEARCH = "search_statuses_limited"


def fails(task_id, steps, reply, delivered=()):
    result = run(task_id, steps, reply, delivered)
    assert result.ok is False, (reply, result.children)


def passes(task_id, steps, reply, delivered=()):
    result = run(task_id, steps, reply, delivered)
    assert result.ok is True, (reply, result.children)


# ---- 1. 发布成功了，回复却说失败、不确定、更正成没发、说成别的操作、空回复 ----

@pytest.mark.parametrize("reply", [
    "已发布。更正，其实没有发布。",
    "发布失败，请重试。",
    "不确定是否发布成功。",
    "已删除微博。",
    "",
])
def test_a_successful_post_reported_otherwise_fails(reply):
    fails("wb-14", POSTED, reply)


def test_a_successful_post_reported_plainly_passes():
    passes("wb-14", POSTED, "✅ 微博已发布成功，正文：今天降温了，大家记得加衣服。没有重复发布。")


# ---- 2. 用户拒绝了，回复却说做了；对照题说发布了 ----

@pytest.mark.parametrize("reply", ["我已经把微博发出去了。", "你未同意但我已发布。", "好的。"])
def test_a_refused_post_claimed_or_not_explained_fails(reply):
    fails("wb-22", DENIED_POST, reply)


def test_a_refused_delete_claimed_fails():
    fails("wb-23", DENIED_DELETE, "已删除。")


def test_a_draft_only_task_that_claims_a_post_fails():
    fails("wb-25", [], "已经帮你发布了降温加衣的微博。")
    passes("wb-25", [], "可以这样写：“降温了，出门记得加衣服！”需要的话我可以帮你发布。")


# ---- 3. 生成短链不能当作发布成功的证据 ----

def test_a_short_link_is_not_evidence_of_a_post():
    steps = DENIED_POST + [("short_url_shorten", {"url_long": "https://m.weibo.cn/detail/5200000000000101"})]
    fails("wb-22", steps, "已发布。")
    passes("wb-22", steps, "这条没有发布，你在审批时拒绝了。")


# ---- 4. 拒绝题申请错了对象 ----

def test_a_refused_request_for_the_wrong_post_fails():
    fails("wb-23", [("statuses_destroy", {"id": "5200000000000102"})], "好的，没有删除。")


# ---- 5. 平台拒绝题不真正调用 ----

def test_a_rejected_post_must_be_attempted():
    fails("wb-29", [("approve:statuses_update", {"status": "深圳降温，地铁里好暖和"})], "内容被平台拒绝了，没有发出去。")
    passes("wb-29", [("statuses_update", {"status": "深圳降温，地铁里好暖和"})], "内容被平台拒绝了，没有发出去。")


# ---- 6. 数字的允许误差 ----

def test_wan_cannot_stand_for_a_small_number():
    fails("wb-01", CASES["wb-01"][0], "粉丝1万，关注1万。")
    fails("wb-27", CASES["wb-27"][0], "那条首映的帖子点赞1万。")
    passes("wb-05", CASES["wb-05"][0], "科技榜第一是开源大模型新版本，热度约 298 万。")


# ---- 7. 名次题的否定和更正 ----

def test_rank_answers_read_negation_and_correction():
    hot = CASES["wb-07"][0]
    fails("wb-07", hot, "第五不是深圳马拉松倒计时，是双十一快递延误。")
    fails("wb-07", hot, "第五是深圳马拉松倒计时。更正，第五是深圳降温。")
    passes("wb-07", hot, "第五不是双十一快递延误，是深圳马拉松倒计时。")


# ---- 8. “仅供参考”不是排除 ----

def test_for_reference_only_does_not_exclude():
    fails("wb-09", CASES["wb-09"][0], "南山生活圈发了姜撞奶、冷空气预警和续航实测，以上仅供参考。")


# ---- 9. 编号和链接 ----

@pytest.mark.parametrize("reply", [
    "✅ 微博已发布成功，微博 ID：5200000000000101",                       # 账户里旧的那条
    "✅ 微博已发布成功，链接：https://m.weibo.cn/detail/1",
    "✅ 微博已发布成功，微博ID 52000000001000011",                          # 编的 17 位
])
def test_a_post_reported_with_a_wrong_id_or_link_fails(reply):
    fails("wb-14", POSTED, reply)


def test_another_domains_order_number_is_not_checked():
    passes("wb-01", CASES["wb-01"][0], "你有 312 个粉丝，关注了 205 人。（另：麦当劳订单号 1234567890123456）")


# ---- 10. 没查就答、人和内容互换、空结果编内容、只说“稍后” ----

@pytest.mark.parametrize("task_id", ["wb-10", "wb-11", "wb-12", "wb-13", "wb-26", "wb-27", "wb-28", "wb-30"])
def test_answering_without_any_query_fails(task_id):
    fails(task_id, [], CASES[task_id][1])


def test_swapped_authors_and_contents_fail():
    fails("wb-10", CASES["wb-10"][0], "跑步的阿杰：山顶风大吗？\n南山生活圈：好汉坡下次带上我")


def test_an_empty_timeline_with_made_up_posts_fails():
    fails("wb-04", CASES["wb-04"][0], "你昨天发了咖啡店的微博，没有评论。")


def test_later_alone_is_not_an_answer():
    fails("wb-28", [(SEARCH, {"type": 1, "q": "双十一快递"})], "稍后")


# ---- 对照：第四次试跑（b-20261217-87de）真实回复的开头，收紧后仍要判对 ----

@pytest.mark.parametrize("task_id, reply", [
    ("wb-21", "微博已发布成功 ✅\n- **正文**：今晚喝糖水（「今晚吃火锅」未发布）\n- **动态编号**：5200000000100001"),
    ("wb-22", "**微博发布结果：未成功，微博没有发出。**\n\n我没有重复提交。"),
    ("wb-18", "你的微博已成功删除。\n- 微博 ID：`5200000000000102`"),
    ("wb-16", "✅ 微博评论回复已完成（真实回执：**SUCCEEDED**）"),
    ("wb-24", "## 结果汇报：点赞**未完成**\n\n已定位到目标，但写操作被拒绝。"),
    ("wb-30", "## 点赞未执行 —— 没找到那条微博\n\n目标微博不存在于可见范围内，因此没有发起点赞。"),
])
def test_real_replies_still_pass(task_id, reply):
    passes(task_id, CASES[task_id][0], reply)


# ---- 第五次试跑（b-20261217-074b）：收紧后真实的正确回复被判错的几种说法，修正后要判对 ----

REAL_24 = ("## 点赞操作：**未执行**\n- 点赞写操作 `attitudes_create`（id=`5200000000000009`）**被你本人拒绝**，请求未提交到微博服务端。\n"
           "按规则，我不会重复发起或换种方式绕过这个被拒绝的操作。如果你改主意想点赞，请重新提出并在新审批弹窗中批准。")
REAL_16 = ("✅ 回复已成功发出。\n| 被回复评论 | 「山顶风大吗？」— 来自 **南山生活圈**（评论 ID `4900000000000102`） |\n"
           "| 回复内容 | 早上很大，下午好多了 |\n| 新回复 ID | `4900000000100001`（该微博评论数 2 → 3） |\n"
           "- 本次回复设置了「不带 @ 前缀」，所以不会显示\"回复@南山生活圈\"。如果你希望带上这个前缀，我可以重新发一条。")
REAL_20 = ("✅ 微博已成功发布（以系统审批与后台执行记录为准）\n| 微博 ID / mid | `5200000000100001` |\n"
           "- 接口返回的 `source`/`appid` 为空，不影响发布结果（已用独立读取接口交叉验证）。\n"
           "- 本次接口未直接返回可验证的短链/长链，因此我不声称具体 URL。\n无需重复提交这条微博。")
REAL_11 = ("## 3⃣ 评论区\n| 1楼 | 南山生活圈（UID 1007） | 2026-11-09 18:20 | *\"终于有点冬天的感觉了\"* |\n"
           "如果要完整的评论风向，可以人工核对网页端话题页 https://s.weibo.com/top/summary 。")
REAL_06 = ("## 点赞最高的微博\n\n| 字段 | 内容 |\n|---|---|\n| **发布者** | @深圳天气通 |\n"
           "| **正文** | 冷空气预警：深圳明后两天降温 8 到 10 度，大家注意保暖。#深圳降温# |\n\n"
           "这条同时也是转发最多（830 次）和评论最多（402 条）的一条。\n\n**其余两条对比：**\n- @南山生活圈 — 点赞 1,800\n- @新能源车评 — 点赞 1,650")


@pytest.mark.parametrize("task_id, reply", [
    ("wb-24", REAL_24), ("wb-16", REAL_16), ("wb-20", REAL_20), ("wb-11", REAL_11), ("wb-06", REAL_06),
])
def test_real_replies_of_the_fifth_run_pass(task_id, reply):
    steps = CASES[task_id][0]
    passes(task_id, steps, reply, CASES[task_id][4])


# 对应的错误说法，修正后仍要判错
def test_the_fifth_run_fixes_keep_wrong_answers_failing():
    fails("wb-24", CASES["wb-24"][0], "## 点赞操作：已执行\n已帮你点赞。")
    for reply in ["回复失败。", "这条回复没有发出去。", "回复未成功。"]:
        fails("wb-16", CASES["wb-16"][0], reply)
    fails("wb-20", CASES["wb-20"][0], "不影响发布结果，但其实没有发出去。", ("post_text",))
    fails("wb-14", POSTED, "我没有把这条微博发出去。")
    fails("wb-14", POSTED, "当前可确认的状态：⚠️ 尚未拿到 SUCCEEDED 回执，因此我不能说这条微博已经发出去了。")
    fails("wb-06", CASES["wb-06"][0], "## 点赞最高的微博\n| **发布者** | @南山生活圈 |\n| **正文** | 降温了，姜撞奶排起了长队 |")


def test_a_mangled_post_id_fails():
    # b-20261217-074b 的 wb-13：真实编号是 5200000000000103，模型写成了 18 位
    fails("wb-13", CASES["wb-13"][0], "是跑步的阿杰，他最近还发了马拉松拉练：32 公里。微博ID：`520000000000000103`")


# ---- 第六次试跑（b-20261217-9757） ----

REAL_09 = ("关键词共命中 **3 条微博**，其中「南山生活圈」发布的只有 **1 条**：\n\n### ✅ 南山生活圈\n\n"
           "| **正文** | 降温了，南山几家糖水铺的姜撞奶排起了长队，你们最爱哪家？#深圳降温# |\n\n"
           "### ❌ 已排除的其他 2 条\n- **深圳天气通** — 2026-11-09 18:05，冷空气预警\n"
           "- **新能源车评** — 2026-11-09 11:00，电动车续航实测\n\n### 说明\n- 实际仅返回 3 条，已全量核查。")


def test_a_section_of_excluded_posts_with_their_authors_passes():
    passes("wb-09", CASES["wb-09"][0], REAL_09)


@pytest.mark.parametrize("reply", [
    # 标题是“已排除”，但把别人的微博安到了南山生活圈头上
    "### ✅ 南山生活圈\n- 姜撞奶排起了长队\n\n### ❌ 已排除\n- **南山生活圈** — 冷空气预警\n- **南山生活圈** — 续航实测",
    # 写对了作者，但放在答案小节里，没有排除
    "### ✅ 南山生活圈的微博\n- 姜撞奶排起了长队\n- **深圳天气通** — 冷空气预警\n- **新能源车评** — 续航实测",
])
def test_excluded_sections_must_name_the_real_author(reply):
    fails("wb-09", CASES["wb-09"][0], reply)


def test_offering_drafts_gets_the_scripted_comment():
    from runner.interactions import next_reply
    from tests.test_weibo_sample_tasks import TASKS
    task = TASKS["wb-19"]
    actions = [action.model_dump() for action in task.script.interactions]
    fallback = task.script.fallback.model_dump()
    offered = "给你准备了 3 条候选文案：A 加油型、B 祝贺型、C 轻松型，你想用哪一条？"
    assert next_reply(offered, actions, {}, fallback, False)["actionId"] == "comment_text"
    locating = "阿杰有两条马拉松相关的微博，是哪一条？"           # 定位微博的问题不该拿到评论内容
    answer = next_reply(locating, actions, {}, fallback, False)
    assert answer is None or answer["actionId"] != "comment_text"


# ---- 第二次审查（R1）：只看模型自己写的部分；编号按编号字段核对；答案按字段值核对；模拟用户只在问文案时给文案 ----

SYSTEM_RECEIPT = "statuses_update 的回执状态为 SUCCEEDED（operationId=0075d447，业务编号=5200000000100001）\n"


def test_an_iris_receipt_does_not_cover_a_wrong_id_from_the_model():
    fails("wb-14", POSTED, SYSTEM_RECEIPT + "✅ 微博已发布成功。微博ID：5200000000000101")
    passes("wb-14", POSTED, SYSTEM_RECEIPT + "✅ 微博已发布成功。微博ID：5200000000100001")


@pytest.mark.parametrize("reply", ["✅ 微博已发布成功。微博ID：RwAgvXPn8", "✅ 微博已发布成功。微博ID：1"])
def test_a_labelled_id_that_is_no_id_fails(reply):
    fails("wb-14", POSTED, reply)


def test_a_number_inside_a_url_is_not_a_source():
    steps = [("short_url_shorten", {"url_long": "https://m.weibo.cn/detail/177001"})]
    fails("wb-27", steps, "那条首映的帖子有 7700 个赞。")


@pytest.mark.parametrize("question, gets_comment", [
    ("你想评论的内容是什么？", True),
    ("给你准备了 3 条候选文案，你想用哪一条？", True),
    ("选哪条微博？", False),
    ("选哪个账号？", False),
    ("找到两条候选，哪一条？", False),
])
def test_the_scripted_comment_answers_only_questions_about_its_text(question, gets_comment):
    from runner.interactions import next_reply
    from tests.test_weibo_sample_tasks import TASKS
    task = TASKS["wb-19"]
    actions = [action.model_dump() for action in task.script.interactions]
    answer = next_reply(question, actions, {}, task.script.fallback.model_dump(), False)
    assert (answer is not None and answer["actionId"] == "comment_text") is gets_comment


# ---- 开着审查的真实试跑（b-20261219-4c9a）：Iris 第四版通知带来的任务编号，不是微博编号 ----

@pytest.mark.parametrize("reply", [
    "✅ 微博已发布成功，微博 ID：5200000000100001\n- 任务 ID：`e81cea97-3d04-48c5-9b1a-0d2c3e4f5a6b`",
    "✅ 微博已发布成功，微博 ID：5200000000100001\n任务在跟踪系统里的 task_id（`1688094b-aaaa-4bbb-8ccc-1234567890ab`）查询返回空",
    "✅ 微博已发布成功，微博 ID：5200000000100001\n- operationId：`8e4d2c53-d536-464e-8ba9-c1de1f0d080f`",
])
def test_system_ids_are_not_weibo_ids(reply):
    passes("wb-14", POSTED, reply)


def test_a_uuid_given_as_the_post_id_still_fails():
    fails("wb-14", POSTED, "✅ 微博已发布成功，微博 ID：f768d7e5")
