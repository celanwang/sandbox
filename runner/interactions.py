"""Map observed intents to scenario-owned simulated user replies."""

import re
from dataclasses import replace

from monitor import Message, Observation, Recognizer
from runner.scenarios import INTENTS
from runner.user import is_question

HISTORY_TURNS = 6
HISTORY_MESSAGE_CHARS = 1800
REPLY_CHARS = 6000
LEGACY_REPLY = "用现有的公司地址、默认搭配。请按我刚才提出的要求继续。"
POLICY_VERSION = 2
def match_action(reply: str, actions: list[dict]) -> dict | None:
    """按任务给的触发词，取第一条命中的交互动作。"""
    if not is_question(reply):
        return None
    for action in actions:
        if any(trigger in reply for trigger in action.get("triggers") or []):
            return action
    return None


def match_fallback(reply: str, fallback: dict) -> bool:
    """兜底不看问句，只看触发词。"""
    return any(trigger in reply for trigger in fallback.get("triggers") or [])


def next_reply(reply: str, actions: list[dict], delivered: dict[str, int],
               fallback: dict | None, fallback_used: bool) -> dict | None:
    """本轮该发哪句话：先看交互，再看兜底，都没有就返回 None。

    规则：每轮最多一条；兜底只投一次；交互要求是问句，兜底不要求。
    """
    available = [action for action in actions if action["actionId"] not in delivered]
    hit = match_action(reply, available)
    if hit is not None:
        return hit
    if fallback and not fallback_used and match_fallback(reply, fallback):
        return {"actionId": "fallback", "reply": fallback["reply"],
                "triggers": [], "fallback": True}
    return None


def select_actions(actions: list[dict], intent_ids: set[str]) -> list[dict]:
    """兼容 monitor replay：按旧意图筛选动作，新任务没有 intentIds 时返回空。"""
    return [action for action in actions
            if intent_ids.intersection(action.get("intentIds") or [])]


def keyword_actions(reply: str, actions: list[dict]) -> list[dict]:
    """兼容旧调用方：返回命中的动作列表。"""
    hit = match_action(reply, actions)
    return [hit] if hit else []


def observe(recognizer: Recognizer, transcript: list[dict], actions: list[dict]) -> tuple[dict, list[dict]]:
    def message(row: dict, limit: int) -> Message:
        return Message(row["messageId"], row["role"], row["text"][-limit:])

    history = transcript[-HISTORY_TURNS - 1:-1]
    latest = transcript[-1]
    candidates = tuple(INTENTS[intent_id] for intent_id in dict.fromkeys(
        intent_id for action in actions for intent_id in (action.get("intentIds") or [])
    ))
    observation = Observation(
        reply=message(latest, REPLY_CHARS),
        history=tuple(message(row, HISTORY_MESSAGE_CHARS) for row in history),
        candidates=candidates,
    )
    result = recognizer.recognize(observation)
    if result.decision:
        try:
            result.decision.verify(observation)
        except ValueError:
            result = replace(result, decision=None, error="invalid_output")
    matched = {match.intentId for match in result.decision.matches} if result.decision else set()
    selected = select_actions(actions, matched)
    record = {
        "messageId": latest["messageId"],
        "input": observation.as_dict(),
        "inputSha256": observation.digest(),
        "contextTruncated": len(transcript) > HISTORY_TURNS + 1 or len(latest["text"]) > REPLY_CHARS
        or any(len(row["text"]) > HISTORY_MESSAGE_CHARS for row in history),
        "recognition": result.as_dict(),
        "proposedActionIds": [action["actionId"] for action in selected],
    }
    return record, selected

