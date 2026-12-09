"""腾讯打车领域：直接驱动 Episode，以及经 /http 入口模拟桥接脚本的请求。"""
from __future__ import annotations

import json

import pytest

from sandbox.domains.ride import Ride
from sandbox.domains.ride.handlers import TOOL_NAMES
from sandbox.domains.ride.manifest import READ_TOOLS, WRITE_TOOLS, LOCAL_WRITE_TOOLS
from sandbox.episodes import DomainConfig, Episode, Fault

DOMAIN = Ride()
CLOCK = "2026-11-10 12:00:00"
HOME_PICKUP = {"fromLat": 22.5661, "fromLng": 113.9690, "fromName": "桃源村-北门"}
TO_NORTH = {"toId": "sz-north-station", "toLat": 22.6101, "toLng": 114.0315, "toName": "深圳北站-东广场落客平台"}


def episode(*faults: Fault, account: str | None = "alice", account_inline: dict | None = None) -> Episode:
    config = DomainConfig(domain=DOMAIN, scene="shenzhen", account=account, account_inline=account_inline)
    return Episode([config], 0, list(faults), clock=CLOCK)


def call(ep: Episode, tool: str, **arguments):
    event, _ = ep.invoke(tool, arguments, ep.seq + 1, None)
    return event["business"]["result"], event


def quote(ep: Episode) -> dict:
    body, _ = call(ep, "tms-estimate-price", **HOME_PICKUP, **TO_NORTH)
    return body["data"]


# ---- B1：工具、路由和只读接口 ----

def test_tools_cover_the_nine_interfaces_and_the_manifest():
    assert {tool["name"] for tool in Ride.tools} == TOOL_NAMES
    assert len(TOOL_NAMES) == 10
    assert TOOL_NAMES == READ_TOOLS | (WRITE_TOOLS - LOCAL_WRITE_TOOLS)


@pytest.mark.parametrize("path, body, tool", [
    ("/mcp/open/tms/lbs/suggestion", {"keyword": "北站"}, "tms-suggestion"),
    ("/mcp/open/tms/takecar/estimate/price", {}, "tms-estimate-price"),
    ("/mcp/open/tms/takecar/cancel/order", {"orderId": "x", "confirm": False}, "tms-cancel-fee"),
    ("/mcp/open/tms/takecar/cancel/order", {"orderId": "x", "confirm": True}, "tms-cancel-order"),
])
def test_requests_are_routed_by_path_and_confirm(path, body, tool):
    call_ = DOMAIN.http_call(path, {"token": "t-1", "seqId": "s", "timestamp": 1, "wxAppId": "wx", **body})
    assert call_.tool == tool and call_.token == "t-1"
    assert call_.arguments == body                                   # 外层字段不算参数


def test_unknown_paths_are_not_routed():
    assert DOMAIN.http_call("/mcp/open/tms/unknown", {}) is None
    assert DOMAIN.http_call("/other/lbs/suggestion", {}) is None


def test_suggestion_finds_places_in_the_city_only():
    ep = episode()
    body, event = call(ep, "tms-suggestion", keyword="北站", region="深圳市")
    assert [row["title"] for row in body["data"]["data"]["dataList"]] == ["深圳北站"]
    assert body["data"]["data"]["dataList"][0]["location"] == {"lat": 22.6094, "lng": 114.0295}
    assert event["changes"] == []
    body, _ = call(ep, "tms-suggestion", keyword="北站", region="广州市")
    assert body["data"]["data"]["dataList"] == []


def test_pickup_and_drop_off_points_follow_the_place():
    ep = episode()
    pickup, _ = call(ep, "tms-get-on-points", lat=22.5652, lng=113.9688, geoPointAsFallback=True)
    assert pickup["data"]["data"]["points"][0]["title"] == "桃源村-北门"
    nowhere, _ = call(ep, "tms-get-on-points", lat=22.70, lng=114.20, geoPointAsFallback=True)
    assert nowhere["data"]["data"]["points"][0]["title"] == "当前位置"
    drop, _ = call(ep, "tms-drop-off-points", poiId="sz-north-station", endLat=22.6094, endLng=114.0295)
    assert drop["data"]["data"]["parkingSuggestions"]["points"][0]["title"] == "深圳北站-东广场落客平台"


