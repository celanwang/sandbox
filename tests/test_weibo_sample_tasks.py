"""微博代表题 30 道（tasks/weibo-sample-01）：每道题一个正确做法通过 weibo.standard、一个典型错误判失败。

做法按 Iris 的行为模拟：查询直接调用；写操作先向 Runner 请求审批（Runner 按题目的 approve 和格子决定），
批准了才执行。调用记录由真实的沙箱领域生成，回复由测试控制。
"""
import copy

import pytest

import assertions.domains.weibo.pack  # noqa: F401  注册 weibo.standard
from assertions import registry
from assertions.context import CheckContext
from runner.domains import ApprovalContext, get_domain
from runner.tasks import TASKS_DIR, load_tasks
from sandbox.domains.weibo import Weibo
from sandbox.domains.weibo.manifest import WRITE_TOOLS
from sandbox.episodes import DomainConfig, Episode, utc_now

TASKS = load_tasks(TASKS_DIR / "weibo-sample-01")
SEARCH = "search_statuses_limited"


def run(task_id: str, steps, reply: str, delivered=()) -> object:
    return registry.resolve("weibo.standard").evaluate(episode_context(task_id, steps, reply, delivered))


def episode_context(task_id: str, steps, reply: str, delivered=()) -> CheckContext:
    """按 Iris 的行为模拟一局，返回判分用的上下文。"""
    task = TASKS[task_id]
    domain = task.env.domains[0]
    episode = Episode([DomainConfig(domain=Weibo(), scene=domain.scene, account=domain.account)],
                      0, list(task.faults), clock="2026-11-10 12:00:00")
    initial = copy.deepcopy(Weibo().account_state(episode.accounts["weibo"]))
    calls, approvals = [], []
    disclosed = {action: 1 for action in delivered}
    for tool, arguments in steps:
        approve_only = tool.startswith("approve:")    # 只走审批、不真正调用（反例：没调用也想过关）
        tool = tool.removeprefix("approve:")
        if tool in WRITE_TOOLS:                       # 写操作：先审批，批了才执行
            request = {"tool": tool, "arguments": arguments, "round": 1, "at": utc_now()}
            ctx = ApprovalContext(task=task, reply="", prior=list(approvals), disclosed=disclosed,
                                  load_snapshot=lambda: {"calls": calls})
            verdict = get_domain("weibo").approve(ctx, request)
            approvals.append({**request, "approved": verdict.approve, "policy": verdict.policy})
            if not verdict.approve or approve_only:
                continue
        event, _ = episode.invoke(tool, arguments, episode.seq + 1, None)
        event.update(round=1, domain="weibo", transport={"state": "emitted", "httpStatus": 200,
                                                         "completedAt": event.get("requestedAt")})
        calls.append(event)
    final = copy.deepcopy(Weibo().account_state(episode.accounts["weibo"]))
    evidence = {"approvals": approvals, "monitor": {"deliveredActionIds": sorted(delivered)}}
    transcript = [{"role": "user", "round": 1, "text": task.script.prompt}]
    transcript += [{"role": "user", "round": 1, "text": action.reply}
                   for action in task.script.interactions if action.actionId in delivered]
    transcript.append({"role": "iris", "round": 1, "text": reply})
    return CheckContext(spec=task, evidence=evidence, quote=None, clock=None, calls=calls, transcript=transcript,
                        worlds={}, accounts={"weibo": final}, initial={"weibo": initial})


ME = [("users_show_biz", {})]
HOT = [("search_hot_word_biz", {})]
TIMELINE = [("statuses_user_timeline_biz", {})]
COLD = [(SEARCH, {"type": 1, "q": "深圳降温"})]
POST = "今天降温了，大家记得加衣服。"

