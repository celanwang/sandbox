"""Iris 那边的工具名（例如打车的 tencent_ride，具体操作在参数的 command 里）：
审批分发、写操作判断、判分的领域视图都要认得。麦乐送和微博不声明这类工具，行为不变。"""
import pytest

import runner.domains as runner_domains
from assertions.scope import scoped_evidence
from runner.domains import approval_domain, is_write
from sandbox.domains import registry
from sandbox.domains.registry import DomainManifest, manifest_for

CLI = DomainManifest(
    name="cli", read_tools=frozenset({"cli-read"}), write_tools=frozenset({"cli-write"}),
    bindings={}, required_bindings={}, approval_tools=frozenset(), timeout_tools=frozenset(), field_tools={},
    iris_tools=frozenset({"fake_cli"}), iris_write_commands={"fake_cli": frozenset({"create"})},
)


class CliProfile:
    name = "cli"


@pytest.fixture
def cli(monkeypatch):
    profile = CliProfile()
    monkeypatch.setitem(registry.MANIFESTS, "cli", CLI)
    monkeypatch.setitem(runner_domains.DOMAINS, "cli", profile)
    return profile


def command(name: str) -> dict:
    return {"tool": "fake_cli", "arguments": {"command": name, "parameters": {}}}


def test_approvals_for_an_iris_tool_go_to_its_domain(cli):
    assert approval_domain(["mcd", "cli"], "fake_cli") is cli
    assert approval_domain(["mcd"], "fake_cli") is None
    assert approval_domain(["mcd", "cli"], "create-order") is runner_domains.DOMAINS["mcd"]


def test_iris_tool_writes_are_told_apart_by_command(cli):
    assert is_write(["mcd", "cli"], command("create")) is True
    assert is_write(["mcd", "cli"], command("query")) is False
    assert is_write(["cli"], {"tool": "fake_cli"}) is False                 # 没有命令，不当作写操作
    assert is_write(["cli"], {"tool": "cli-write", "arguments": {}}) is True
    assert is_write(["mcd"], command("create")) is False                    # 不属于本题的领域


def test_existing_domains_keep_their_rules():
    for name in ("mcd", "weibo"):
        assert manifest_for(name).iris_tools == frozenset()
    assert is_write(["mcd"], {"tool": "create-order", "arguments": {}}) is True
    assert is_write(["mcd"], {"tool": "query-order", "arguments": {}}) is False
    assert is_write(["weibo"], {"tool": "statuses_update", "arguments": {}}) is True
    assert is_write(["weibo"], {"tool": "users_show_biz", "arguments": {}}) is False


def test_the_domain_view_keeps_approvals_for_its_iris_tool(cli):
    evidence = {"approvals": [command("create"), {"tool": "create-order", "arguments": {}}]}
    assert scoped_evidence(evidence, "cli", "mcd")["approvals"] == [command("create")]
    assert scoped_evidence(evidence, "mcd", "mcd")["approvals"] == [{"tool": "create-order", "arguments": {}}]