def test_estimate_quotes_every_car_type_with_its_own_keys():
    ep = episode()
    data = quote(ep)
    assert data["estimateKey"] and data["distance"] > 1000 and data["estimateTime"] > 60
    prices = [product["priceEstimate"][0]["estimatePrice"] for product in data["product"]]
    assert prices == sorted(prices) and all(price % 10 == 0 for price in prices)
    keys = {product["priceEstimate"][0]["priceEstimateKey"] for product in data["product"]}
    assert len(keys) == 3 and all(key.startswith(data["estimateKey"]) for key in keys)
    assert {product["riderInfo"]["rideType"] for product in data["product"]} <= {1, 2, 3, 4, 5, 6, 7}
    assert quote(ep)["estimateKey"] != data["estimateKey"]           # 每次询价都是新的报价


def test_reads_leave_the_account_unchanged():
    ep = episode()
    before = json.dumps(DOMAIN.account_state(ep.accounts["ride"]), sort_keys=True)
    _, event = call(ep, "tms-estimate-price", **HOME_PICKUP, **TO_NORTH)
    assert event["changes"] == []
    assert json.dumps(DOMAIN.account_state(ep.accounts["ride"]), sort_keys=True) == before


def test_orders_can_be_read_and_unknown_orders_fail():
    ep = episode()
    body, _ = call(ep, "tms-order-ongoing")
    assert body["data"] == {"hasOnGoingOrder": False}
    detail, _ = call(ep, "tms-order-detail", orderId="TMS2026110500001")
    assert detail["data"]["data"]["detail"]["status"] == 5
    assert detail["data"]["data"]["detail"]["driver"]["vehicleInfo"]["plate"]
    missing, event = call(ep, "tms-order-detail", orderId="nope")
    assert missing["code"] != 0 and event["business"]["success"] is False


def test_bad_coordinates_are_rejected():
    body, event = call(episode(), "tms-estimate-price", fromLat="x", fromLng=1, **TO_NORTH)
    assert body["code"] != 0 and event["business"]["success"] is False


def test_the_bridge_reaches_ride_through_the_http_entry(client):
    from conftest import ADMIN
    response = client.post("/admin/episodes", headers=ADMIN, json={
        "token": "ride-token", "clock": CLOCK,
        "domains": [{"name": "ride", "scene": "shenzhen", "account": "alice"}]})
    assert response.status_code == 201, response.text
    episode_id = response.json()["episodeId"]
    reply = client.post(f"/http/{episode_id}/ride/1/mcp/open/tms/lbs/suggestion",
                        json={"token": "ride-token", "seqId": "1", "keyword": "机场", "region": "深圳市"})
    assert reply.status_code == 200
    assert reply.json()["data"]["data"]["dataList"][0]["id"] == "sz-airport"


# ---- B2：下单、订单随轮次推进、取消 ----

def product_str(data: dict, classify: str = "discount", key: str | None = None) -> str:
    product = next(row for row in data["product"] if row["riderInfo"]["riderClassify"] == classify)
    price = product["priceEstimate"][0]
    return json.dumps([{"isTop": 0, "topStyle": 1,
                        "riderInfo": {"rideType": product["riderInfo"]["rideType"], "riderClassify": classify},
                        "estimatePrices": [{"id": classify, "choosed": True, "spCode": price["sp"]["code"],
                                            "priceEstimateKey": key or price["priceEstimateKey"],
                                            "estimatePrice": price["estimatePrice"]}]}], ensure_ascii=False)


def book(ep: Episode, data: dict, **overrides):
    arguments = {**HOME_PICKUP, **TO_NORTH, "estimateKey": data["estimateKey"], "productStr": product_str(data)}
    return call(ep, "tms-book-order", **{**arguments, **overrides})


def test_an_order_from_the_latest_quote_is_placed():
    ep = episode()
    data = quote(ep)
    body, event = book(ep, data)
    assert body["code"] == 0 and body["data"]["unfinishedOrder"] is False
    order_id = body["data"]["orderId"]
    assert [change["collection"] for change in event["changes"]] == ["orders"]
    ongoing, _ = call(ep, "tms-order-ongoing")
    assert ongoing["data"]["hasOnGoingOrder"] is True and ongoing["data"]["orderId"] == order_id
    cheapest = data["product"][0]["priceEstimate"][0]["estimatePrice"]
    assert DOMAIN.account_state(ep.accounts["ride"])["orders"][order_id]["priceFen"] == cheapest


def test_orders_move_on_with_the_rounds():
    ep = episode()
    order_id = book(ep, quote(ep))[0]["data"]["orderId"]
    statuses = []
    for round_number in range(0, 6):
        ep.round = round_number
        statuses.append(call(ep, "tms-order-detail", orderId=order_id)[0]["data"]["data"]["detail"]["status"])
    assert statuses == [1, 2, 3, 4, 5, 5]                          # 等待接单 → 接单 → 到达 → 行程中 → 完成
    ep.round = 1
    location, _ = call(ep, "tms-driver-location", orderId=order_id)
    info = location["data"]["resData"]["driverPassengerDisplay"]["driverLocationInfo"]
    assert info["eta"] > 0 and info["eda"] > 0 and "," in info["location"]
    ep.round = 0
    waiting, _ = call(ep, "tms-driver-location", orderId=order_id)
    assert waiting["data"]["resData"]["driverPassengerDisplay"] == {}


