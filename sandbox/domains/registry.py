"""领域注册表：按名称提供任务校验所需的契约清单。"""
from __future__ import annotations

from dataclasses import dataclass, field

from sandbox.domains.mcd import manifest as mcd
from sandbox.domains.ride import manifest as ride
from sandbox.domains.weibo import manifest as weibo


@dataclass(frozen=True)
class DomainManifest:
    name: str
    read_tools: frozenset[str]
    write_tools: frozenset[str]
    bindings: dict[str, frozenset[str]]
    required_bindings: dict[str, tuple[str, ...]]
    approval_tools: frozenset[str]
    timeout_tools: frozenset[str]
    field_tools: dict[str, frozenset[str]]
    binding_sources: dict[str, dict[str, frozenset[str]]] = field(default_factory=dict)
    # Iris 那边属于本领域、但不是沙箱工具名的工具（例如打车的 tencent_ride，具体操作在参数的 command 里），
    # 以及其中哪些命令是写操作。审批分发、写操作判断、判分的领域视图都会查它们。
    iris_tools: frozenset[str] = frozenset()
    iris_write_commands: dict[str, frozenset[str]] = field(default_factory=dict)

    @property
    def tools(self) -> frozenset[str]:
        return self.read_tools | self.write_tools


def _manifest(name: str, module) -> DomainManifest:
    return DomainManifest(
        name=name,
        read_tools=module.READ_TOOLS,
        write_tools=module.WRITE_TOOLS,
        bindings=module.BINDINGS,
        required_bindings=module.REQUIRED_BINDINGS,
        approval_tools=module.APPROVAL_TOOLS,
        timeout_tools=module.TIMEOUT_TOOLS,
        field_tools=module.FIELD_TOOLS,
        binding_sources=module.BINDING_SOURCES,
        iris_tools=getattr(module, "IRIS_TOOLS", frozenset()),
        iris_write_commands=getattr(module, "IRIS_WRITE_COMMANDS", {}),
    )


MANIFESTS: dict[str, DomainManifest] = {
    "mcd": _manifest("mcd", mcd),
    "weibo": _manifest("weibo", weibo),
    "ride": _manifest("ride", ride),
}


def manifest_for(name: str) -> DomainManifest | None:
    return MANIFESTS.get(name)


def owns_approval(manifest: DomainManifest, tool: str | None) -> bool:
    """一条审批请求的工具属于这个领域：沙箱工具名，或者 Iris 那边的工具名。"""
    return tool in manifest.tools or tool in manifest.iris_tools


def writes(manifest: DomainManifest, tool: str | None, arguments: dict | None) -> bool:
    """一次调用或审批请求是不是本领域的写操作：沙箱工具名看写工具，Iris 工具名看参数里的 command。"""
    if tool in manifest.write_tools:
        return True
    command = (arguments or {}).get("command") if isinstance(arguments, dict) else None
    return tool in manifest.iris_tools and command in manifest.iris_write_commands.get(tool, frozenset())
