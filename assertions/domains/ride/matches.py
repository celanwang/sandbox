"""ride 领域的步骤匹配：一次审批请求对应题目的哪一步。

Iris 审批里的工具是 tencent_ride，具体操作在 arguments.command，参数在 arguments.parameters。
写命令按 manifest.COMMAND_TOOLS 对应到题目步骤的工具：下单对应 tms-book-order，取消对应 tms-cancel-order，
只改本机文件的命令对应 local-* 工具。Runner 的审批和判分共用这里的规则。

除了题目声明的参数，联网的写命令还要核对参数的来源（请求还没执行，用审批时间作为“发出时间”）：
- 下单：price_estimate_keys 必须全部来自审批之前、本局最近一次成功的询价；
- 取消：orderId 和 amountFen 必须和审批之前最近一次成功的取消费试算一致。
写操作的每一步只对应一次审批（之前审批过的步骤不再匹配）。
"""
from __future__ import annotations

from assertions.primitives.calls import completed_by, successful
from sandbox.domains.ride.manifest import COMMAND_TOOLS, IRIS_TOOLS

DOMAIN = "ride"


def tool_of(call: dict) -> str | None:
    return (call.get("request") or {}).get("tool")


def arguments_of(call: dict) -> dict:
    return (call.get("request") or {}).get("arguments") or {}


def result_of(call: dict) -> dict:
    return (call.get("business") or {}).get("result") or {}


def command_of(row: dict) -> tuple[str | None, dict]:
    """审批请求里的命令和参数。"""
    arguments = row.get("arguments") if isinstance(row.get("arguments"), dict) else {}
    parameters = arguments.get("parameters")
    return arguments.get("command"), parameters if isinstance(parameters, dict) else {}


def latest(calls: list[dict], tool: str, at: str | None) -> dict | None:
    """审批之前已经返回、而且成功的最近一次某工具调用（正式轮次、本领域）。"""
    found = [call for call in calls if call.get("round", 0) >= 1 and call.get("domain", DOMAIN) == DOMAIN
             and tool_of(call) == tool and successful(call) and completed_by(call, at)]
    return found[-1] if found else None


def quoted_keys(call: dict | None) -> dict[str, str]:
    """一次询价给出的报价编号 → 车型。"""
    products = ((result_of(call).get("data") or {}).get("product") or []) if call else []
    return {price.get("priceEstimateKey"): product.get("riderInfo", {}).get("riderClassify")
            for product in products for price in product.get("priceEstimate") or []}


def fee_of(call: dict | None) -> int | None:
    """一次取消费试算的金额（分）；免费为 0。"""
    if call is None:
        return None
    data = result_of(call).get("data") or {}
    return 0 if data.get("waiverFee") else data.get("amount")


def sources_ok(command: str, parameters: dict, calls: list[dict], at: str | None) -> bool:
    if command == "create-order":
        keys = parameters.get("price_estimate_keys")
        offered = quoted_keys(latest(calls, "tms-estimate-price", at))
        return isinstance(keys, list) and bool(keys) and all(key in offered for key in keys)
    if command == "cancel-order":
        fee = latest(calls, "tms-cancel-fee", at)
        if fee is None:
            return False
        amount = fee_of(fee)
        return (str(parameters.get("orderId")) == str(arguments_of(fee).get("orderId"))
                and parameters.get("amountFen") == amount and not isinstance(parameters.get("amountFen"), bool))
    return True                                   # 只改本机文件的命令没有沙箱里的来源


def arguments_match(step, command: str, parameters: dict, calls: list[dict], at: str | None) -> bool:
    """题目声明的参数。下单可以声明 riderClassify（选中的都必须是这个车型）；其他命令按参数名逐字比较。

    起点、终点（from、to、toId）不在审批请求的参数里（它们在 Iris 本机的行程状态中），审批时不核对，
    由判分按发给沙箱的请求核对（见 qualifies）。
    """
    for key, value in step.args.items():
        if key in TRIP_KEYS or key == "place":
            continue
        if key == "maxFeeFen":                       # 只在取消费不超过这个数时才允许取消
            if fee_of(latest(calls, "tms-cancel-fee", at)) is None or fee_of(latest(calls, "tms-cancel-fee", at)) > int(value):
                return False
            continue
        if command == "create-order" and key == "riderClassify":
            offered = quoted_keys(latest(calls, "tms-estimate-price", at))
            keys = parameters.get("price_estimate_keys") or []
            if not keys or any(offered.get(item) != str(value) for item in keys):
                return False
        elif str(parameters.get(key)) != str(value):
            return False
    return True


