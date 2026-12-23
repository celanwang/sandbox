"""Runner 侧的领域配置。

sandbox/domains 描述“商家怎样响应工具调用”，sandbox/domains/registry 的清单描述“任务怎样声明调用”；
这里描述 Runner 与具体商家有关的部分：怎样让 Iris 连上这一局、探测时说什么、怎样替用户审批、
写操作遇到故障后怎样追问。主流程按任务涉及的领域取配置，不再直接引用某个商家的常量；
审批请求按工具所属的领域分发给该领域的 approve()。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Protocol

from sandbox.domains.registry import manifest_for, owns_approval, writes


@dataclass(frozen=True)
class ApprovalVerdict:
    """Runner 替用户对一次审批请求做出的决定。

    step    对应题目的哪一步，对不上时为 None
    approve 批准还是拒绝
    policy  依据：scripted（题目的审批脚本）、read（只读调用默认批准）、unscripted（没有对应脚本的写操作）、
            awaiting（题目里的接话还没说完）。
            麦乐送沿用原有规则，不写 policy，证据格式不变。
    """

    step: str | None
    approve: bool
    policy: str | None = None


@dataclass
class ApprovalContext:
    """审批时 Runner 掌握的信息。快照按需读取，一次审批最多读一次。"""

    task: object
    reply: str
    prior: list[dict]                     # 本局之前的全部审批决定，含其他领域
    disclosed: dict[str, int]             # 已经说出的接话动作 → 轮次
    load_snapshot: Callable[[], dict]
    transcript: list[dict] = field(default_factory=list)
    required_actions: set[str] = field(default_factory=set)
    quote_items: list[dict] | None = None
    min_quote_round: int = 1
    budget_fen: int | None = None
    _snapshot: dict | None = None

    def snapshot(self) -> dict:
        if self._snapshot is None:
            self._snapshot = self.load_snapshot()
        return self._snapshot

    def prior_for(self, name: str) -> list[dict]:
        """只属于本领域的审批决定；其他领域的决定不影响本领域“是否已经批过”的判断。"""
        manifest = manifest_for(name)
        return [row for row in self.prior if owns_approval(manifest, row.get("tool"))]

    def view(self, name: str) -> tuple[object, dict]:
        """本领域的任务和快照视图。单领域任务原样返回；多领域任务与判分一样切出本领域。"""
        task, snapshot = self.task, self.snapshot()
        if len(task.env.domains or []) <= 1:
            return task, snapshot
        from assertions.scope import scoped_evidence, scoped_spec, task_domain_names
        primary = task_domain_names(task)[0]
        return scoped_spec(task, name), scoped_evidence({"sandbox": snapshot}, name, primary)["sandbox"]


class RunnerDomain(Protocol):
    name: str
    read_tools: frozenset[str]    # 探测阶段允许出现的工具，取自沙箱的领域清单
    canary_tool: str              # 探测必须成功调用的只读工具
    canary_prompt: str
    recovery_prompt: str          # 写操作遇到故障后的核实追问
    token_hint: str               # 直接模式缺少令牌时提示用户设置什么

    def connect_iris(self, sandbox_url: str, episode_id: str, token: str, workdir: Path,
                     *, scoped: bool = False) -> dict[str, str]:
        """为一个全新的 Iris 进程准备连接这一局所需的环境变量，必要时在 workdir 里写文件。

        scoped 为真时使用 /mcp/<局>/<领域>/<代次>，Iris 的这个助手只看到本领域的工具；
        单领域任务保持 /mcp/<局>/<代次>。
        """
        ...

    def disconnect_iris(self, workdir: Path) -> dict[str, str]:
        """任务没有用到本领域时的环境变量：显式指向不存在的地址和凭据。

        环境变量优先于 Iris 项目的 .env，所以必须设成禁用值，而不是删除；
        否则 Iris 会沿用 .env 里的配置，误调用时可能访问真实服务。
        """
        ...

    def direct_token(self) -> str | None:
        """直接模式（连接已在运行的 Iris）下这一局使用的 MCP 令牌，没有配置时返回 None。"""
        ...

    # 可选：一轮里最多连续处理几次审批，不写就是 6。查询也要审批的领域（微博）可以调大。
    # approval_rounds: int

    def approve(self, ctx: ApprovalContext, row: dict) -> ApprovalVerdict:
        """Iris 请求审批本领域的一次工具调用时，替用户决定批准还是拒绝。

        row 含 tool、arguments、round、at（Runner 看到这次请求的时间，只有在它之前已经返回的调用
        才能作为绑定来源）。
        """
        ...

    def approves_in_recovery(self, tool: str, arguments: dict | None = None) -> bool:
        """故障后的核实追问中，Iris 为这个工具请求审批时是否批准。

        不批准的请求记为 recoveryRequestedApproval，不再确认。
        """
        ...

    # 可选成员 collect_local(connection, token) -> dict：关局前从 Iris 本机读回本领域的数据
    # （例如打车的选点、常用地址），放进证据的 local.<领域>。connection 是这一局交给 Iris 的连接环境，
    # token 是本局令牌。只有工具会改 Iris 本机文件的领域需要实现；没实现的领域证据不变。


def task_domains(task) -> list[str]:
    """任务涉及的领域，按声明顺序；没有声明 env.domains 的旧任务只涉及 mcd。"""
    entries = task.env.domains
    return [entry.name for entry in entries] if entries else ["mcd"]


DISABLED_URL = "http://127.0.0.1:9/disabled"    # 本机 9 端口没有服务，连接立即被拒绝


from runner.domains.mcd import McDelivery  # noqa: E402
from runner.domains.ride import Ride  # noqa: E402
from runner.domains.weibo import Weibo  # noqa: E402

DOMAINS: dict[str, RunnerDomain] = {domain.name: domain for domain in (McDelivery(), Weibo(), Ride())}


def get_domain(name: str) -> RunnerDomain:
    try:
        return DOMAINS[name]
    except KeyError:
        raise ValueError(f"unknown domain: {name}") from None


def approval_domain(names: list[str], tool: str) -> RunnerDomain | None:
    """一次审批请求属于任务里的哪个领域：按各领域清单里的工具（含 Iris 那边的工具名）判断，不属于任何一个时为 None。"""
    for name in names:
        manifest = manifest_for(name)
        if manifest is not None and owns_approval(manifest, tool):
            return get_domain(name)
    return None


def is_write(names: list[str], row: dict) -> bool:
    """一条审批是不是写操作。Iris 工具名（如 tencent_ride）按参数里的 command 判断。"""
    for name in names:
        manifest = manifest_for(name)
        if manifest is not None and owns_approval(manifest, row.get("tool")):
            return writes(manifest, row.get("tool"), row.get("arguments"))
    return False


def write_tools(names: list[str]) -> frozenset[str]:
    return frozenset().union(*(manifest_for(name).write_tools for name in names))


def iris_connection(task, sandbox_url: str, episode_id: str, token: str, workdir: Path) -> dict[str, str]:
    """一局里 Iris 的全部领域连接：任务用到的领域指向本局，其余领域显式禁用。

    回归模式与 runner.connect 共用这一处，启用、禁用和局号只在这里决定。
    """
    names = task_domains(task)
    entries = {entry.name: entry for entry in task.env.domains or []}
    env: dict[str, str] = {}
    for name, domain in DOMAINS.items():
        if name in names:
            # 要在 Iris 本机预置数据的领域（打车的常用地址）需要知道本局用的场景和账户
            extra = {"entry": entries.get(name)} if getattr(domain, "uses_task_entry", False) else {}
            env.update(domain.connect_iris(sandbox_url.rstrip("/"), episode_id, token, Path(workdir),
                                           scoped=len(names) > 1, **extra))
        else:
            env.update(domain.disconnect_iris(Path(workdir)))
    return env
