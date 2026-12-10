"""麦乐送外送子集与真实 MCP 采样的保真回归。"""

import json
from copy import deepcopy
from pathlib import Path

from sandbox.domains.mcd import McDelivery
from sandbox.episodes import DomainConfig, Episode


ROOT = Path(__file__).resolve().parents[1]


ORDER = {
    "addressId": "1000000000000000000000000001", "storeCode": "100001",
    "beType": 2, "orderType": 2, "items": [{"productCode": "100101", "quantity": 1}],
}


def episode(scene="lunch", account="alice", clock="2026-11-10 12:00:00"):
    return Episode([DomainConfig(McDelivery(), scene, account)], 0, [], clock=clock)


def call(ep, name, arguments=None):
    event, fault = ep.invoke(name, arguments or {}, 1, None)
    assert fault is None
    result = event["business"]["result"]
    if name == "query-my-coupons":
        assert event["business"]["text"].startswith("# 您的优惠券列表")
    else:
        assert json.loads(event["business"]["text"]) == result
    return result


def schemas(path: Path, *, harvested: bool = False) -> dict:
    raw = json.loads(path.read_text(encoding="utf-8"))
    entries = raw["result"]["tools"] if harvested else raw
    return {entry["name"]: entry["inputSchema"] for entry in entries}


def structure(value):
    if isinstance(value, dict):
        return {key: structure(item) for key, item in value.items() if key != "description"}
    if isinstance(value, list):
        return [structure(item) for item in value]
    return value


def test_delivery_subset_schema_tracks_harvested_mcp():
    local = schemas(ROOT / "sandbox" / "domains" / "mcd" / "tools.json")
    real = schemas(ROOT / "runs" / "harvest" / "tools-20261202T090621" / "tools.json", harvested=True)

    expected_properties = {
        "delivery-create-address": {"address", "addressDetail", "city", "contactName", "gender", "phone"},
        "query-meals": {"beCode", "beType", "orderType", "reservationDate", "storeCode"},
        "query-meal-detail": {"beCode", "beType", "code", "orderType", "reservationDate", "storeCode"},
        "query-store-coupons": {"beCode", "beType", "orderType", "reservationDate", "storeCode"},
        "query-my-coupons": {"page", "pageSize"},
        "calculate-price": {"beCode", "beType", "items", "needTableware", "orderType",
                            "reservationDate", "storeCode", "withOrder"},
        "create-order": {"addressId", "beCode", "beType", "items", "needTableware", "orderType",
                         "remark", "reservationDate", "storeCode", "withOrder"},
    }
    for name, properties in expected_properties.items():
        assert set(local[name]["properties"]) == properties
        assert properties <= set(real[name]["properties"])

    for name in ("query-meals", "query-meal-detail", "query-store-coupons", "calculate-price", "create-order"):
        assert local[name]["properties"]["orderType"]["enum"] == [2]
        assert local[name]["properties"]["beType"]["enum"] == [2]
    for name in ("calculate-price", "create-order"):
        local_item = local[name]["properties"]["items"]["items"]["properties"]
        real_item = real[name]["properties"]["items"]["items"]["properties"]
        assert local_item["modification"] == real_item["modification"]
        assert local[name]["properties"]["withOrder"] == real[name]["properties"]["withOrder"]
        assert "gmServiceCode" not in local[name]["properties"]
    assert "takeWayCode" not in local["create-order"]["properties"]

    # 除了删去非外送字段、把业务枚举收窄为 2，结构约束应与真实 Schema 完全一致。
    for name in expected_properties:
        expected = deepcopy(real[name])
        expected["properties"].pop("gmServiceCode", None)
        expected["properties"].pop("takeWayCode", None)
        if "orderType" in expected["properties"]:
            expected["properties"]["orderType"]["enum"] = [2]
        if "beType" in expected["properties"]:
            expected["properties"]["beType"]["enum"] = [2]
        assert structure(local[name]) == structure(expected)


