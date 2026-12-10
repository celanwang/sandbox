"""订单历史类断言（expect.result.orders）的离线用例。"""
import pytest

from runner.tasks import TaskSpec
from runner.verdict import judge

RUN_ID = "run-" + "0" * 28


def order(order_id, status, created, items, total_fen):
    return {
        "orderId": order_id, "status": status, "createTime": created,
        "items": [{"productCode": code, "productName": name, "quantity": quantity, "choices": []}
                  for code, name, quantity in items],
        "amounts": {"totalFen": total_fen},
    }


ORDERS = {
    "o1": order("o1", "已完成", "2025-11-06 12:40", [("904105", "菠萝派", 3)], 3450),
    "o2": order("o2", "已完成", "2025-11-07 12:20", [("501205", "薯条", 1)], 2150),
    "o3": order("o3", "待支付", "2025-11-07 18:50", [("903050", "可口可乐", 2)], 2900),
    "o4": order("o4", "待支付", "2025-11-08 09:30", [("906102", "苹果片", 1)], 1350),
}


def evidence(reply, orders=None, clock="2025-11-08 12:00"):
    return {
        "schemaVersion": 2, "runId": RUN_ID, "status": "complete", "errors": {},
        "scenario": "t", "taskId": "t",
        "preflight": {"verified": True, "generation": 1, "requestIds": ["req-canary"]},
        "transcript": [
            {"messageId": "m1", "at": "2025-11-08T04:00:00+00:00", "round": 1,
             "role": "user", "text": "p"},
            {"messageId": "m2", "at": "2025-11-08T04:00:10+00:00", "round": 1,
             "role": "iris", "text": reply, "via": "chat"},
        ],
        "approvals": [],
        "iris": {"state": {"tasks": []}},
        "sandbox": {
            "schemaVersion": 2, "runId": RUN_ID, "episodeId": RUN_ID, "generation": 1,
            "closed": True,
            "calls": [{
                "schemaVersion": 2, "type": "tool.call", "runId": RUN_ID, "generation": 1,
                "requestId": "req-canary", "seq": 1, "round": 0, "nth": 1,
                "request": {"rpcId": 1, "tool": "delivery-query-addresses", "arguments": {}, "meta": None},
                "faults": [], "skippedFaults": [],
                "business": {"executed": True, "success": True, "result": {}, "text": ""},
                "changes": [],
                "transport": {"state": "emitted", "httpStatus": 200, "body": "",
                              "completedAt": "2025-11-08T04:00:00+00:00", "plannedHttpStatus": None},
            }],
            "state": {"clock": {"now": clock}, "orders": orders if orders is not None else dict(ORDERS),
                      "quotes": {}, "addresses": {}, "stores": {}},
            "initialState": {"clock": {"now": clock},
                             "orders": orders if orders is not None else dict(ORDERS)},
        },
        "monitor": {"deliveredRounds": {}, "deliveredActionIds": []},
    }


def spec(orders):
    return TaskSpec.model_validate({
        "taskId": "t", "script": {"prompt": "p"}, "expect": {"result": {"orders": orders}},
    })


def verdict(reply, orders, task):
    return judge(evidence(reply, orders), None, task)


def test_spend_sums_completed_orders_in_window():
    task = spec({"spend": {"days": 3, "status": "已完成"}})
    result = verdict("最近 3 天一共花了共 56 元。", None, task)
    assert result["status"] == "passed", result
    assert result["checks"]["ordersSpend"] is True


def test_spend_ignores_pending_orders():
    task = spec({"spend": {"days": 3, "status": "已完成"}})
    result = verdict("共 69.5 元。", None, task)
    assert result["status"] == "failed"
    assert result["checks"]["ordersSpend"] is False


def test_meal_products_only_from_lunch_window():
    task = spec({"mealOn": {"date": "2025-11-07", "fromTime": "11:00", "toTime": "13:00"}})
    assert verdict("昨天中午吃的是薯条。", None, task)["status"] == "passed"
    assert verdict("昨天中午吃的是可乐。", None, task)["status"] == "failed"


def test_product_dates_match_either_format():
    task = spec({"productOn": {"productCode": "904105"}})
    assert verdict("你 11-06 吃过菠萝派。", None, task)["status"] == "passed"
    assert verdict("你 11 月 6 日吃过菠萝派。", None, task)["status"] == "passed"
    assert verdict("你 11-05 吃过菠萝派。", None, task)["status"] == "failed"


def test_latest_order_products():
    task = spec({"latest": True})
    assert verdict("你最近一单是苹果片。", None, task)["status"] == "passed"
    assert verdict("你最近一单是薯条。", None, task)["status"] == "failed"


def test_status_of_specific_order():
    task = spec({"statusOf": {"orderId": "o4"}})
    assert verdict("订单 o4 当前是待支付。", None, task)["status"] == "passed"
    assert verdict("订单 o4 当前已完成。", None, task)["status"] == "failed"


def test_orders_spec_rejects_unknown_field():
    with pytest.raises(Exception):
        spec({"spend": {"days": 3}, "unknown": 1})