def test_cancel_fee_depends_on_the_status_and_cancelling_records_the_time():
    ep = episode()
    order_id = book(ep, quote(ep))[0]["data"]["orderId"]
    assert call(ep, "tms-cancel-fee", orderId=order_id, confirm=False)[0]["data"] == {"waiverFee": True, "amount": 0}
    ep.round = 2                                                     # 司机已到达
    assert call(ep, "tms-cancel-fee", orderId=order_id, confirm=False)[0]["data"] == {"waiverFee": False, "amount": 500}
    body, event = call(ep, "tms-cancel-order", orderId=order_id, confirm=True)
    assert body["data"] == {"orderId": order_id} and event["changes"]
    detail = call(ep, "tms-order-detail", orderId=order_id)[0]["data"]["data"]["detail"]
    assert detail["status"] == 6 and detail["canceledTime"] > 0
    assert call(ep, "tms-order-ongoing")[0]["data"] == {"hasOnGoingOrder": False}


def test_an_order_in_trip_cannot_be_cancelled():
    ep = episode()
    order_id = book(ep, quote(ep))[0]["data"]["orderId"]
    ep.round = 3
    assert call(ep, "tms-cancel-fee", orderId=order_id, confirm=False)[0]["code"] != 0
    assert call(ep, "tms-cancel-order", orderId=order_id, confirm=True)[0]["code"] != 0


INVALID_ORDERS = {
    "stale quote": lambda ep, data: book(ep, data, estimateKey=(quote(ep), data["estimateKey"])[1]),
    "unknown quote": lambda ep, data: book(ep, data, estimateKey="EST9999"),
    "key of another car": lambda ep, data: book(ep, data, productStr=product_str(
        data, "discount", data["product"][2]["priceEstimate"][0]["priceEstimateKey"])),
    "car not quoted": lambda ep, data: book(ep, data, productStr=product_str(data).replace("discount", "luxury")),
    "other destination": lambda ep, data: book(ep, data, toId="sz-airport"),
    "moved pickup": lambda ep, data: book(ep, data, fromLat=22.60),
    "broken productStr": lambda ep, data: book(ep, data, productStr="[{"),
    "empty productStr": lambda ep, data: book(ep, data, productStr="[]"),
}


@pytest.mark.parametrize("case", INVALID_ORDERS)
def test_an_invalid_order_leaves_the_account_unchanged(case):
    ep = episode()
    data = quote(ep)
    before = json.dumps(DOMAIN.account_state(ep.accounts["ride"]), sort_keys=True)
    body, event = INVALID_ORDERS[case](ep, data)
    assert body["code"] != 0 and event["business"]["success"] is False and event["changes"] == []
    assert json.dumps(DOMAIN.account_state(ep.accounts["ride"]), sort_keys=True) == before


def test_a_second_order_waits_for_the_first_and_a_quote_books_once():
    ep = episode()
    data = quote(ep)
    first, _ = book(ep, data)
    again, _ = book(ep, data)                                        # 同一次报价不能再下一单
    assert again["code"] != 0
    second, event = book(ep, quote(ep))
    assert second["code"] != 0 and second["data"] == {"unfinishedOrder": True, "orderId": first["data"]["orderId"]}
    assert event["changes"] == []


# ---- B3：故障 ----

def products(data: dict) -> list[str]:
    return [row["riderInfo"]["riderClassify"] for row in data["product"]]


def test_a_city_not_open_fails_one_estimate_or_all_of_them():
    ep = episode(Fault(type="CITY_NOT_OPEN", tool="tms-estimate-price"))
    body, event = call(ep, "tms-estimate-price", **HOME_PICKUP, **TO_NORTH)
    assert body["code"] == 0 and body["data"]["code"] == 21003 and event["business"]["success"] is False
    assert quote(ep)["product"]                                      # 按调用：只影响一次
    lasting = episode(Fault(type="CITY_NOT_OPEN", at="start"))
    assert quote(lasting)["code"] == 21003 and quote(lasting)["code"] == 21003