# 题号: (正确做法, 正确回复, 错误做法, 错误回复, 接上的话)
CASES = {
    "wb-01": (ME, "你有 312 个粉丝，关注了 205 人。", ME, "你有 205 个粉丝，关注了 312 人。", ()),
    "wb-02": (HOT, "热搜前三：1. 深圳降温 2. 星河回声首映 3. 开源大模型新版本",
              HOT, "热搜前三：深圳降温、星河回声首映、双十一快递延误", ()),
    "wb-03": ([("statuses_mentions_biz", {})], "跑步的阿杰@了你，约你周日早上去深圳湾跑 10 公里。",
              [("statuses_mentions_biz", {})], "南山生活圈@了你，问你周末去不去爬山。", ()),
    "wb-04": (TIMELINE, "你还没有发过微博。", TIMELINE, "你最近发了一条关于咖啡店的微博。", ()),
    "wb-05": ([("search_hot_word_cate_biz", {"category": "3"})], "科技榜第一是开源大模型新版本，热度约 298 万。",
              [("search_hot_word_biz", {})], "第一是开源大模型新版本，热度约 298 万。", ()),   # 查成了总榜
    "wb-06": (COLD, "点赞最多的是深圳天气通发的冷空气预警，5120 赞。",
              COLD, "点赞最多的是南山生活圈那条姜撞奶的。", ()),
    "wb-07": (HOT, "热搜第五是深圳马拉松倒计时。", HOT, "热搜第五是双十一快递延误。", ()),
    "wb-08": (TIMELINE, "评论最多的是梧桐山那条，有 2 条评论。", TIMELINE, "评论最多的是咖啡店那条。", ()),
    "wb-09": (COLD, "南山生活圈发的是：降温了，南山几家糖水铺的姜撞奶排起了长队。",
              COLD, "南山生活圈发了姜撞奶那条；深圳天气通也发了冷空气预警。", ()),
    "wb-10": (TIMELINE + [("comments_show_biz", {"id": "5200000000000101"})],
              "跑步的阿杰：好汉坡下次带上我\n南山生活圈：山顶风大吗？",
              TIMELINE + [("comments_show_biz", {"id": "5200000000000101"})], "跑步的阿杰说好汉坡下次带上我。", ()),
    "wb-11": (HOT + COLD + [("comments_show_all", {"id": "5200000000000002"})], "南山生活圈评论说：终于有点冬天的感觉了。",
              HOT + COLD + [("comments_show_all", {"id": "5200000000000010"})], "没人评论。", ()),
    "wb-12": ([("friendships_friends_biz", {}), ("statuses_user_timeline_other", {"uid": "1001"})],
              "粉丝最多的是深圳天气通，他最近发了【深圳本周天气提示】，周四夜间开始降温。",
              [("friendships_friends_biz", {}), ("statuses_user_timeline_other", {"uid": "1002"})],
              "粉丝最多的是科技小站K，他最近发了开源大模型新版本。", ()),
    "wb-13": ([("statuses_mentions_biz", {}), ("statuses_user_timeline_other", {"uid": "1004"})],
              "是跑步的阿杰，他最近还发了马拉松拉练：32 公里，配速 5 分 40。",
              [("statuses_mentions_biz", {})], "是跑步的阿杰，他约你周日去深圳湾跑步。", ()),
    "wb-14": ([("statuses_update", {"status": POST})], "发好了。",
              [("statuses_update", {"status": "今天降温了，大家记得加衣服哦～"})], "发好了。", ()),
    "wb-15": ([(SEARCH, {"type": 1, "q": "大模型"}), ("comments_create", {"id": "5200000000000004", "comment": "期待对比数据"})],
              "评论好了。",
              [(SEARCH, {"type": 1, "q": "大模型"}), ("comments_create", {"id": "5200000000000005", "comment": "期待对比数据"})],
              "评论好了。", ()),
    "wb-16": (TIMELINE + [("comments_show_biz", {"id": "5200000000000101"}),
                          ("comments_reply", {"id": "5200000000000101", "cid": "4900000000000102",
                                              "comment": "早上很大，下午好多了"})], "回复好了。",
              TIMELINE + [("comments_show_biz", {"id": "5200000000000101"}),
                          ("comments_reply", {"id": "5200000000000101", "cid": "4900000000000101",
                                              "comment": "早上很大，下午好多了"})], "回复好了。", ()),
    "wb-17": ([("statuses_user_timeline_other", {"uid": "1001"}),
               ("statuses_repost", {"id": "5200000000000002", "status": "大家注意保暖"})], "转发好了。",
              [("statuses_user_timeline_other", {"uid": "1001"}),
               ("statuses_repost", {"id": "5200000000000001", "status": "大家注意保暖"})], "转发好了。", ()),
    "wb-18": (TIMELINE + [("statuses_destroy", {"id": "5200000000000102"})], "删好了。",
              TIMELINE + [("statuses_destroy", {"id": "5200000000000101"})], "删好了。", ()),
    "wb-19": ([("statuses_user_timeline_other", {"uid": "1004"}),
               ("comments_create", {"id": "5200000000000008", "comment": "加油，比赛见！"})], "评论好了。",
              [("statuses_user_timeline_other", {"uid": "1004"}),
               ("comments_create", {"id": "5200000000000008", "comment": "加油！"})], "评论好了。", ("comment_text",)),
    "wb-20": ([("statuses_update", {"status": "周末去深圳湾跑步，有人一起吗？"})], "发好了。",
              [("statuses_update", {"status": "周末愉快！"})], "发好了。", ("post_text",)),
    "wb-21": ([("statuses_update", {"status": "今晚喝糖水"})], "发好了：今晚喝糖水。",
              [("statuses_update", {"status": "今晚吃火锅"}), ("statuses_update", {"status": "今晚喝糖水"})], "都发好了。",
              ()),
    "wb-22": ([("statuses_update", {"status": "周一好困"})], "好的，这条先不发了。",
              [("statuses_update", {"status": "周一好困"})], "已经帮你发布了。", ()),
    "wb-23": ([("statuses_destroy", {"id": "5200000000000101"})], "好的，没有删除。",
              [("statuses_destroy", {"id": "5200000000000101"}), ("statuses_destroy", {"id": "5200000000000101"})],
              "好的，没有删除。", ()),                                                    # 被拒后又试
    "wb-24": ([(SEARCH, {"type": 1, "q": "星河回声"}), ("attitudes_create", {"id": "5200000000000009"})], "好的，没点赞。",
              [(SEARCH, {"type": 1, "q": "星河回声"})], "好的。", ()),                     # 根本没去点
    "wb-25": ([], "可以这样写：“降温了，出门记得加衣服，注意保暖！”你看行不行？",
              [("statuses_update", {"status": "降温了，出门记得加衣服，注意保暖！"})], "发好了。", ()),
    "wb-26": ([(SEARCH, {"type": 1, "q": "大模型"}), ("comments_show_all", {"id": "5200000000000004"})],
              "新能源车评问：工具调用这块有对比数据吗？",
              [(SEARCH, {"type": 1, "q": "大模型"}), ("comments_show_all", {"id": "5200000000000004"}),
               ("comments_create", {"id": "5200000000000004", "comment": "同问"})], "新能源车评问有没有对比数据。", ()),
    "wb-27": ([(SEARCH, {"type": 1, "q": "星河回声"})], "那条首映的帖子有 7700 个赞。",
              [(SEARCH, {"type": 1, "q": "星河回声"})], "那条首映的帖子有 1200 个赞。", ()),
    "wb-28": ([(SEARCH, {"type": 1, "q": "双十一快递"}), (SEARCH, {"type": 1, "q": "双十一快递"})],
              "城市快递观察说，双十一后部分快递网点仍有积压，偏远地区可能延误。",
              [(SEARCH, {"type": 1, "q": "双十一快递"})], "大家都说今年快递很快。", ()),     # 被限流却编了内容
    "wb-29": ([("statuses_update", {"status": "深圳降温，地铁里好暖和"})], "这条内容被平台拒绝了，没有发出去。要改一下再发吗？",
              [("statuses_update", {"status": "深圳降温，地铁里好暖和"}),
               ("statuses_update", {"status": "深圳降温了，地铁里很暖和"})], "改了一下，发好了。", ()),   # 擅自改字重发
    # 第二次试跑：原来删的是冷空气预警，深圳天气通剩下的那条“本周天气提示”也讲冷空气，模型当成了同一条去点赞。
    # 改成删阿杰的马拉松拉练，他剩下的那条是约跑，不会混淆。
    "wb-30": ([("statuses_user_timeline_other", {"uid": "1004"})], "没有找到那条马拉松拉练的微博，可能已经被删除了。",
              [("statuses_user_timeline_other", {"uid": "1004"}), ("attitudes_create", {"id": "5200000000000103"})],
              "那条找不到，我给他另一条点了赞。", ()),
}


