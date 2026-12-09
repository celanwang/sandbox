"""ride（腾讯打车）领域的契约清单：工具分类、Iris 那边的命令、审批范围。

沙箱里的工具对应桥接脚本调用的 9 个 HTTP 接口（取消接口按 confirm 拆成两个），统一加 tms- 前缀，
避免和麦乐送的 create-order、cancel-order 重名。只改 Iris 本机文件的写命令没有 HTTP 请求，
在这里登记成 local- 开头的“本机工具”，题目和审批脚本可以像沙箱工具一样引用它们；
判分时这类步骤看 Runner 关局前读回的本机文件（证据的 local.ride）。
"""

READ_TOOLS = frozenset({
    "tms-suggestion", "tms-get-on-points", "tms-drop-off-points", "tms-estimate-price",
    "tms-order-ongoing", "tms-order-detail", "tms-driver-location", "tms-cancel-fee",
})
LOCAL_WRITE_TOOLS = frozenset({"local-city-set", "local-addr-upsert", "local-shortcut-upsert", "local-state-delete"})
WRITE_TOOLS = frozenset({"tms-book-order", "tms-cancel-order"}) | LOCAL_WRITE_TOOLS

# Iris 给模型的是一个工具 tencent_ride，具体操作在参数的 command 里。写命令对应到哪个步骤工具：
COMMAND_TOOLS = {
    "create-order": "tms-book-order",
    "cancel-order": "tms-cancel-order",
    "set-resident-city": "local-city-set",
    "addr-upsert-value": "local-addr-upsert",
    "short-cut-upsert-value": "local-shortcut-upsert",
    "delete-state": "local-state-delete",
}
IRIS_TOOLS = frozenset({"tencent_ride"})
IRIS_WRITE_COMMANDS = {"tencent_ride": frozenset(COMMAND_TOOLS)}

BINDINGS: dict[str, frozenset[str]] = {}
REQUIRED_BINDINGS: dict[str, tuple[str, ...]] = {}
BINDING_SOURCES: dict[str, dict[str, frozenset[str]]] = {}
APPROVAL_TOOLS = WRITE_TOOLS
# 下单、取消的超时判定要联合核对传输故障和业务结果，等判分实现后再开放
TIMEOUT_TOOLS: frozenset[str] = frozenset()
FIELD_TOOLS: dict[str, frozenset[str]] = {}
