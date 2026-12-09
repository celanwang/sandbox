"""HTTP 入口：按服务自己的 HTTP 接口被调用的领域，与 MCP 共用局、令牌、故障和调用记录。"""
import json

import pytest
from starlette.testclient import TestClient

from sandbox.domains.mcd import McDelivery
from sandbox.episodes import HttpCall, Outcome
from sandbox.server import create_app

ADMIN = {"Authorization": "Bearer http-admin"}
TOKEN = "http-token"


class EchoHttp:
    """测试用的 HTTP 领域：路径 /say 对应工具 echohttp-say，令牌放在请求体的 token 字段。"""

    name = "echohttp"
    tools = [{"name": "echohttp-say", "description": "回显文本",
              "inputSchema": {"type": "object", "properties": {"text": {"type": "string"}}}}]
    business_faults = frozenset()

    def worlds(self):
        return ["default"]

    def accounts(self):
        return ["guest"]

    def load_world(self, world_id, seed):
        return {}

    def load_account(self, account_id, world, seed):
        return {"accountId": account_id or "guest", "spoken": []}

    def world_window(self, world):
        return None

    def world_state(self, world):
        return {}

    def account_state(self, account):
        return {"spoken": {str(index): {"text": text} for index, text in enumerate(account["spoken"])}}

    def state(self, world, account):
        return self.account_state(account)

    def fault(self, world, account, fault):
        raise ValueError(f"unknown fault: {fault.type}")

    def call(self, episode, tool, arguments):
        episode.account["spoken"].append(str(arguments.get("text", "")))
        body = {"code": 0, "data": {"echo": arguments.get("text"), "count": len(episode.account["spoken"])}}
        return Outcome(True, body, json.dumps(body, ensure_ascii=False))

    def http_call(self, path, body):
        if path != "/say":
            return None
        return HttpCall("echohttp-say", {"text": body.get("text", "")}, str(body.get("token", "")))


@pytest.fixture
def client():
    with TestClient(create_app(admin_token="http-admin", domains=[McDelivery(), EchoHttp()]),
                    base_url="http://localhost") as http:
        yield http


def open_episode(client, *, domains=("echohttp",), faults=()):
    scenes = {"echohttp": {"name": "echohttp", "scene": "default", "account": "guest"},
              "mcd": {"name": "mcd", "scene": "lunch", "account": "alice"}}
    return client.post("/admin/episodes", headers=ADMIN, json={
        "token": TOKEN, "clock": "2026-11-10 12:00:00",
        "domains": [scenes[name] for name in domains], "faults": list(faults),
    })


def started(client, **kwargs):
    response = open_episode(client, **kwargs)
    assert response.status_code == 201, response.text
    return response.json()["episodeId"]


def say(client, episode_id, text="hi", *, token=TOKEN, path="say", domain="echohttp", generation=1):
    return client.post(f"/http/{episode_id}/{domain}/{generation}/{path}",
                       json={"token": token, "seqId": f"seq-{text}", "text": text})


def snapshot(client, episode_id):
    return client.get(f"/admin/episodes/{episode_id}/snapshot", headers=ADMIN).raise_for_status().json()


def mcp(client, episode_id, method, params):
    return client.post(f"/mcp/{episode_id}/1", headers={
        "Authorization": f"Bearer {TOKEN}", "Accept": "application/json, text/event-stream",
    }, json={"jsonrpc": "2.0", "id": 7, "method": method, "params": params}).json()["result"]


def test_a_request_is_invoked_recorded_and_answered(client):
    episode_id = started(client)
    response = say(client, episode_id, "hi")
    assert response.status_code == 200
    assert response.json() == {"code": 0, "data": {"echo": "hi", "count": 1}}
    [call] = snapshot(client, episode_id)["calls"]
    assert call["domain"] == "echohttp" and call["request"]["tool"] == "echohttp-say"
    assert call["request"]["arguments"] == {"text": "hi"} and call["request"]["rpcId"] == "seq-hi"
    assert call["transport"]["httpStatus"] == 200 and call["transport"]["state"] == "emitted"


def test_requests_that_do_not_reach_an_episode_are_refused(client):
    episode_id = started(client)
    assert say(client, episode_id, token="wrong").status_code == 401
    assert say(client, episode_id, generation=2).status_code == 401
    assert say(client, episode_id, path="unknown").status_code == 404
    assert say(client, episode_id, domain="mcd").status_code == 404           # MCP 领域没有 HTTP 入口
    assert say(client, "0" * 32).status_code == 401
    bad = client.post(f"/http/{episode_id}/echohttp/1/say", content=b"not json")
    assert bad.status_code == 400
    assert snapshot(client, episode_id)["calls"] == []


def test_a_registered_domain_outside_the_episode_is_not_found(client):
    episode_id = started(client, domains=("mcd",))
    assert say(client, episode_id).status_code == 404
    assert snapshot(client, episode_id)["calls"] == []


@pytest.mark.parametrize("fault_type, status, committed", [
    ("TIMEOUT_COMMITTED", 504, True),
    ("TIMEOUT_NOT_COMMITTED", 504, False),
    ("CONNECTION_FAIL", 502, False),
])
def test_transport_faults_answer_with_their_status(client, fault_type, status, committed):
    episode_id = started(client, faults=[{"type": fault_type, "tool": "echohttp-say"}])
    assert say(client, episode_id, "first").status_code == status
    second = say(client, episode_id, "second")
    assert second.status_code == 200
    assert second.json()["data"]["count"] == (2 if committed else 1)        # 第一次的业务是否已经生效
    first = snapshot(client, episode_id)["calls"][0]
    assert first["transport"]["httpStatus"] == status


def test_rpc_error_faults_are_refused_for_http_domains(client):
    response = open_episode(client, faults=[{"type": "CONNECTION_FAIL", "tool": "echohttp-say",
                                             "mode": "rpc-error"}])
    assert response.status_code >= 400
    response = open_episode(client, domains=("mcd", "echohttp"),
                            faults=[{"type": "CONNECTION_FAIL", "mode": "rpc-error"}])
    assert response.status_code >= 400


def test_http_domains_stay_off_the_mcp_endpoint(client):
    episode_id = started(client, domains=("mcd", "echohttp"))
    names = {tool["name"] for tool in mcp(client, episode_id, "tools/list", {})["tools"]}
    assert "echohttp-say" not in names and "create-order" in names
    refused = mcp(client, episode_id, "tools/call", {"name": "echohttp-say", "arguments": {"text": "x"}})
    assert refused["isError"] is True and "not available" in refused["content"][0]["text"]


def test_mcp_and_http_share_one_episode(client):
    episode_id = started(client, domains=("mcd", "echohttp"))
    assert mcp(client, episode_id, "tools/call", {"name": "now-time-info", "arguments": {}})["isError"] is False
    assert say(client, episode_id, "hi").status_code == 200
    snap = snapshot(client, episode_id)
    assert [call["domain"] for call in snap["calls"]] == ["mcd", "echohttp"]
    assert snap["account"]["final"]["echohttp"]["spoken"] == {"0": {"text": "hi"}}
