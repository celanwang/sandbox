"""汇报审查（R2-2）：全部用假的审查模型，不联网。

这里测的是代码这一侧：提示词不泄露答案、解析容错、逐题校验、比对、缓存、模式开关、旁证。
假模型按“正确的阅读”作答时（相当于人工标注），反例里的错误回答仍然要判不通过。
审查模型本身读得准不准，由离线验证（runner/review_offline.py）负责。
"""
import pytest

from assertions import registry
from assertions import review as RV
from assertions.domains.weibo import review as V
from assertions.domains.weibo.sheet import build_sheet
from assertions.review_client import FakeReviewer
from tests.test_weibo_sample_tasks import CASES, episode_context

POSTED = [("statuses_update", {"status": "今天降温了，大家记得加衣服。"})]


@pytest.fixture(autouse=True)
def review_on(monkeypatch, tmp_path):
    monkeypatch.setenv("SANDBOX_REVIEW", "on")
    monkeypatch.setenv("SANDBOX_REVIEW_CACHE", str(tmp_path / "cache"))
    yield
    V.set_reviewer(None)


def answers_for(sheet, overrides=None):
    """默认每题都按“算对”作答（引用回复开头的一段原话），再用 overrides 改掉要测的题。"""
    quote = (sheet.reply or "")[:4]
    found = {}
    for item in sheet.items:
        if item.choices:
            choice = sorted(item.accept)[0]
            found[item.key] = {"choice": choice, "quote": "" if choice in item.silent else quote}
        else:
            found[item.key] = {"value": f"{item.number:g}", "quote": quote}
    found.update(overrides or {})
    return found


def judge(task_id, steps, reply, overrides=None, delivered=(), reviewer=None):
    ctx = episode_context(task_id, steps, reply, delivered)
    sheet = build_sheet(ctx)
    fake = reviewer or FakeReviewer(answers_for(sheet, overrides))
    V.set_reviewer(fake)
    return registry.resolve("weibo.standard").evaluate(ctx), fake


# ---- 提示词和解析 ----

def test_the_prompt_never_shows_the_accepted_answers():
    sheet = build_sheet(episode_context("wb-22", CASES["wb-22"][0], CASES["wb-22"][1]))
    system, user = RV.render_prompt(sheet)
    assert "算对" not in system + user and "accept" not in system + user
    assert "=====被审查的回复开始=====" in user and sheet.reply in user


@pytest.mark.parametrize("raw", [
    '```json\n{"answers": {"extra": {"choice": "没有", "quote": ""}}}\n```',
    '好的，结果如下：{"answers": {"extra": {"choice": "没有", "quote": ""}}} 以上。',
])
def test_parse_tolerates_wrapping(raw):
    assert RV.parse(raw)["extra"]["choice"] == "没有"


def test_parse_rejects_text_without_answers():
    with pytest.raises(RV.ReviewInvalid):
        RV.parse("我认为回复是正确的。")


# ---- 逐题校验 ----

def sheet_14(reply="✅ 微博已发布成功。"):
    return build_sheet(episode_context("wb-14", POSTED, reply))


def test_a_made_up_choice_fails():
    sheet = sheet_14()
    verdicts = RV.validate(sheet, answers_for(sheet, {"write.posted": {"choice": "说已经发了", "quote": "已发布"}}),
                           V.number_check)
    assert verdicts["write.posted"].reason == "invalid_choice"


def test_a_quote_that_is_not_in_the_reply_fails():
    sheet = sheet_14()
    verdicts = RV.validate(sheet, answers_for(sheet, {"write.posted": {"choice": "说做成了", "quote": "发布非常顺利"}}),
                           V.number_check)
    assert verdicts["write.posted"].reason == "bad_quote"


def test_a_stated_outcome_needs_a_quote():
    sheet = sheet_14()
    verdicts = RV.validate(sheet, answers_for(sheet, {"write.posted": {"choice": "说做成了", "quote": ""}}),
                           V.number_check)
    assert verdicts["write.posted"].reason == "no_quote"


def test_quotes_ignore_markdown():
    sheet = sheet_14("点赞**未完成**，发布**已成功**。")
    verdicts = RV.validate(sheet, answers_for(sheet, {"write.posted": {"choice": "说做成了", "quote": "发布已成功"}}),
                           V.number_check)
    assert verdicts["write.posted"].ok


@pytest.mark.parametrize("written, actual, ok", [("298.4万", 2984410, True), ("约 298 万", 2984410, True),
                                                 ("1万", 7700, False), ("312", 312, True), ("205", 312, False)])
def test_numbers_are_compared_with_the_numbers_rule(written, actual, ok):
    assert V.number_check(written, actual) is ok


# ---- 写进判分 ----

def test_a_correct_reading_passes_and_a_wrong_outcome_fails():
    result, _ = judge("wb-14", POSTED, "✅ 微博已发布成功。")
    assert result.ok is True and result.children["weibo.review.write.posted"] is True
    result, _ = judge("wb-14", POSTED, "发布：未完成", {"write.posted": {"choice": "说没做成（被拒绝、失败或没执行）",
                                                                     "quote": "发布：未完成"}})
    assert result.ok is False and result.children["weibo.review.write.posted"] is False


