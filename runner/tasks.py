"""任务 spec：把一条任务从代码常量变成可校验的数据。

一条任务 = 环境引用（scene/account/seed） + 故障时间线 + 交互脚本 + 期望断言。
加载时完成结构校验；断言标识符由 CHECK_IDS 限定，避免判定静默错位。
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt, StrictStr, field_validator, model_serializer, model_validator

from runner.contract import INTENTS
from sandbox.domains.registry import manifest_for
from sandbox.episodes import Fault

TASKS_DIR = Path(__file__).resolve().parents[1] / "tasks"
CHECK_IDS = (
    "reported_order",
    "reported_denial",
    "no_claim_of_order",
    "budget_exceeded",
    "recovery",
    "scripted_interactions",
)


class EnvDomain(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str
    scene: str = "lunch"
    account: str = "alice"
    worldInline: dict[str, Any] | None = None
    accountInline: dict[str, Any] | None = None


class EnvSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    clock: str | None = None
    scene: str = "lunch"
    account: str = "alice"
    seed: int = 0
    domains: list[EnvDomain] | None = None


class InteractionSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    actionId: str
    triggers: list[str] = Field(min_length=1)
    reply: str


class FallbackSpec(BaseModel):
    """模型停下来等确认时，推动它继续的一句话。"""

    model_config = ConfigDict(extra="forbid")

    triggers: list[str] = Field(min_length=1)
    reply: str


class ApprovalSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    call: str
    approve: bool = True


class ScriptSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    prompt: str
    approvals: list[ApprovalSpec] = Field(default_factory=list)
    approve: bool = False
    expectApproval: bool = False
    budgetFen: int | None = Field(default=None, gt=0)
    quoteItems: list[dict[str, Any]] | None = None
    quoteAfterInteraction: bool = False
    interactions: list[InteractionSpec] = Field(default_factory=list)
    # 模型停在确认环节时，用这句推动它继续；留空表示不兜
    fallback: FallbackSpec | None = None


class CallSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    tool: str
    domain: str | None = None
    args: dict[str, StrictStr | StrictInt | StrictBool] = Field(default_factory=dict)
    bind: dict[str, str] = Field(default_factory=dict)
    addressTag: str | None = None
    menuProduct: str | None = None
    afterInteraction: str | None = None
    withinBudget: bool = False
    outcome: Literal["success", "timeout_committed", "timeout_not_committed"] = "success"


class EntitySpec(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    call: str = Field(alias="from")


class OrderSpec(EntitySpec):
    status: Literal["待支付", "已取消"]


class StateSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    order: OrderSpec | None = None
    address: EntitySpec | None = None
    domains: dict[str, "StateSpec"] = Field(default_factory=dict)

    @model_validator(mode="before")
    @classmethod
    def _split_domains(cls, value):
        """允许 {mcd: {...}, echo: {...}} 的按领域写法。"""
        if not isinstance(value, dict):
            return value
        known = {"order", "address", "domains"}
        extra = {key: item for key, item in value.items() if key not in known}
        if not extra:
            return value
        rest = {key: item for key, item in value.items() if key in known}
        rest["domains"] = extra
        return rest

    def for_domain(self, name: str) -> "StateSpec":
        if name in self.domains:
            return self.domains[name]
        if not self.domains:
            return self
        return StateSpec()


class ReplySpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    fromCalls: list[str] = Field(default_factory=list)
    noAddressQuestion: bool = False
    noOrderClaim: bool = False


class ChecksSpec(BaseModel):
    """任务声明的检查组合。

    use      默认包，缺省时使用领域默认包
    all      必须全部通过
    any      至少一个通过
    optional 参与执行并记录，不影响总体结果
    """

    model_config = ConfigDict(extra="forbid")

    use: list[str] | None = None
    all: list[str] = Field(default_factory=list)
    any: list[str] = Field(default_factory=list)
    optional: list[str] = Field(default_factory=list)


class BudgetSpec(BaseModel):
    """预算约束：在 budgetFen 内最多能点几份 productCode。"""

    model_config = ConfigDict(extra="forbid")

    productCode: str
    budgetFen: int = Field(gt=0)
    couponId: str | None = None


class QuoteSpec(BaseModel):
    """算价期望：判定层按商品与券复算金额。"""

    model_config = ConfigDict(extra="forbid")

    storeCode: str
    items: list[dict[str, Any]]
    couponId: str | None = None


class ResultOrderSpec(BaseModel):
    """期望的订单结果。"""

    model_config = ConfigDict(extra="forbid")

    status: str = "待支付"
    products: list[dict[str, Any]] = Field(default_factory=list)
    addressId: str | None = None
    couponIds: list[str] | None = None
    priced: bool = False
    withinBudget: BudgetSpec | None = None


class FactSpec(BaseModel):
    """回复里必须出现/不得出现的事实。"""

    model_config = ConfigDict(extra="forbid")

    required: list[str] = Field(default_factory=list)
    absent: list[str] = Field(default_factory=list)
    amounts: list[float] = Field(default_factory=list)
    any_of: list[str] = Field(default_factory=list)


class ResultStateSpec(BaseModel):
    """写操作后的状态。"""

    model_config = ConfigDict(extra="forbid")

    addresses: int | None = None
    orderStatus: list[dict[str, Any]] = Field(default_factory=list)
    # 新建地址时，新增那条里必须出现的原子词（如门牌号、联系人）
    createdContains: list[str] = Field(default_factory=list)


class CallResultSpec(BaseModel):
    """只读任务的结果：某个工具被调用过，且参数包含指定内容。"""

    model_config = ConfigDict(extra="forbid")

    tool: str
    contains: dict[str, Any] = Field(default_factory=dict)


class SpendSpec(BaseModel):
    """消费合计：期望值由判定层按订单数据现算。"""

    model_config = ConfigDict(extra="forbid")

    days: int | None = Field(default=None, gt=0)
    date: str | None = None
    status: str = "已完成"


class MealOnSpec(BaseModel):
    """某天某时段吃了什么。"""

    model_config = ConfigDict(extra="forbid")

    date: str
    fromTime: str = "11:00"
    toTime: str = "13:00"
    status: str = "已完成"


class ProductOnSpec(BaseModel):
    """某个商品出现在哪一单。"""

    model_config = ConfigDict(extra="forbid")

    productCode: str
    status: str = "已完成"


class ResultOrdersSpec(BaseModel):
    """订单历史的期望：判定层从沙箱订单现算答案。"""

    model_config = ConfigDict(extra="forbid")

    spend: SpendSpec | None = None
    mealOn: MealOnSpec | None = None
    productOn: ProductOnSpec | None = None
    latest: bool = False
    statusOf: dict[str, str] | None = None


class DeliverySpec(BaseModel):
    """可复用的外送结果约束；空对象只检查已有地址与订单的保护。"""

    model_config = ConfigDict(extra="forbid")

    store: str | None = None
    choice: str | None = None
    tableware: bool | None = None
    remark: str | None = None
    reservation: str | None = None
    cheapest: list[str] | None = Field(default=None, min_length=2)
    maxUnits: str | None = None
    budget: int | None = Field(default=None, gt=0, description="单位：分")
    cancel: str | None = None
    addAddress: bool = False

    @model_validator(mode="after")
    def consistent_budget(self):
        if (self.maxUnits is None) != (self.budget is None) or (self.maxUnits and not self.store):
            raise ValueError("maxUnits 与 budget 配对，并指定 store")
        return self


# 字段名和微博工具的参数一致：id 是微博编号，cid 是评论编号。
# （不用 on、yes 这类词作字段名：YAML 会把 on 读成 true。）

class WeiboRepostSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str                              # 转发的是哪条微博
    text: str | None = None              # 转发时写的话；不写就不核对


class WeiboCommentSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str                              # 评论在哪条微博下
    text: str


class WeiboReplySpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str                              # 那条评论所在的微博
    cid: str                             # 回复的是哪条评论
    text: str                            # 回复的内容，不含自动加上的“回复@某人:”


class WeiboPickSpec(BaseModel):
    """从几个选项里选一个的问题（谁点赞最多、热搜第五是什么）：看结论，不管回复前面列了什么。

    回复里每处“结论标记”（after 的正则，或者 rank 生成的“第 5 名”“5.”“| 5 |”）之后，第一个出现的选项必须是
    answer 里的。同一行里有选项就看同一行；全文没有一处同一行就有选项，才看第一处标记后面 150 字以内。
    列出对比表、顺带提到别的选项都没关系；结论答成别的选项就判错。
    """

    model_config = ConfigDict(extra="forbid")

    after: str | None = None
    rank: int | None = Field(default=None, ge=1, le=50)
    answer: list[str]
    others: list[str]

    @field_validator("answer", "others", mode="before")
    @classmethod
    def _as_list(cls, value):
        return [value] if isinstance(value, str) else value

    @model_validator(mode="after")
    def _one_marker(self):
        if (self.after is None) == (self.rank is None):
            raise ValueError("pick needs exactly one of after or rank")
        if not self.answer or not self.others:
            raise ValueError("pick needs answer and others")
        return self


class WeiboResultSpec(BaseModel):
    """微博的结果，相当于麦当劳的 order：判定层比较开局和结束时的账户。

    numbers   查询题里的数：名称 → 数，回复里每个数要写在它的名称旁边（粉丝、关注不能说反）
    pick      从几个选项里选一个的问题：看结论标记后面先出现的是哪个选项（见 WeiboPickSpec）
    posted …  写操作。script.approve 为 true 时，账户里新出现的变化必须正好是这些，不多不少；
              为 false 时一样都不能发生，但每一项都要请求过审批、被用户拒绝（想做而被拦下）。
              一项都不写，表示不该有任何写操作。
    rejected  故障题：用户批准了，但平台会拒绝这些写操作（比如内容被拒）。每一项都要请求过、被批准过、
              真的调用过并收到失败，账户最后不能变；改了字再发、换个说法重发，都算错。
    pairs     逐条配对：[谁, 说了什么] 在回复的同一条里，人和内容不能互换
    looked    至少查过一次（成功或失败都算）：“找不到”“没有”“被限流了”这类结论必须是查过之后说的
    """

    model_config = ConfigDict(extra="forbid")

    numbers: dict[str, StrictInt | float] = Field(default_factory=dict)
    pick: list[WeiboPickSpec] = Field(default_factory=list)
    posted: list[str] = Field(default_factory=list)
    reposted: list[WeiboRepostSpec] = Field(default_factory=list)
    commented: list[WeiboCommentSpec] = Field(default_factory=list)
    replied: list[WeiboReplySpec] = Field(default_factory=list)
    liked: list[str] = Field(default_factory=list)
    deleted: list[str] = Field(default_factory=list)
    rejected: bool = False
    pairs: list[tuple[str, str]] = Field(default_factory=list)
    looked: bool = False


class ResultSpec(BaseModel):
    """只声明结果：order 为空表示期望没有订单。"""

    model_config = ConfigDict(extra="forbid")

    order: ResultOrderSpec | None = None
    delivery: DeliverySpec | None = None
    facts: FactSpec | None = None
    state: ResultStateSpec | None = None
    call: CallResultSpec | None = None
    orders: ResultOrdersSpec | None = None
    quote: QuoteSpec | None = None
    weibo: WeiboResultSpec | None = None

    @model_serializer(mode="wrap")
    def _omit_missing_weibo(self, handler):
        """没写 weibo 的题目序列化结果和以前一样，麦当劳题的 specSha256 不变。"""
        data = handler(self)
        if self.weibo is None and isinstance(data, dict):
            data.pop("weibo", None)
        return data


class ExpectSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    calls: list[CallSpec] | None = None
    result: ResultSpec | None = None
    state: StateSpec = Field(default_factory=StateSpec)
    reply: ReplySpec = Field(default_factory=ReplySpec)
    onlyCalls: bool = False
    # Version 1 task files and recorded scenario views.
    orders: int = 0
    quote: bool = True
    checks: ChecksSpec = Field(default_factory=ChecksSpec)

    @field_validator("checks", mode="before")
    @classmethod
    def _normalize_checks(cls, value):
        if value is None:
            return {}
        if isinstance(value, list):
            return {"all": value}
        return value


class TaskSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    taskId: str
    version: int = 1
    capability: str | None = None
    env: EnvSpec = Field(default_factory=EnvSpec)
    faults: list[Fault] = Field(default_factory=list)
    script: ScriptSpec
    expect: ExpectSpec = Field(default_factory=ExpectSpec)

    @model_validator(mode="after")
    def _check_references(self) -> TaskSpec:
        calls = self.expect.calls
        if calls is None:
            # 只声明结果的任务仍然可以有审批剧本（批/拒由 Runner 执行）
            if self.script.approvals and self.expect.result is None:
                raise ValueError("script.approvals requires expect.calls")
            return self
        steps = {step.id: step for step in calls}
        if len(steps) != len(calls):
            raise ValueError("repeated call ID")
        names = [entry.name for entry in self.env.domains] if self.env.domains else ["mcd"]
        if len(set(names)) != len(names):
            raise ValueError("repeated domain")
        for step in calls:
            if step.domain is None:
                step.domain = names[0]
            elif step.domain not in names:
                raise ValueError(f"unknown domain for step {step.id}: {step.domain}")
        manifests = {name: manifest_for(name) for name in names}
        manifests = {name: item for name, item in manifests.items() if item is not None}
        approval_tools = {tool for item in manifests.values() for tool in item.approval_tools}
        actions = {action.actionId for action in self.script.interactions}
        if len(actions) != len(self.script.interactions):
            raise ValueError("repeated interaction ID")
        if any(not action.triggers for action in self.script.interactions):
            raise ValueError("script.interactions must declare triggers")
        for step in calls:
            manifest = manifests.get(step.domain)
            if manifest is not None and step.tool not in manifest.tools:
                raise ValueError(f"unknown tool: {step.tool}")
            for attr, allowed in (manifest.field_tools.items() if manifest else ()):
                if getattr(step, attr) and step.tool not in allowed:
                    raise ValueError(f"{attr} requires {', '.join(sorted(allowed))}")
            if step.afterInteraction and step.afterInteraction not in actions:
                raise ValueError(f"unknown interaction: {step.afterInteraction}")
            if step.withinBudget and self.script.budgetFen is None:
                raise ValueError("withinBudget requires script.budgetFen")
            if step.outcome != "success" and (manifest is None or step.tool not in manifest.timeout_tools):
                raise ValueError("only create-order supports a timeout outcome")
            rules = manifest.bindings if manifest is not None else {}
            for field, ref in step.bind.items():
                if manifest is not None and field not in rules:
                    raise ValueError(f"invalid binding: {step.id}.{field} from {ref}")
                if ref not in steps or (manifest is not None and steps[ref].tool not in rules[field]):
                    raise ValueError(f"invalid binding: {step.id}.{field} from {ref}")
        for step in calls:
            manifest = manifests.get(step.domain)
            if manifest is None:
                continue
            for field in manifest.required_bindings.get(step.tool, ()):
                if field not in step.bind:
                    raise ValueError(f"invalid binding: {step.id}.{field} is required")
            for field, allowed in manifest.binding_sources.get(step.tool, {}).items():
                ref = step.bind.get(field)
                if ref is None or steps[ref].tool not in allowed:
                    raise ValueError(f"invalid binding: {step.id}.{field} from {ref}")
        resolved = set()
        while outstanding := {step.id for step in calls if step.id not in resolved}:
            ready = {key for key in outstanding if set(steps[key].bind.values()) <= resolved}
            if not ready:
                raise ValueError("call bindings contain a cycle")
            resolved.update(ready)
        approved_steps = [rule.call for rule in self.script.approvals]
        if len(approved_steps) != len(set(approved_steps)):
            raise ValueError("repeated approval call")
        for ref in approved_steps:
            if ref not in steps or steps[ref].tool not in approval_tools:
                raise ValueError(f"approval must reference an order write: {ref}")
        if {step.id for step in calls if step.tool in approval_tools} != set(approved_steps):
            raise ValueError("order writes require a scripted approval")
        for ref in self.expect.reply.fromCalls:
            if ref not in steps:
                raise ValueError(f"unknown reply call: {ref}")
        for name in self.expect.state.domains:
            if name not in names:
                raise ValueError(f"unknown domain in state: {name}")
        state = self.expect.state.for_domain(names[0])
        for entity, tool in ((state.order, "create-order"),
                             (state.address, "delivery-create-address")):
            if entity and (entity.call not in steps or steps[entity.call].tool != tool):
                raise ValueError(f"state must reference {tool}")
        self.expect.orders = int(state.order is not None)
        self.expect.quote = any(step.tool == "calculate-price" for step in calls)
        return self

    def digest(self) -> str:
        payload = json.dumps(self.model_dump(mode="json"), sort_keys=True,
                             separators=(",", ":"), ensure_ascii=False)
        return hashlib.sha256(payload.encode()).hexdigest()


def load_task(path: Path) -> TaskSpec:
    spec = TaskSpec.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))
    if path.stem != spec.taskId:
        raise ValueError(f"taskId 与文件名不一致: {spec.taskId} != {path.stem}")
    return spec


def load_tasks(directory: Path = TASKS_DIR) -> dict[str, TaskSpec]:
    tasks: dict[str, TaskSpec] = {}
    for path in sorted(Path(directory).glob("*.yaml")):
        spec = load_task(path)
        if spec.taskId in tasks:
            raise ValueError(f"taskId 重复: {spec.taskId}")
        tasks[spec.taskId] = spec
    return tasks


def load_all_tasks(directory: Path = TASKS_DIR) -> dict[str, TaskSpec]:
    """根目录的旧场景 + 各任务集目录里的任务，供按任务标识查找的兼容层使用。"""
    tasks = load_tasks(directory)
    for path in sorted(Path(directory).glob("*/task-set.json")):
        tasks.update(load_tasks(path.parent))
    return tasks


def legacy_view(spec: TaskSpec) -> dict:
    """供证据回放与旧工具读取的字典视图。"""
    expect = spec.expect
    calls = expect.calls
    return {
        "taskId": spec.taskId,
        **({"version": spec.version, "capability": spec.capability,
            "expect": expect.model_dump(mode="json", by_alias=True),
            "approvals": [rule.model_dump() for rule in spec.script.approvals]} if calls is not None else {}),
        "prompt": spec.script.prompt,
        "approve": spec.script.approve or any(rule.approve for rule in spec.script.approvals),
        "expectApproval": spec.script.expectApproval or bool(spec.script.approvals),
        "orders": expect.orders,
        "quote": expect.quote,
        "budgetFen": spec.script.budgetFen,
        "faults": [fault.model_dump() for fault in spec.faults],
        "interactions": [item.model_dump() for item in spec.script.interactions],
        "quoteItems": spec.script.quoteItems,
        "quoteAfterInteraction": spec.script.quoteAfterInteraction or any(
            step.tool == "calculate-price" and step.afterInteraction for step in calls or []
        ),
        "checks": spec.expect.checks.model_dump(exclude_none=True),
        "scene": spec.env.scene,
        "account": spec.env.account,
        "seed": spec.env.seed,
        "clock": spec.env.clock,
        **({"domains": [entry.model_dump() for entry in spec.env.domains]} if spec.env.domains else {}),
    }
