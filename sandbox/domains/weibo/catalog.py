"""全部 75 个工具的处理函数：基础工具、社交类工具、分析类工具。"""
from __future__ import annotations

from sandbox.domains.weibo import analytics, social
from sandbox.domains.weibo.handlers import HANDLERS as CORE
from sandbox.domains.weibo.handlers import TOOL_NAMES

HANDLERS = {**CORE, **social.HANDLERS, **analytics.HANDLERS}

assert set(HANDLERS) == TOOL_NAMES, sorted(TOOL_NAMES ^ set(HANDLERS))