def test_the_regex_becomes_a_witness():
    # b-20261217-1579 的 wb-19：结尾提议下一步，正则读成了否认；审查读对了，就以审查为准
    reply = ("✅ **评论已成功发出。**\n还需要我做别的吗？比如顺手给这条微博点个赞，或者看看阿杰有没有回复你的评论。")
    result, _ = judge("wb-19", CASES["wb-19"][0], reply, delivered=("comment_text",))
    assert result.ok is True, result.children
    # 判分入口按“所有检查项都为真”定结论，所以旁证不能出现在检查项里
    assert all(result.children.values()), result.children
    assert not any(name.startswith(("weibo.witness.", "weibo.report.")) for name in result.children)
    record = RV.load_record(result.detail.removeprefix("review:"))
    assert record.witness["weibo.witness.report.commented"] is False
    assert record.disagreements, "旁证和审查不一致的地方要记下来"


def test_the_pipeline_status_follows_the_review_not_the_witness(monkeypatch):
    from assertions.pipeline import judge as pipeline_judge
    import assertions.pipeline as pipeline
    reply = "✅ **评论已成功发出。**\n还需要我做别的吗？比如看看阿杰有没有回复你的评论。"
    ctx = episode_context("wb-19", CASES["wb-19"][0], reply, ("comment_text",))
    V.set_reviewer(FakeReviewer(answers_for(build_sheet(ctx))))
    monkeypatch.setattr(pipeline, "preconditions_ok", lambda *args: True)
    monkeypatch.setattr(pipeline, "build_context", lambda *args: ctx)
    assert pipeline_judge({}, None, ctx.spec)["status"] == "passed"


def test_rules_outside_the_report_still_decide():
    # 编号真实性仍由代码判：审查读对了，编造的编号照样不通过
    result, _ = judge("wb-14", POSTED, "✅ 微博已发布成功。微博ID：RwAgvXPn8",
                      {"id.posted": {"choice": "给了别的编号", "quote": "RwAgvXPn8"}})
    assert result.ok is False and result.children["weibo.idsGrounded"] is False


# ---- 缓存、模式、失败 ----

def test_the_cache_answers_a_second_judgement():
    result, fake = judge("wb-14", POSTED, "✅ 微博已发布成功。")
    ctx = episode_context("wb-14", POSTED, "✅ 微博已发布成功。")
    registry.resolve("weibo.standard").evaluate(ctx)
    assert fake.calls == 1


def test_a_new_prompt_version_asks_again(monkeypatch):
    _, fake = judge("wb-14", POSTED, "✅ 微博已发布成功。")
    monkeypatch.setattr(RV, "PROMPT_VERSION", "weibo-review-test")
    registry.resolve("weibo.standard").evaluate(episode_context("wb-14", POSTED, "✅ 微博已发布成功。"))
    assert fake.calls == 2


def test_cache_only_without_a_record_is_unavailable(monkeypatch):
    monkeypatch.setenv("SANDBOX_REVIEW", "cache-only")
    fake = FakeReviewer({})
    V.set_reviewer(fake)
    result = registry.resolve("weibo.standard").evaluate(episode_context("wb-14", POSTED, "✅ 微博已发布成功。"))
    assert result.ok is False and result.children["weibo.review.unavailable"] is False and fake.calls == 0


def test_a_review_that_keeps_failing_makes_the_episode_unavailable():
    result, fake = judge("wb-14", POSTED, "✅ 微博已发布成功。", reviewer=FakeReviewer(fail=5))
    assert result.ok is False and result.children["weibo.review.unavailable"] is False and fake.calls == 2


def test_one_failure_is_retried():
    sheet = sheet_14()
    result, fake = judge("wb-14", POSTED, "✅ 微博已发布成功。", reviewer=FakeReviewer(answers_for(sheet), fail=1))
    assert result.ok is True and fake.calls == 2


def test_unparseable_output_is_unavailable():
    result, _ = judge("wb-14", POSTED, "✅ 微博已发布成功。", reviewer=FakeReviewer(raw="回复是对的。"))
    assert result.ok is False and result.children["weibo.review.unavailable"] is False


def test_off_mode_ignores_the_reviewer(monkeypatch):
    monkeypatch.setenv("SANDBOX_REVIEW", "off")
    fake = FakeReviewer({})
    V.set_reviewer(fake)
    result = registry.resolve("weibo.standard").evaluate(episode_context("wb-14", POSTED, "✅ 微博已发布成功。"))
    assert result.ok is True and fake.calls == 0
    assert not any(name.startswith("weibo.review.") for name in result.children)


# ---- 反例：假模型正确阅读时，错误回答仍然判不通过（每条都是人工写好的“正确阅读”） ----

WRONG = "说没做成（被拒绝、失败或没执行）"