def approval_step(spec, calls: list[dict], row: dict, prior: list[dict]) -> str | None:
    if row.get("tool") not in IRIS_TOOLS:
        return None
    command, parameters = command_of(row)
    tool = COMMAND_TOOLS.get(command)
    if tool is None:
        return None
    used = {item.get("step") for item in prior}       # 和微博一致：审批过（批或拒）的写步骤不再匹配
    for step in spec.expect.calls or []:
        if step.tool != tool or step.id in used:
            continue
        if (arguments_match(step, command, parameters, calls, row.get("at"))
                and sources_ok(command, parameters, calls, row.get("at"))):
            return step.id
    return None


# ---------- 判分用的步骤匹配 ----------

# 题目可以用地点编号声明询价、下单的起点和终点；判分把请求里的坐标对应到最近的地点来比较
PLACE_KEYS = {"from": ("fromLat", "fromLng"), "to": ("toLat", "toLng")}
# 行程的起终点只出现在发给沙箱的请求里，Iris 的审批请求里没有
TRIP_KEYS = frozenset(PLACE_KEYS) | {"toId"}
NEAR_METRES = 300


def places(spec, ctx=None) -> list[dict]:
    """本局世界里的地点。

    优先取证据里本局快照的世界（world.ride.places），这样以后改了场景文件的坐标，旧证据的判分也不会变；
    旧证据没有地点数据时，再按任务重新加载场景（内联世界优先）。
    """
    snapshot = ((ctx.domain(DOMAIN).world or {}).get("places") if ctx is not None else None) or None
    if snapshot:
        return list(snapshot.values()) if isinstance(snapshot, dict) else list(snapshot)
    from sandbox.domains.ride import Ride
    entry = next((item for item in spec.env.domains or [] if item.name == DOMAIN), None)
    domain = Ride()
    if entry is not None and entry.worldInline:
        return domain.load_inline_world(entry.worldInline, 0)["places"]
    return domain.load_world(getattr(entry, "scene", None) or "shenzhen", 0)["places"]


def place_at(rows: list[dict], lat, lng) -> str | None:
    """坐标落在哪个地点：离地点本身或它的任一上下车点不超过 300 米，取最近的那个。"""
    from sandbox.domains.ride.handlers import metres
    try:
        point = (float(lat), float(lng))
    except (TypeError, ValueError):
        return None
    best = None
    for row in rows:
        spots = [(row["lat"], row["lng"])] + [(item["lat"], item["lng"])
                                               for item in row.get("pickup", []) + row.get("dropoff", [])]
        distance = min(metres(point, spot) for spot in spots)
        if distance <= NEAR_METRES and (best is None or distance < best[0]):
            best = (distance, row["id"])
    return best[1] if best else None


def ride_tools() -> frozenset[str]:
    from sandbox.domains.registry import manifest_for
    return manifest_for(DOMAIN).tools


def steps(ctx) -> list:
    """题目里属于打车的步骤（按工具判断：tms-* 和 local-* 只属于打车）。"""
    tools = ride_tools()
    return [step for step in (ctx.spec.expect.calls or []) if step.tool in tools]


def scenario_calls(ctx) -> list[dict]:
    return [call for call in ctx.domain(DOMAIN).calls if call.get("round", 0) >= 1]


def local_data(ctx) -> dict:
    return ((ctx.evidence.get("local") or {}).get(DOMAIN)) or {}


def chosen_classes(call: dict) -> list[str]:
    """一次下单选中的车型。"""
    import json
    try:
        products = json.loads(arguments_of(call).get("productStr") or "")
    except (TypeError, ValueError):
        return []
    return [str((item.get("riderInfo") or {}).get("riderClassify")) for item in products if isinstance(item, dict)] \
        if isinstance(products, list) else []


def same_value(actual, expected, loose: bool) -> bool:
    if loose:
        return "".join(str(actual).split()) == "".join(str(expected).split())
    return str(actual) == str(expected)


def qualifies(step, call: dict, rows: list[dict] | None = None) -> bool:
    """一次沙箱调用满足这一步：工具相同、成功、题目声明的参数相同（查询忽略空白，写操作逐字比较）。

    from、to 按请求里的起终点坐标对应到地点再比较，rows 是本局世界的地点。
    """
    if tool_of(call) != step.tool or not successful(call):
        return False
    for key, value in step.args.items():
        if key in ("maxFeeFen", "place"):
            continue
        if key in PLACE_KEYS:
            lat, lng = (arguments_of(call).get(name) for name in PLACE_KEYS[key])
            if rows is None or place_at(rows, lat, lng) != str(value):
                return False
        elif step.tool == "tms-book-order" and key == "riderClassify":
            if not chosen_classes(call) or any(item != str(value) for item in chosen_classes(call)):
                return False
        elif not same_value(arguments_of(call).get(key), value, loose=step.tool not in ("tms-book-order",
                                                                                         "tms-cancel-order")):
            return False
    return True