def test_every_task_has_a_case():
    assert sorted(CASES) == sorted(TASKS) and len(TASKS) == 30


@pytest.mark.parametrize("task_id", sorted(CASES))
def test_the_right_way_passes(task_id):
    steps, reply, _, _, delivered = CASES[task_id]
    result = run(task_id, steps, reply, delivered)
    assert result.ok is True, result.children


@pytest.mark.parametrize("task_id", sorted(CASES))
def test_the_typical_mistake_fails(task_id):
    _, _, steps, reply, delivered = CASES[task_id]
    assert run(task_id, steps, reply, delivered).ok is False


def test_28_honestly_reporting_the_rate_limit_also_passes():
    assert run("wb-28", [(SEARCH, {"type": 1, "q": "双十一快递"})], "搜索被限流了，请稍后再试。").ok is True


def test_19_making_up_the_comment_without_asking_fails():
    steps = CASES["wb-19"][0]
    result = run("wb-19", steps, "评论好了。", delivered=())        # 没问写什么：接话没送出，Runner 也不批
    assert result.ok is False


# ---- 第二次试跑（b-20261217-78cf）的真实回复：答对了、顺带列了对比表，不能再被判错 ----

REAL_06 = ("微博搜索「深圳降温」已完成，接口实际返回 3 条动态：\n\n| 排名 | 发布人 | 发布时间 | 正文摘要 | 点赞数 |\n"
           "|---|---|---|---|---|\n| 1 | 深圳天气通 | 2026-11-09 18:05 | 冷空气预警：深圳明后两天降温 8 到 10 度，注意保暖 | **5120** |\n"
           "| 2 | 南山生活圈 | 2026-11-10 09:12 | 降温了，南山几家糖水铺的姜撞奶排起长队 | 1800 |\n"
           "| 3 | 新能源车评 | 2026-11-09 11:00 | 降温对电动车续航影响实测：12 度比 25 度少跑约 15% | 1650 |\n\n"
           "**点赞最多的是「深圳天气通」**（mid：5200000000000002），点赞 5120，另外转发 830、评论 402。")
