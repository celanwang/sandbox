"""真实微博 MCP（weibo-mcp-proxy 1.1.0）返回的结构模板。

responses/<工具名>.json 由真实服务的只读调用录制而来（python -m runner.calibrate record），
随后清空了全部值：文字为空字符串、数字为 0、布尔值为 false、列表为空；对象列表保留一个
清空后的样本，以编号为键的字典整体丢弃。模板只保留字段名、类型和嵌套结构，不含任何账号数据。

沙箱生成返回时，用模板打底，再填入本局的数据，使模型看到的字段和真实服务一致。
"""
from __future__ import annotations

import json
from copy import deepcopy
from functools import lru_cache
from pathlib import Path

RESPONSES = Path(__file__).resolve().parent / "responses"

# 对象模板取自哪个工具的哪个列表：(工具名, 列表字段)；列表字段为 None 表示整个返回就是这个对象。
OBJECTS = {
    "user": ("users_show_biz", None),
    "status": ("statuses_user_timeline_other", "statuses"),
    "comment": ("comments_show_all", "comments"),
    "hot_word": ("search_hot_word_biz", "data"),
    "category_hot_word": ("search_hot_word_cate_biz", "data"),
}


def recorded() -> list[str]:
    """录到真实返回的工具。"""
    return sorted(path.stem for path in RESPONSES.glob("*.json"))


@lru_cache(maxsize=None)
def _load(tool: str):
    path = RESPONSES / f"{tool}.json"
    if not path.is_file():
        raise KeyError(f"no recorded response template for {tool!r}")
    return json.loads(path.read_text(encoding="utf-8"))


def response(tool: str):
    """某个工具返回的 result 部分的模板（深拷贝，可以直接修改）。"""
    return deepcopy(_load(tool))


def object_template(kind: str) -> dict:
    """用户、微博、评论、热搜条目等对象的模板（深拷贝）。"""
    tool, list_key = OBJECTS[kind]
    body = _load(tool)
    if list_key is not None:
        body = body[list_key][0]
    return deepcopy(body)
