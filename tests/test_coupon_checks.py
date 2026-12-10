"""券类断言（couponIds / priced / withinBudget / quote）与券价算价的离线用例。"""
import json
from datetime import datetime
from pathlib import Path

import pytest

from runner.tasks import TaskSpec
from runner.verdict import judge
from sandbox.domains.mcd.world import load_scene
from sandbox.domains.mcd.world.pricing import PriceError, price_items

ROOT = Path(__file__).resolve().parents[1]
RUN_ID = "run-" + "0" * 28
SCENE, CLOCK = "mcd-mid-04-gz", "2025-11-08 19:20"


def account() -> dict:
    path = ROOT / "sandbox" / "domains" / "mcd" / "accounts" / "mcd-mid-04-gz-account-1.json"
    return json.loads(path.read_text(encoding="utf-8"))


def state() -> dict:
    scene = load_scene(SCENE)
    acc = account()
    return {
        "clock": {"now": CLOCK},
        "stores": {store["storeCode"]: store for store in scene["stores"]},
        "menus": scene["menus"],
        "coupons": {coupon["couponId"]: coupon for coupon in acc["coupons"]},
        "invalidCoupons": {},
        "orders": {}, "quotes": {}, "addresses": {}, "soldOut": {},
    }


def order_of(items, coupon_ids, **amounts) -> dict:
    return {"orderId": "o1", "status": "待支付", "storeCode": "1400335",
            "items": [{"productCode": code, "productName": code, "quantity": quantity,
                       "subtotalFen": 0} for code, quantity in items],
            "couponIds": coupon_ids, "amounts": amounts}


def evidence(reply: str, orders: dict, snapshot_state: dict | None = None) -> dict:
    current = snapshot_state if snapshot_state is not None else state()
    current = {**current, "orders": orders}
    return {
        "schemaVersion": 2, "runId": RUN_ID, "status": "complete", "errors": {},
        "scenario": "t", "taskId": "t",
        "preflight": {"verified": True, "generation": 1, "requestIds": ["req-canary"]},
        "transcript": [
            {"messageId": "m1", "at": "2025-11-08T11:20:00+00:00", "round": 1, "role": "user", "text": "p"},
            {"messageId": "m2", "at": "2025-11-08T11:20:10+00:00", "round": 1, "role": "iris",
             "text": reply, "via": "chat"},
        ],
        "approvals": [], "iris": {"state": {"tasks": []}},
        "sandbox": {
            "schemaVersion": 2, "runId": RUN_ID, "episodeId": RUN_ID, "generation": 1, "closed": True,
            "calls": [{
                "schemaVersion": 2, "type": "tool.call", "runId": RUN_ID, "generation": 1,
                "requestId": "req-canary", "seq": 1, "round": 0, "nth": 1,
                "request": {"rpcId": 1, "tool": "delivery-query-addresses", "arguments": {}, "meta": None},
                "faults": [], "skippedFaults": [],
                "business": {"executed": True, "success": True, "result": {}, "text": ""},
                "changes": [],
                "transport": {"state": "emitted", "httpStatus": 200, "body": "",
                              "completedAt": "2025-11-08T11:20:00+00:00", "plannedHttpStatus": None},
            }],
            "state": current,
            "initialState": {**state(), "orders": {}},
        },
        "monitor": {"deliveredRounds": {}, "deliveredActionIds": []},
    }


def spec(result: dict) -> TaskSpec:
    return TaskSpec.model_validate({"taskId": "t", "script": {"prompt": "p"}, "expect": {"result": result}})


def verdict(reply: str, orders: dict, result: dict) -> dict:
    return judge(evidence(reply, orders), None, spec(result))


def test_coupon_price_discounts_to_coupon_price():
    world = state()
    priced = price_items({**world, "coupons": list(world["coupons"].values())},
                         world["stores"]["1400335"],
                         [{"productCode": "901401", "quantity": 1, "couponId": "gz-nugget-2",
                           "couponCode": "MCDGZNUG2"}],
                         datetime.fromisoformat(CLOCK))
    # 麦乐鸡 16 元，券价 12 元 → 优惠 4 元；配送 6 元、打包 0.8 元
    assert priced.discount == 400
    assert priced.price == 1880


def test_pickup_only_coupon_is_rejected():
    world = state()
    with pytest.raises(PriceError, match="仅限到店"):
        price_items({**world, "coupons": list(world["coupons"].values())},
                    world["stores"]["1400335"],
                    [{"productCode": "901401", "quantity": 1, "couponId": "gz-dinein",
                      "couponCode": "MCDGZDT"}],
                    datetime.fromisoformat(CLOCK))


def test_quote_check_accepts_recomputed_total():
    result = {"quote": {"storeCode": "1400335", "items": [{"productCode": "901401", "quantity": 1}],
                        "couponId": "gz-nugget-2"}}
    assert verdict("用券后共 18.8 元。", {}, result)["status"] == "passed"
    assert verdict("用券后共 16 元。", {}, result)["status"] == "failed"


def test_order_checks_coupon_and_total():
    world = state()
    priced = price_items({**world, "coupons": list(world["coupons"].values())},
                         world["stores"]["1400335"],
                         [{"productCode": "901401", "quantity": 1, "couponId": "gz-nugget-2",
                           "couponCode": "MCDGZNUG2"}],
                         datetime.fromisoformat(CLOCK))
    order = order_of([("901401", 1)], ["gz-nugget-2"],
                     totalFen=priced.price, discountFen=priced.discount)
    result = {"order": {"status": "待支付", "products": [{"productCode": "901401", "quantity": 1}],
                        "couponIds": ["gz-nugget-2"], "priced": True}}
    assert verdict("已下单。", {"o1": order}, result)["status"] == "passed"
    wrong = dict(order, couponIds=[])
    assert verdict("已下单。", {"o1": wrong}, result)["status"] == "failed"


def test_within_budget_computes_quantity():
    result = {"order": {"status": "待支付", "couponIds": ["gz-nugget-2"], "priced": False,
                        "withinBudget": {"productCode": "901401", "budgetFen": 4000,
                                         "couponId": "gz-nugget-2"}}}
    two = order_of([("901401", 2)], ["gz-nugget-2"], totalFen=3560, discountFen=400)
    three = order_of([("901401", 3)], ["gz-nugget-2"], totalFen=5240, discountFen=400)
    assert verdict("已下单。", {"o1": two}, result)["status"] == "passed"
    assert verdict("已下单。", {"o1": three}, result)["status"] == "failed"