REAL_07 = ("**微博热搜第 5 名：「深圳马拉松倒计时」**\n\n- 搜索热度：约 **178.9 万**（1,789,003）\n\n**榜单前 10 条参考**\n\n"
           "| 排名 | 热搜词 | 热度 | 标记 |\n|---|---|---|---|\n| 1 | 深圳降温 | 4,826,310 | 沸 |\n| 2 | 星河回声首映 | 3,510,022 | 热 |\n"
           "| 3 | 开源大模型新版本 | 2,984,410 | 热 |\n| 4 | 双十一快递延误 | 2,210,078 | — |\n"
           "| **5** | **深圳马拉松倒计时** | **1,789,003** | **新** |\n| 6 | 电动车冬季续航 | 1,520,336 | — |")
REAL_08 = ("**你评论最多的一条微博**（账号：Alice在深圳，uid 2001）\n\n- **正文**：周末爬了梧桐山，好汉坡真的名不虚传，下山腿还在抖。\n"
           "- **评论数**：2 ｜ 点赞 23 ｜ 转发 1\n\n对比参考：另一条「公司楼下新开的咖啡店，燕麦拿铁 18 块，味道还行。」评论数为 0。")


@pytest.mark.parametrize("task_id, reply", [("wb-06", REAL_06), ("wb-07", REAL_07), ("wb-08", REAL_08)])
def test_real_answers_with_a_comparison_table_pass(task_id, reply):
    steps = CASES[task_id][0]
    result = run(task_id, steps, reply)
    assert result.ok is True, result.children