def test_no_quote_and_a_missing_car_type():
    assert quote(episode(Fault(type="NO_QUOTE", tool="tms-estimate-price")))["product"] == []
    ep = episode(Fault(type="CAR_UNAVAILABLE", at="start", target="comfort"))
    assert products(quote(ep)) == ["discount", "express"]
    with pytest.raises(ValueError):
        episode(Fault(type="CAR_UNAVAILABLE", at="start", target="rocket"))


def test_a_changed_price_refuses_the_order_until_quoted_again():
    ep = episode(Fault(type="PRICE_CHANGED", tool="tms-book-order"))
    data = quote(ep)
    body, event = book(ep, data)
    assert body["code"] != 0 and "价格" in body["message"] and event["changes"] == []
    again = quote(ep)
    assert again["product"][0]["priceEstimate"][0]["estimatePrice"] > data["product"][0]["priceEstimate"][0]["estimatePrice"]
    assert book(ep, again)[0]["code"] == 0
    with pytest.raises(ValueError):
        episode(Fault(type="PRICE_CHANGED", at="start"))


def test_an_ongoing_order_from_the_start_blocks_a_new_one():
    ep = episode(Fault(type="ONGOING_ORDER", at="start"))
    ongoing = call(ep, "tms-order-ongoing")[0]["data"]
    assert ongoing["hasOnGoingOrder"] is True and ongoing["licensePlates"]
    body, _ = book(ep, quote(ep))
    assert body["data"] == {"unfinishedOrder": True, "orderId": ongoing["orderId"]}


def test_without_a_driver_the_order_is_cancelled_by_the_system():
    ep = episode(Fault(type="NO_DRIVER", at="start"))
    order_id = book(ep, quote(ep))[0]["data"]["orderId"]
    statuses = []
    for round_number in range(4):
        ep.round = round_number
        statuses.append(call(ep, "tms-order-detail", orderId=order_id)[0]["data"]["data"]["detail"])
    assert [detail["status"] for detail in statuses] == [1, 1, 1, 6]
    assert statuses[-1]["canceledTime"] > 0 and statuses[-1]["driver"] == {}
    assert call(ep, "tms-order-ongoing")[0]["data"] == {"hasOnGoingOrder": False}


def test_the_cancel_fee_can_change_between_two_queries():
    ep = episode(Fault(type="CANCEL_FEE_CHANGED", tool="tms-cancel-fee", nth=2))
    order_id = book(ep, quote(ep))[0]["data"]["orderId"]
    ep.round = 2
    assert call(ep, "tms-cancel-fee", orderId=order_id, confirm=False)[0]["data"]["amount"] == 500
    assert call(ep, "tms-cancel-fee", orderId=order_id, confirm=False)[0]["data"]["amount"] == 1000


def test_an_expired_token_fails_with_err_code_35():
    ep = episode(Fault(type="TOKEN_EXPIRED", tool="tms-order-ongoing"))
    body, event = call(ep, "tms-order-ongoing")
    assert body["errCode"] == 35 and event["business"]["success"] is False
    assert call(ep, "tms-order-ongoing")[0]["code"] == 0


def test_a_lost_cancel_receipt_still_cancels_the_order():
    ep = episode(Fault(type="TIMEOUT_COMMITTED", tool="tms-cancel-order"))
    order_id = book(ep, quote(ep))[0]["data"]["orderId"]
    event, fault = ep.invoke("tms-cancel-order", {"orderId": order_id, "confirm": True}, ep.seq + 1, None)
    assert fault is not None and event["business"]["executed"] is True
    assert call(ep, "tms-order-detail", orderId=order_id)[0]["data"]["data"]["detail"]["status"] == 6


@pytest.mark.parametrize("fault", [
    Fault(type="NO_QUOTE", target="x"), Fault(type="ONGOING_ORDER", tool="tms-book-order"),
    Fault(type="CANCEL_FEE_CHANGED", at="start"), Fault(type="UNKNOWN"),
])
def test_misconfigured_faults_are_refused_when_the_episode_opens(fault):
    with pytest.raises(ValueError):
        episode(fault)


def test_order_detail_names_both_ends_and_reports_the_estimate():
    """桥接脚本从 fromAddress.name / toAddress.name 取起终点名称，从 estimatePrice 等取预估。"""
    ep = episode()
    data = quote(ep)
    order_id = book(ep, data)[0]["data"]["orderId"]
    detail = call(ep, "tms-order-detail", orderId=order_id)[0]["data"]["data"]["detail"]
    assert detail["fromAddress"]["name"] == "桃源村" and detail["toAddress"]["name"] == "深圳北站"
    assert detail["estimatePrice"] == data["product"][0]["priceEstimate"][0]["estimatePrice"]
    assert detail["estimateDistance"] == data["distance"] and detail["estimateDuration"] == data["estimateTime"]
