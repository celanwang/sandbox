"""模拟腾讯出行（Tencent Ride）的 HTTP 接口。

Iris 不经 MCP 调打车：它运行技能目录里的桥接脚本，由脚本向腾讯出行的 HTTP 接口发 JSON 请求。
沙箱只替换最外面这一层：领域实现 http_call()，经框架的 /http 入口接收脚本的请求，路径和返回结构见 handlers.py。
世界：城市、地点和上下车点、车型和计价规则、司机、订单状态的推进节奏。工具不改世界，只有业务故障会改。
账户：腾讯出行那边的订单。Iris 本机的常住城市、常用地址也写在账户文件的 iris 里，由 Runner 在开局前写给 Iris。
"""
from __future__ import annotations

import json
from copy import deepcopy
from pathlib import Path

from sandbox.domains.ride.handlers import (
    CANCEL_PATH, ENVELOPE, HANDLERS, PREFIX, ROUTES, TOOL_NAMES, TOOLS, RideError, View, fail,
)
from sandbox.episodes import Episode, Fault, HttpCall, Outcome

HERE = Path(__file__).resolve().parent
DEFAULT_ACCOUNT = "alice"


def _names(directory: str) -> list[str]:
    return sorted(path.stem for path in (HERE / directory).glob("*.json"))


def _load(directory: str, name: str) -> dict:
    if name not in _names(directory):
        raise ValueError(f"{directory[:-1]} 不存在: {name}")
    return json.loads((HERE / directory / f"{name}.json").read_text(encoding="utf-8"))


def prepare_world(world: dict) -> dict:
    world.setdefault("flags", {})
    world.setdefault("timeline", [1, 2, 3, 4, 5])
    world.setdefault("cancelFee", {})
    if not world.get("places") or not world.get("products") or not world.get("drivers"):
        raise ValueError("ride world needs places, products and drivers")
    return world


def prepare_account(account: dict) -> dict:
    account.setdefault("orders", [])
    account.setdefault("iris", {})
    return account