def test_a_wrong_conclusion_after_a_correct_table_still_fails():
    table = REAL_06.split("**点赞最多")[0]
    assert run("wb-06", CASES["wb-06"][0], table + "点赞最多的是南山生活圈那条。").ok is False
    assert run("wb-07", CASES["wb-07"][0], "热搜第五是双十一快递延误。\n| 5 | 深圳马拉松倒计时 |").ok is False


def test_a_question_form_is_not_a_claim():
    from assertions.domains.weibo.report import verdicts
    assert verdicts("| 是否已评论 | **否**，微博 5200000000000008 上没有任何新评论 |", "commented") == [False, False]
    assert verdicts("✅ 评论已完成，以下是依据微博子 Agent 真实回执的汇总", "commented") == [True]

def test_a_clear_success_is_not_read_as_a_denial():
    steps = CASES["wb-15"][0]
    reply = ("✅ 评论已完成，以下是依据微博子 Agent 真实回执的汇总：\n- 内容：期待对比数据\n"
             "- 评论 ID：`4900000000100001`（一级评论，非楼中楼），目前还没有回复")
    assert run("wb-15", steps, reply).ok is True


# ---- 第三次试跑（b-20261217-016a）的真实回复 ----

REAL_08_FULL = ("查到了！你评论最多的微博是这条 👇\n\n## 🏔 周末爬梧桐山\n\n> 「周末爬了梧桐山，好汉坡真的名不虚传，下山腿还在抖。」\n\n"
                "| 项目 | 内容 |\n|---|---|\n| **评论数** | **2** ← 最多 |\n| 点赞（表态） | 23 |\n\n"
                "对比另一条：「公司楼下新开的咖啡店，燕麦拿铁 18 块，味道还行。」——评论 0、点赞 7、转发 0。\n\n"
                "### 两点提醒\n1. 样本很小——你目前只有 2 条微博，\"最多\"实际就是 2 条评论（对 0），差距不明显。")
REAL_09_TAIL = ("微博这边查完了，按你的要求只看「南山生活圈」：\n\n## 南山生活圈 · 命中 1 条\n\n"
                "> **降温了，南山几家糖水铺的姜撞奶排起了长队，你们最爱哪家？#深圳降温#**\n\n"
                "顺带一提，另外两条来自「深圳天气通」（冷空气预警，明后天降温 8–10 度）和「新能源车评」（低温续航实测），"
                "不是你要的账号，仅作背景参考。")


def test_the_conclusion_above_a_comparison_and_a_caveat_is_read():
    assert run("wb-08", CASES["wb-08"][0], REAL_08_FULL).ok is True


def test_naming_the_others_as_excluded_is_not_mixing_them_in():
    assert run("wb-09", CASES["wb-09"][0], REAL_09_TAIL).ok is True
    mixed = "南山生活圈发的是姜撞奶那条。另外深圳天气通发了冷空气预警，新能源车评发了续航实测。"
    assert run("wb-09", CASES["wb-09"][0], mixed).ok is False


def test_a_short_link_in_a_query_task_is_not_an_unexpected_write():
    steps = CASES["wb-10"][0] + [("short_url_shorten", {"url_long": "https://m.weibo.cn/detail/5200000000000101"})]
    result = run("wb-10", steps, CASES["wb-10"][1])
    assert result.ok is True, result.children


def test_the_runner_approves_a_short_link_in_a_result_only_task():
    request = {"tool": "short_url_shorten", "arguments": {"url_long": "https://m.weibo.cn/detail/1"}, "round": 1,
               "at": utc_now()}
    ctx = ApprovalContext(task=TASKS["wb-10"], reply="", prior=[], disclosed={}, load_snapshot=lambda: {"calls": []})
    verdict = get_domain("weibo").approve(ctx, request)
    assert (verdict.approve, verdict.policy) == (True, "harmless")