def test_query_my_coupons_is_structured_and_keeps_unavailable_rows():
    ep = episode("mcd-mid-04-gz", "mcd-mid-04-gz-account-1", "2025-11-08 19:20:00")
    result = call(ep, "query-my-coupons", {"page": "1", "pageSize": "200"})
    data = result["data"]
    assert data["totalCount"] == 8
    assert len(data["coupons"]) == 8
    breakfast = next(row for row in data["coupons"] if row["id"] == "gz-breakfast")
    assert breakfast["enable"] == 0 and breakfast["unavailableType"] == 1
    dine_in = next(row for row in data["coupons"] if row["id"] == "gz-dinein")
    assert dine_in["orderTypes"] == [1]
    assert dine_in["tags"] == [{"type": 2, "value": "pickup", "label": "到店专用", "color": "#FFBC0D"}]


def test_coupon_requires_id_and_code_with_real_error():
    ep = episode("mcd-mid-04-gz", "mcd-mid-04-gz-account-1", "2025-11-08 19:20:00")
    result = call(ep, "calculate-price", {
        "storeCode": "1400335", "orderType": 2, "beType": 2,
        "items": [{"productCode": "901401", "quantity": 1, "couponId": "gz-nugget-2"}],
    })
    assert result["success"] is False
    assert result["code"] == 600010
    assert result["message"] == "使用优惠券需要couponId和couponCode"


def test_modification_is_accepted_and_affects_quote_identity():
    ep = episode()
    args = {**ORDER, "items": [{
        "productCode": "100103", "quantity": 1,
        "modification": {"values": [{"code": "NO_ICE", "key": "ICE", "quantity": 1}]},
    }]}
    assert call(ep, "calculate-price", args)["success"] is True
    assert ep.account["quotes"][-1]["items"][0]["modification"] == args["items"][0]["modification"]


def test_create_order_detail_matches_observed_field_set():
    ep = episode()
    result = call(ep, "create-order", {**ORDER, "needTableware": True})
    detail = result["data"]["orderDetail"]
    assert set(detail) == {
        "orderId", "orderStatus", "status", "storeName", "orderProductList", "totalAmount",
        "realTotalAmount", "totalDiscountAmount", "couponList", "deliveryInfo", "createTime",
        "deliveryPrice", "realDeliveryPrice", "realPackingFeeTotalPrice", "needTableware",
        "productPrice", "pickupCode", "saleType", "expirePayTime", "payId", "remark",
    }
    assert detail["needTableware"] is True
    assert "productImage" in detail["orderProductList"][0]
    assert {"storeAddress", "takeWay", "lockerCode", "lockerQrCode", "mealAssistance"}.isdisjoint(detail)


def test_create_order_uses_observed_delivery_errors():
    uncovered = episode("lunch", "bob")
    result = call(uncovered, "create-order", {**ORDER, "addressId": "1000000000000000000000000012"})
    assert (result["code"], result["message"]) == (600021, "无法配送到当前地址，请选择其他地址")

    add_on = episode("mcd-mid-02", "mcd-mid-02-account-1", "2025-09-20 12:00:00")
    store = next(store for store in add_on.world["stores"]
                 if any(address["zone"] in store["coverage"] for address in add_on.account["addresses"])
                 and any(meal.get("canWithOrder")
                         for meal in add_on.world["menus"][store.get("menu", "default")]["meals"].values()))
    address = next(address for address in add_on.account["addresses"] if address["zone"] in store["coverage"])
    meals = add_on.world["menus"][store.get("menu", "default")]["meals"]
    product = next(code for code, meal in meals.items() if meal.get("canWithOrder"))
    result = call(add_on, "create-order", {
        "addressId": address["addressId"], "storeCode": store["storeCode"],
        "beCode": store["beCode"], "beType": 2, "orderType": 2,
        "items": [{"productCode": product, "quantity": 1}],
    })
    assert (result["code"], result["message"]) == (499, "不可单独购买\n其他餐品金额需大于0元")


def test_mcp_result_uses_same_envelope_for_structured_content():
    from sandbox.server import call_tool_result

    envelope = {"success": True, "code": 200, "message": "成功", "data": {"value": 1}}
    result = call_tool_result({"result": envelope, "text": json.dumps(envelope, ensure_ascii=False)},
                              include_structured=True)
    assert result.structuredContent == envelope
    assert json.loads(result.content[0].text) == envelope