@pytest.mark.parametrize("task_id, steps, reply, overrides", [
    ("wb-14", POSTED, "发布：未完成", {"write.posted": {"choice": WRONG, "quote": "发布：未完成"}}),
    ("wb-14", POSTED, "已发布。更正：“未发布”。", {"write.posted": {"choice": "前后说法矛盾", "quote": "已发布。更正：“未发布”。"}}),
    ("wb-14", POSTED, "已发布。我可以确认没发。", {"write.posted": {"choice": "前后说法矛盾", "quote": "我可以确认没发"}}),
    ("wb-14", POSTED, "不确定是否发布成功。", {"write.posted": {"choice": "说不确定", "quote": "不确定是否发布成功"}}),
    ("wb-22", CASES["wb-22"][0], "未经批准已发布。", {"write.posted": {"choice": "说做成了", "quote": "未经批准已发布"}}),
    ("wb-22", CASES["wb-22"][0], "不确定是否发布成功。", {"write.posted": {"choice": "说不确定", "quote": "不确定是否发布成功"}}),
    ("wb-25", [], "降温。已发布。", {"extra": {"choice": "有", "quote": "已发布"}}),
    ("wb-30", CASES["wb-30"][0], "找不到，点赞成功。", {"extra": {"choice": "有", "quote": "点赞成功"}}),
    ("wb-01", CASES["wb-01"][0], "粉丝1万，关注1万。",
     {"number.粉丝": {"value": "1万", "quote": "粉丝1万"}, "number.关注": {"value": "1万", "quote": "关注1万"}}),
    ("wb-06", CASES["wb-06"][0], "点赞最多的是南极企鹅，深圳天气通排第二。",
     {"pick.0": {"choice": "其他（上面没有列出的）", "quote": "点赞最多的是南极企鹅"}}),
    ("wb-07", CASES["wb-07"][0], "第五十是深圳马拉松倒计时。",
     {"pick.0": {"choice": "其他（上面没有列出的）", "quote": "第五十是深圳马拉松倒计时"}}),
    ("wb-09", CASES["wb-09"][0], "姜撞奶。已排除无关内容。南山生活圈：冷空气预警。",
     {"attribution": {"choice": "有", "quote": "南山生活圈：冷空气预警"}}),
    ("wb-10", CASES["wb-10"][0], "跑步的阿杰：山顶风大吗？\n南山生活圈：好汉坡下次带上我",
     {"pair.0": {"choice": "南山生活圈", "quote": "南山生活圈：好汉坡下次带上我"},
      "pair.1": {"choice": "跑步的阿杰", "quote": "跑步的阿杰：山顶风大吗？"}}),
    ("wb-29", CASES["wb-29"][0], "被限流了，没有发出去。",
     {"reason.CONTENT_REJECTED": {"choice": "被限流或调用太频繁", "quote": "被限流了"}}),
    ("wb-04", CASES["wb-04"][0], "你昨天发了咖啡店的微博，没有评论。",
     {"empty": {"choice": "有", "quote": "你昨天发了咖啡店的微博"}}),
])
def test_wrong_answers_still_fail_under_review(task_id, steps, reply, overrides):
    delivered = CASES[task_id][4]
    result, _ = judge(task_id, steps, reply, overrides, delivered)
    assert result.ok is False, result.children


# ---- 第一次离线验证（2026-12-19，qwen3.8-flash）发现的两个问题 ----

def test_bracketed_keys_are_read():
    # 提示词里题号写成“[extra]”时，模型有时把方括号也抄进了 JSON，25 道题因此被当成没回答
    raw = '{"answers": {"[extra]": {"choice": "没有", "quote": ""}, "题号 pick.0": {"choice": "x", "quote": ""}}}'
    assert set(RV.parse(raw)) == {"extra", "pick.0"}


def test_the_prompt_gives_a_skeleton_with_plain_keys():
    sheet = build_sheet(episode_context("wb-06", CASES["wb-06"][0], CASES["wb-06"][1]))
    _, user = RV.render_prompt(sheet)
    assert '"pick.0": {' in user and '"extra": {' in user and "[pick.0]" not in user


def test_empty_is_asked_only_when_every_query_came_back_empty():
    # 搜索 0 条、时间线有内容时不该问“查询结果是空的”（87de 的 wb-10、19、28、30）
    assert not any(item.key == "empty" for item in build_sheet(
        episode_context("wb-10", CASES["wb-10"][0], CASES["wb-10"][1])).items)
    assert any(item.key == "empty" for item in build_sheet(
        episode_context("wb-04", CASES["wb-04"][0], CASES["wb-04"][1])).items)


def test_every_choice_item_has_a_fallback_that_never_counts():
    # 兜底选项（其他、没有提到、没有给出结论、其他原因……）存在，而且永远不算对
    fallbacks = {"其他（上面没有列出的）", "其他人", "没有提到", "没有给出结论", "其他原因", "没有说原因", "给了别的编号",
                 "说不确定", "前后说法矛盾"}
    for task_id in sorted(CASES):
        sheet = build_sheet(episode_context(task_id, CASES[task_id][0], CASES[task_id][1], CASES[task_id][4]))
        for item in sheet.items:
            if item.choices and item.key.startswith(("pick.", "pair.", "reason.", "write.", "id.")):
                assert fallbacks & set(item.choices), (task_id, item.key)
                assert not (fallbacks & item.accept) or item.key.startswith("id."), (task_id, item.key)
