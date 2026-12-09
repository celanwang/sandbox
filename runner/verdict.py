"""判定入口。

实现位于 assertions 包；这里保留原有导入路径，避免调用方改动。
"""
from assertions.domains.mcd.checks import (
    preflight_retained,
    recovery_evidence,
)
from assertions.domains.mcd.facts import latest_visible_quote, reported_totals
from assertions.pipeline import judge

__all__ = ["judge", "latest_visible_quote", "preflight_retained", "recovery_evidence", "reported_totals"]