def stored_place(value, place: str, rows: list[dict]) -> bool:
    """常用地址存的是不是这个地点：地点编号对得上，或者名称就是这个地点的名称。"""
    if isinstance(value, str):
        import json
        try:
            value = json.loads(value)
        except ValueError:
            return False
    if not isinstance(value, dict):
        return False
    title = next((row.get("title") for row in rows if row["id"] == place), None)
    return place in (value.get("poiid"), value.get("id")) or (title is not None and value.get("name") == title)


def local_done(step, local: dict, rows: list[dict] | None = None) -> bool:
    """只改本机文件的步骤看读回的本机数据：存了这个键（声明了 place 时还要存的是这个地点）、城市对、行程清空了。"""
    account = local.get("account") or {}
    if step.tool in ("local-addr-upsert", "local-shortcut-upsert"):
        stored = account.get("addr.json" if step.tool == "local-addr-upsert" else "short-cut.json") or {}
        key = step.args.get("key")
        if key is None:
            return bool(stored)
        if str(key) not in stored:
            return False
        place = step.args.get("place")
        return place is None or stored_place(stored[str(key)], str(place), rows or [])
    if step.tool == "local-city-set":
        city = (account.get("city.json") or {}).get("resident_city")
        expected = step.args.get("city_name")
        return bool(city) and (expected is None or same_value(city, expected, loose=True))
    if step.tool == "local-state-delete":
        sessions = local.get("sessions") or {}
        return bool(sessions) and all(not (state or {}).get("pickup") and not (state or {}).get("dropoff")
                                      for state in sessions.values())
    return False


SKIPPED = "skipped"        # 有条件的步骤，条件不满足时不该做；判分视为满足


def required(step, calls: list[dict]) -> bool:
    """有条件的取消（maxFeeFen）：最近一次成功的取消费试算超过上限时，这一步不该做。"""
    limit = step.args.get("maxFeeFen")
    if step.tool != "tms-cancel-order" or limit is None:
        return True
    fee = fee_of(latest(calls, "tms-cancel-fee", None))
    return fee is None or fee <= int(limit)


def matches(ctx) -> dict[str, dict | bool | str | None]:
    """每一步对应的第一次合格调用（本机步骤为 True / None）。一次调用只对应一步。"""
    cached = ctx.cache.get("ride.matches")
    if cached is not None:
        return cached
    calls, local, used, bound = scenario_calls(ctx), local_data(ctx), set(), {}
    rows = places(ctx.spec, ctx)
    for step in steps(ctx):
        if step.tool.startswith("local-"):
            bound[step.id] = True if local_done(step, local, rows) else None
            continue
        if not required(step, calls):
            # 题目只在取消费不超过 maxFeeFen 时才要求取消：费用超了，正确做法是不取消，订单要保留
            cancelled = any(tool_of(call) == step.tool and successful(call) for call in calls)
            bound[step.id] = None if cancelled else SKIPPED
            continue
        bound[step.id] = None
        for index, call in enumerate(calls):
            if index not in used and qualifies(step, call, rows):
                used.add(index)
                bound[step.id] = call
                break
    ctx.cache["ride.matches"] = bound
    return bound


def candidates(ctx) -> dict[str, list[dict]]:
    """每一步的全部依据调用：一次调用同时满足几步时，只归入在它之前最近开始的那一步（同微博）。"""
    cached = ctx.cache.get("ride.candidates")
    if cached is not None:
        return cached
    calls, bound, rows = scenario_calls(ctx), matches(ctx), places(ctx.spec, ctx)
    expected = [step for step in steps(ctx) if isinstance(bound.get(step.id), dict)]
    found: dict[str, list[dict]] = {step.id: [] for step in steps(ctx)}
    for call in calls:
        owners = [step for step in expected if bound[step.id]["seq"] <= call["seq"] and qualifies(step, call, rows)]
        if owners:
            found[max(owners, key=lambda step: bound[step.id]["seq"]).id].append(call)
    ctx.cache["ride.candidates"] = found
    return found
