"""微博返回模板：只保留结构，不含任何真实账号的数据。"""
import json
import re

import pytest

from sandbox.domains.weibo import templates
from sandbox.domains.weibo.manifest import READ_TOOLS

ID_KEY = re.compile(r"^\d+$|^(?=.*\d)[0-9A-Za-z]{10,}$")


def walk(value, path=""):
    if isinstance(value, dict):
        for key, item in value.items():
            yield f"{path}.{key}", key, item
            yield from walk(item, f"{path}.{key}")
    elif isinstance(value, list):
        for item in value:
            yield from walk(item, path + "[]")


@pytest.mark.parametrize("tool", templates.recorded())
def test_templates_hold_no_values(tool):
    body = templates.response(tool)
    for path, key, value in walk(body):
        assert not ID_KEY.match(key), f"{tool}{path}: key looks like an ID"
        if not isinstance(value, (dict, list)):
            assert value in ("", 0, 0.0, False, None), f"{tool}{path} holds {value!r}"
    for item in (value for _, _, value in walk(body) if isinstance(value, list)):
        assert len(item) <= 1, "lists keep at most one blanked sample"


def test_recorded_tools_are_real_read_tools():
    assert set(templates.recorded()) <= READ_TOOLS
    assert len(templates.recorded()) == 42


@pytest.mark.parametrize("kind, fields", [
    ("user", {"id", "idstr", "screen_name", "followers_count", "friends_count", "statuses_count", "created_at"}),
    ("status", {"id", "idstr", "mid", "created_at", "text", "user", "reposts_count", "comments_count",
                "attitudes_count"}),
    ("comment", {"id", "idstr", "created_at", "text", "user", "status", "rootid", "floor_number"}),
    ("hot_word", {"id", "word", "num", "flag"}),
    ("category_hot_word", {"id", "word", "num", "flag"}),
])
def test_object_templates_have_the_fields_the_sandbox_fills(kind, fields):
    assert fields <= set(templates.object_template(kind))


def test_templates_are_independent_copies():
    first = templates.object_template("status")
    first["text"] = "changed"
    assert templates.object_template("status")["text"] == ""
    assert json.dumps(templates.response("search_hot_word_biz"))
