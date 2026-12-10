"""Streamable HTTP MCP and the episode management API."""

from __future__ import annotations

import argparse
import json
import logging
import os
import re
from contextlib import asynccontextmanager
from pathlib import Path
from secrets import compare_digest
from time import monotonic_ns

import anyio
import mcp.types as types
import uvicorn
from mcp.server.lowlevel import Server
from mcp.server.streamable_http_manager import StreamableHTTPSessionManager
from mcp.server.transport_security import TransportSecuritySettings
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from starlette.applications import Starlette
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import Headers
from starlette.requests import Request
from starlette.responses import JSONResponse, Response, StreamingResponse
from starlette.routing import Mount, Route

from sandbox.config import load_local_env
from sandbox.domains.mcd import McDelivery
from sandbox.domains.ride import Ride
from sandbox.domains.weibo import Weibo
from sandbox.episodes import (Domain, DomainConfig, EpisodeConflict, EpisodeStore, Fault, HTTP_FAULTS,
                              speaks_http)

log = logging.getLogger(__name__)


class OpenDomain(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(pattern=r"^[a-z0-9_-]{1,32}$")
    scene: str = Field(default="lunch", min_length=1, max_length=64)
    account: str | None = Field(default=None, pattern=r"^[a-z0-9_-]{1,32}$")
    worldInline: dict | None = None
    accountInline: dict | None = None


class OpenEpisode(BaseModel):
    model_config = ConfigDict(extra="forbid")

    token: str = Field(pattern=r"^[\x21-\x7e]+$", max_length=512)
    episodeId: str | None = Field(default=None, pattern=r"^[0-9a-f]{32}$")
    domain: str = "mcd"
    scene: str = "lunch"
    account: str = Field(default="alice", pattern=r"^[a-z0-9_-]{1,32}$")
    seed: int = 0
    clock: str | None = None
    faults: list[Fault] = Field(default_factory=list)
    domains: list[OpenDomain] | None = None


class SetRound(BaseModel):
    round: int = Field(ge=0)
    generation: int | None = Field(default=None, ge=1)


def bearer(headers: Headers) -> str:
    scheme, _, value = headers.get("authorization", "").partition(" ")
    return value.strip() if scheme.lower() == "bearer" else ""


def call_tool_result(business: dict, fault: Fault | None = None, *, include_structured: bool = False
                     ) -> types.CallToolResult:
    """把领域结果映射到 MCP；文本与 structuredContent 共用同一份业务结果。"""
    text = business.get("text", "Tool execution interrupted") if fault is None else "Injected transport fault"
    structured = (business.get("result") if include_structured and fault is None
                  and isinstance(business.get("result"), dict) else None)
    return types.CallToolResult(
        content=[types.TextContent(type="text", text=text)],
        structuredContent=structured,
        # Business errors are represented by the provider's JSON envelope.
        isError=fault is not None or "error" in business,
    )


def create_app(*, admin_token: str | None = None, domains: list[Domain] | None = None,
               archive_dir: Path | None = None) -> Starlette:
    admin_token = admin_token if admin_token is not None else os.environ.get("SANDBOX_ADMIN_TOKEN", "")
    if not admin_token or not admin_token.isascii() or any(not 33 <= ord(char) <= 126 for char in admin_token):
        raise ValueError("set SANDBOX_ADMIN_TOKEN to a nonempty ASCII bearer token")
    registry = {domain.name: domain for domain in (domains if domains is not None else [McDelivery(), Weibo(), Ride()])}
    store = EpisodeStore(archive_dir)
    server = Server("sandbox")

    @server.list_tools()
    async def tools() -> list[types.Tool]:
        scope = server.request_context.request.scope
        episode = scope["sandbox.episode"]
        name = scope.get("sandbox.domain")
        domains = [episode.domains[name]] if name is not None else list(episode.domains.values())
        # HTTP 领域只走 /http 入口，它的工具不出现在 MCP 的工具列表里
        entries = [tool for domain in domains if not speaks_http(domain)
                   for tool in episode.tools_by_domain[domain.name]]
        return [types.Tool.model_validate(tool) for tool in entries]

    @server.call_tool(validate_input=False)
    async def call(name: str, arguments: dict) -> types.CallToolResult:
        context = server.request_context
        scope = context.request.scope
        episode = scope["sandbox.episode"]
        endpoint = scope.get("sandbox.domain")
        owner = episode.tool_domains.get(name)
        if (endpoint is not None and owner != endpoint) or (owner is not None and speaks_http(episode.domains[owner])):
            return types.CallToolResult(content=[types.TextContent(
                type="text", text="Tool is not available on this endpoint",
            )], isError=True)
        meta = context.meta.model_dump(by_alias=True, exclude_none=True) if context.meta is not None else None
        if meta and (meta.get("runId", episode.episode_id) != episode.episode_id
                     or meta.get("generation", episode.generation) != episode.generation):
            return types.CallToolResult(content=[types.TextContent(
                type="text", text="Request metadata does not match the active episode",
            )], isError=True)
        event, fault = episode.invoke(name, arguments, context.request_id, meta,
                                      admitted_at=scope["sandbox.admitted_at"])
        scope["sandbox.call"] = event
        if fault is not None:
            scope["sandbox.fault"] = fault
        return call_tool_result(event["business"], fault, include_structured=event.get("domain") == "mcd")

    manager = StreamableHTTPSessionManager(
        app=server,
        json_response=True,
        stateless=True,
        security_settings=TransportSecuritySettings(
            allowed_hosts=["127.0.0.1:*", "localhost:*", "[::1]:*", "127.0.0.1", "localhost", "[::1]"],
            allowed_origins=["http://127.0.0.1:*", "http://localhost:*", "http://[::1]:*"],
        ),
    )

    async def mcp_endpoint(scope, receive, send):
        if scope["type"] != "http":
            return
        path = scope["path"].rstrip("/")
        scoped = re.fullmatch(r"/mcp/([0-9a-f]{32})/([1-9][0-9]{0,9})", path)
        domain_scoped = re.fullmatch(r"/mcp/([0-9a-f]{32})/([a-z][a-z0-9_-]{0,31})/([1-9][0-9]{0,9})", path)
        if path not in ("", "/mcp") and not scoped and not domain_scoped:
            await JSONResponse({"error": "not found"}, status_code=404)(scope, receive, send)
            return
        if domain_scoped:
            episode_id_path, domain_name, generation = domain_scoped[1], domain_scoped[2], int(domain_scoped[3])
        elif scoped:
            episode_id_path, domain_name, generation = scoped[1], None, int(scoped[2])
        else:
            episode_id_path, domain_name, generation = None, None, None
        scope["sandbox.domain"] = domain_name
        token = bearer(Headers(scope=scope))
        scope["sandbox.admitted_at"] = monotonic_ns()
        admitted = scope["method"] == "POST"
        episode_scope = (episode_id_path, generation) if episode_id_path else None
        episode = store.admit(token, episode_scope) if admitted else store.bound(token)
        if episode is None or (not admitted and (episode_scope or (episode.episode_id, 1))
                               != (episode.episode_id, episode.generation)):
            await JSONResponse({"error": "no active episode for bearer token"}, status_code=401)(
                scope, receive, send,
            )
            return
        if domain_name is not None and domain_name not in episode.domains:
            await JSONResponse({"error": "unknown domain"}, status_code=404)(scope, receive, send)
            return
        scope["sandbox.episode"] = episode

        status, emitted = None, False
        parts = []
        substituted = False
        disconnected = False

        async def receive_observed():
            nonlocal disconnected
            message = await receive()
            disconnected |= message["type"] == "http.disconnect"
            return message

        async def send_observed(message):
            nonlocal status, emitted
            if scope.get("sandbox.call") is not None:
                # The SDK has consumed the POST body. Check for an already queued
                # disconnect before submitting response bytes to the ASGI server.
                with anyio.CancelScope() as poll:
                    poll.cancel()
                    await receive_observed()
                if disconnected:
                    return
            await send(message)
            if message["type"] == "http.response.start":
                status = message["status"]
            elif message["type"] == "http.response.body":
                parts.append(message.get("body", b""))
                emitted = not message.get("more_body", False) and not disconnected
                event = scope.get("sandbox.call")
                if emitted and event is not None:
                    episode.finish(event, status, b"".join(parts).decode("utf-8"), "emitted")

        async def send_with_fault(message):
            nonlocal substituted
            fault = scope.get("sandbox.fault")
            if fault is None:
                await send_observed(message)
            elif not substituted and message["type"] == "http.response.start":
                substituted = True
                await anyio.sleep(fault.delaySeconds)
                status_code = HTTP_FAULTS[fault.type]
                if fault.mode == "rpc-error":
                    response = JSONResponse({
                        "jsonrpc": "2.0",
                        "id": scope["sandbox.call"]["request"]["rpcId"],
                        "error": {"code": -32603, "message": f"Sandbox transport failure ({status_code})"},
                    })
                else:
                    response = Response(status_code=status_code)
                await response(scope, receive_observed, send_observed)

        try:
            await manager.handle_request(scope, receive_observed, send_with_fault)
        finally:
            event = scope.get("sandbox.call")
            with episode.lock:
                if event is not None and not emitted:
                    state = "disconnected" if disconnected else "incomplete"
                    episode.finish(event, status, b"".join(parts).decode("utf-8") if parts else None, state)
                if admitted:
                    episode.in_flight -= 1

    async def http_endpoint(request: Request) -> Response:
        """HTTP 领域的入口：POST /http/{局号}/{领域}/{代次}/{接口路径}。

        与 MCP 入口共用局、令牌、故障和调用记录：领域把路径和请求体翻译成一次工具调用，
        之后和 MCP 一样经过 Episode.invoke()；业务结果原样作为响应体返回。
        """
        params = request.path_params
        episode_id, name, generation = params["episode_id"], params["domain"], params["generation"]
        domain = registry.get(name)
        if not re.fullmatch(r"[0-9a-f]{32}", episode_id) or domain is None or not speaks_http(domain):
            return JSONResponse({"error": "not found"}, status_code=404)
        try:
            body = json.loads(await request.body() or b"{}")
        except ValueError:
            return JSONResponse({"error": "invalid json"}, status_code=400)
        call = domain.http_call("/" + params["path"], body) if isinstance(body, dict) else None
        if call is None:
            return JSONResponse({"error": "not found"}, status_code=404)
        admitted_at = monotonic_ns()
        episode = store.admit(call.token, (episode_id, generation))
        if episode is None:
            return JSONResponse({"error": "no active episode for token"}, status_code=401)
        try:
            if name not in episode.domains or episode.tool_domains.get(call.tool) != name:
                return JSONResponse({"error": "unknown domain or tool"}, status_code=404)
            try:
                event, fault = episode.invoke(call.tool, call.arguments, body.get("seqId"), None,
                                              admitted_at=admitted_at)
            except EpisodeConflict as error:
                return JSONResponse({"error": str(error)}, status_code=409)
            if fault is not None:
                await anyio.sleep(fault.delaySeconds)
                status, text = HTTP_FAULTS[fault.type], None
            else:
                text = event["business"].get("text")
                status = 200 if text is not None else 500
            if await request.is_disconnected():          # 客户端已超时断开：记下来，不再回包
                episode.finish(event, status, text, "disconnected")
                return Response(status_code=status)
            episode.finish(event, status, text, "emitted")
            if text is None:
                return Response(status_code=status)
            return Response(text, status_code=status, media_type="application/json")
        finally:
            with episode.lock:
                episode.in_flight -= 1

    def admin_authenticated(request: Request) -> bool:
        return compare_digest(bearer(request.headers).encode(), admin_token.encode())

    async def catalog(request: Request) -> Response:
        if not admin_authenticated(request):
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        return JSONResponse({"domains": {name: domain.worlds() for name, domain in registry.items()}})

    async def open_episode(request: Request) -> Response:
        if not admin_authenticated(request):
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        if request.method == "GET":
            return JSONResponse({"episodes": store.list()})
        try:
            config = OpenEpisode.model_validate_json(await request.body())
            entries = config.domains
            if not entries:
                account = config.account
                default_account = getattr(registry.get(config.domain), "default_account_for", None)
                if "account" not in config.model_fields_set and default_account is not None:
                    account = default_account(config.scene)
                entries = [OpenDomain(name=config.domain, scene=config.scene, account=account)]
            configs = []
            for entry in entries:
                domain = registry.get(entry.name)
                if domain is None:
                    raise ValueError(f"unknown domain: {entry.name}")
                if entry.worldInline is None and entry.scene not in domain.worlds():
                    raise ValueError(f"unknown world: {entry.name}/{entry.scene}")
                if entry.accountInline is None and entry.account is not None and entry.account not in domain.accounts():
                    raise ValueError(f"unknown account: {entry.account}")
                configs.append(DomainConfig(domain=domain, scene=entry.scene, account=entry.account,
                                            world_inline=entry.worldInline,
                                            account_inline=entry.accountInline))
            if compare_digest(config.token, admin_token):
                raise ValueError("episode and admin tokens must differ")
            episode_id, created = store.create(config.token, configs, config.seed, config.faults,
                                               config.episodeId, config.clock)
        except ValidationError as error:
            return JSONResponse({"errors": error.errors(include_input=False, include_context=False)}, status_code=400)
        except ValueError as error:
            return JSONResponse({"error": str(error)}, status_code=400)
        except EpisodeConflict as error:
            return JSONResponse({"error": str(error)}, status_code=409)
        except OSError:
            log.exception("Could not read or persist the episode identity")
            return JSONResponse({"error": "could not open episode"}, status_code=503)
        return JSONResponse({"episodeId": episode_id, "runId": episode_id}, status_code=201 if created else 200)

    async def episode_action(request: Request) -> Response:
        if not admin_authenticated(request):
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        episode_id = request.path_params["episode_id"]
        action = request.path_params.get("action")
        generation = request.query_params.get("generation")
        if generation is not None:
            if not re.fullmatch(r"[1-9][0-9]{0,9}", generation):
                return JSONResponse({"error": "invalid episode generation"}, status_code=400)
            generation = int(generation)
        if request.method == "DELETE":
            try:
                if await run_in_threadpool(store.delete, episode_id, generation):
                    return Response(status_code=204)
            except EpisodeConflict as error:
                return JSONResponse({"error": str(error)}, status_code=409)
            except OSError:
                log.exception("Could not delete episode %s", episode_id)
                return JSONResponse({"error": "episode archive unavailable"}, status_code=503)
            return JSONResponse({"error": "episode not found"}, status_code=404)
        episode = store.get(episode_id)
        if episode is None:
            try:
                archived = await run_in_threadpool(store.archived, episode_id)
            except OSError:
                log.exception("Could not access episode archive %s", episode_id)
                return JSONResponse({"error": "episode archive unavailable"}, status_code=503)
            if archived is None:
                return JSONResponse({"error": "episode not found"}, status_code=404)
            if generation is not None and generation != archived["generation"]:
                return JSONResponse({"error": "episode generation changed"}, status_code=409)
            if (action, request.method) in {("snapshot", "GET"), ("close", "POST")}:
                return JSONResponse(archived)
            if action == "events" and request.method == "GET":
                return event_stream(archived["calls"])
            if action in {"reset", "round"} and request.method == "POST":
                return JSONResponse({"error": "episode is closed"}, status_code=409)
            return JSONResponse({"error": "unknown episode action"}, status_code=404)
        try:
            if request.method == "GET":
                if action == "snapshot":
                    return JSONResponse(episode.snapshot(generation))
                if action == "events":
                    return event_stream(episode.events(generation))
            if request.method == "POST":
                if action == "close":
                    try:
                        snapshot = await run_in_threadpool(store.close, episode, generation)
                    except OSError:
                        log.exception("Could not archive episode %s", episode_id)
                        return JSONResponse({"error": "could not archive episode"}, status_code=503)
                    return JSONResponse(snapshot)
                if action == "reset":
                    with episode.lock:
                        episode.reset(generation)
                        snapshot = episode.snapshot()
                    return JSONResponse(snapshot)
                if action == "round":
                    value = SetRound.model_validate_json(await request.body())
                    if generation is not None and value.generation is not None and generation != value.generation:
                        return JSONResponse({"error": "conflicting episode generations"}, status_code=400)
                    with episode.lock:
                        episode.require_generation(value.generation if value.generation is not None else generation)
                        if episode.closed:
                            raise EpisodeConflict("episode is closed")
                        episode.ensure_idle()
                        episode.round = value.round
                    return JSONResponse({"round": value.round})
        except EpisodeConflict as error:
            return JSONResponse({"error": str(error)}, status_code=409)
        except ValidationError:
            return JSONResponse({"error": "round must be a nonnegative integer"}, status_code=400)
        return JSONResponse({"error": "unknown episode action"}, status_code=404)

    def event_stream(events: list[dict]) -> StreamingResponse:
        lines = (json.dumps(event, ensure_ascii=False) + "\n" for event in events)
        return StreamingResponse(lines, media_type="application/x-ndjson")

    @asynccontextmanager
    async def lifespan(app):
        async with manager.run():
            yield

    return Starlette(
        routes=[
            Route("/admin/catalog", catalog),
            Route("/admin/episodes", open_episode, methods=["GET", "POST"]),
            Route("/admin/episodes/{episode_id}", episode_action, methods=["DELETE"]),
            Route("/admin/episodes/{episode_id}/{action}", episode_action, methods=["GET", "POST"]),
            Route("/http/{episode_id}/{domain}/{generation:int}/{path:path}", http_endpoint, methods=["POST"]),
            Mount("/", app=mcp_endpoint),
        ],
        lifespan=lifespan,
    )


def main() -> None:
    parser = argparse.ArgumentParser(description="Run the sandbox on loopback")
    parser.add_argument("--port", type=int, default=8100)
    parser.add_argument("--archive-dir", type=Path, help="store closed episode snapshots on disk")
    args = parser.parse_args()
    load_local_env()
    uvicorn.run(create_app(archive_dir=args.archive_dir), host="127.0.0.1", port=args.port)


if __name__ == "__main__":
    main()