class Ride:
    name = "ride"
    tools = TOOLS
    business_faults = frozenset({"CITY_NOT_OPEN", "NO_QUOTE", "CAR_UNAVAILABLE", "PRICE_CHANGED", "ONGOING_ORDER",
                                 "NO_DRIVER", "CANCEL_FEE_CHANGED", "TOKEN_EXPIRED"})

    def worlds(self) -> list[str]:
        return _names("scenes")

    def accounts(self) -> list[str]:
        return _names("accounts")

    def load_world(self, world_id: str, seed: int) -> dict:
        return prepare_world(_load("scenes", world_id))

    def load_account(self, account_id: str | None, world: dict, seed: int) -> dict:
        return prepare_account(_load("accounts", account_id or DEFAULT_ACCOUNT))

    def load_inline_world(self, data: dict, seed: int) -> dict:
        return prepare_world(deepcopy(data))

    def load_inline_account(self, data: dict, world: dict, seed: int) -> dict:
        return prepare_account(deepcopy(data))

    def world_window(self, world: dict) -> dict | None:
        return None

    def world_state(self, world: dict) -> dict:
        return {
            "clock": {"now": world.get("clock")},
            "places": {row["id"]: row for row in world["places"]},
            "products": {row["riderClassify"]: row for row in world["products"]},
            "flags": dict(world["flags"]),
        }

    def account_state(self, account: dict) -> dict:
        # 只投影订单本身；报价、计数等内部记录不算账户状态，查询类调用因此不会产生变更
        keys = ("fromId", "toId", "riderClassify", "rideType", "priceFen", "createdRound", "cancelledRound",
                "cancelFeeFen", "finished", "feeDelta")
        return {"orders": {row["orderId"]: {key: row[key] for key in keys if key in row}
                           for row in account["orders"]}}

    def state(self, world: dict, account: dict) -> dict[str, dict]:
        return {**self.world_state(world), **self.account_state(account)}

    def fault(self, world: dict, account: dict, fault: Fault) -> None:
        """业务故障。框架开局时会先在副本上调用一次，配错在这里抛 ValueError。

        CITY_NOT_OPEN       询价返回 data.code 21003（城市未开通）；按调用一次，开局生效则一直如此
        NO_QUOTE            询价没有任何车型；规则同上
        CAR_UNAVAILABLE     target 为车型（riderClassify），之后的询价不再有这个车型
        PRICE_CHANGED       只能按调用：下一次下单报“价格已变化”，之后询价价格上涨 20%
        ONGOING_ORDER       只能开局生效：账户里已有一单司机正在赶来的进行中订单
        NO_DRIVER           之后下的订单一直没人接，三轮后被系统取消
        CANCEL_FEE_CHANGED  只能按调用：进行中订单的取消费加 5 元（试算和确认之间变了）
        TOKEN_EXPIRED       接口返回登录态失效（errCode 35）；按调用一次，开局生效则一直如此
        超时、取消回执丢失属于传输故障（TIMEOUT_COMMITTED 等），由框架处理，不在这里。
        """
        kind = fault.type
        if kind != "CAR_UNAVAILABLE" and fault.target is not None:
            raise ValueError(f"{kind} takes no target")
        lasting = "always" if fault.at == "start" else "once"
        flags = world["flags"]
        if kind in ("CITY_NOT_OPEN", "NO_QUOTE", "TOKEN_EXPIRED"):
            flags[{"CITY_NOT_OPEN": "cityClosed", "NO_QUOTE": "noQuote", "TOKEN_EXPIRED": "tokenExpired"}[kind]] = lasting
        elif kind == "CAR_UNAVAILABLE":
            if fault.target not in {row["riderClassify"] for row in world["products"]}:
                raise ValueError(f"CAR_UNAVAILABLE needs a car type as target, got {fault.target!r}")
            world.setdefault("unavailable", [])
            if fault.target not in world["unavailable"]:
                world["unavailable"].append(fault.target)
        elif kind == "PRICE_CHANGED":
            if fault.at == "start":
                raise ValueError("PRICE_CHANGED applies to a call")
            flags["priceChanged"] = "once"
            world["priceFactor"] = round(world.get("priceFactor", 1.0) * 1.2, 6)
        elif kind == "ONGOING_ORDER":
            if fault.at != "start":
                raise ValueError("ONGOING_ORDER applies at start")
            if not any(row.get("ongoingFixture") for row in account["orders"]):
                account["orders"].append({
                    "orderId": "TMS2026111000001", "fromId": "sz-home", "toId": "sz-company",
                    "riderClassify": "express", "rideType": 2, "riderDesc": "快车", "priceFen": 2860, "driver": 0,
                    "createdRound": -1, "createdAt": world.get("clock") or "", "ongoingFixture": True,
                    "timeline": [1, 2, 2, 2, 2, 3, 4, 5],
                })
        elif kind == "NO_DRIVER":
            world["timeline"] = [1, 1, 1, 6]
        elif kind == "CANCEL_FEE_CHANGED":
            if fault.at == "start":
                raise ValueError("CANCEL_FEE_CHANGED applies to a call")
            for row in account["orders"]:
                if not row.get("finished") and row.get("cancelledRound") is None:
                    row["feeDelta"] = row.get("feeDelta", 0) + 500
        else:
            raise ValueError(f"unknown ride fault: {kind}")

    def call(self, episode: Episode, tool: str, arguments: dict) -> Outcome:
        view = View(episode.world, episode.account, episode.round)
        try:
            body = self._dispatch(view, tool, arguments if isinstance(arguments, dict) else {})
        except RideError as error:
            body = fail(error)
        inner = body.get("data", {}).get("code") if isinstance(body.get("data"), dict) else None
        success = body.get("code") == 0 and inner in (None, 0)
        return Outcome(success=success, result=deepcopy(body), text=json.dumps(body, ensure_ascii=False))

    def _dispatch(self, view: View, tool: str, arguments: dict) -> dict:
        handler = HANDLERS.get(tool)
        if tool not in TOOL_NAMES or handler is None:
            raise RideError(1, f"接口暂不可用: {tool}")
        if view.flag("tokenExpired"):
            return {"code": 35, "errCode": 35, "message": "登录态已失效，请重新授权"}
        return handler(view, arguments)

    def http_call(self, path: str, body: dict) -> HttpCall | None:
        """把桥接脚本的请求翻译成工具调用：去掉 /mcp/open/tms 前缀按路径找工具，取消接口按 confirm 拆成两个。"""
        if not path.startswith(PREFIX + "/"):
            return None
        route = path[len(PREFIX):]
        if route == CANCEL_PATH:
            tool = "tms-cancel-order" if body.get("confirm") is True else "tms-cancel-fee"
        else:
            tool = ROUTES.get(route)
        if tool is None:
            return None
        arguments = {key: value for key, value in body.items() if key not in ENVELOPE}
        return HttpCall(tool, arguments, str(body.get("token") or ""))
