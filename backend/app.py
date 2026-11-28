"""MC Virtual Player — Python FastAPI Orchestrator, MCP Gateway & Control UI Server."""
from __future__ import annotations

import asyncio
import json
import sys
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

BACKEND_DIR = Path(__file__).resolve().parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles

import mc_scanner
import mod_inspector
import skin_manager
from bot_manager import bot_manager
from config_store import PROJECT_ROOT, config_store
from delegation_manager import delegation_manager
from mcp_gateway import handle_bot_mcp_request, handle_fleet_mcp_request, handle_scoped_delegate_mcp_request, sse_broker
from ms_auth import account_store
from self_iteration import self_iteration_engine

WEB_DIR = PROJECT_ROOT / "web"


@asynccontextmanager
async def lifespan(_app: FastAPI):
    await bot_manager.start_background_poller()
    yield
    bot_manager.stop_all()


app = FastAPI(title="MC Virtual Player", version="0.1.0", lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)


# === Global Config & MC Directory Scanner ===
@app.get("/api/config")
async def get_config() -> dict[str, Any]:
    cfg = config_store.get_all()
    scan = mc_scanner.resolve_mc_paths(cfg.get("mc_game_dir", ""))
    mods = mc_scanner.scan_mods_directory(scan.get("mods_dir"))
    saves = mc_scanner.list_saves(scan.get("saves_dir"))
    return {
        "ok": True,
        "config": cfg,
        "mcInfo": scan,
        "installedMods": mods,
        "saves": saves,
        "paths": {
            "pythonExe": sys.executable,
            "stdioBridgeScript": str((BACKEND_DIR / "mcp_stdio_bridge.py").resolve()),
        },
    }


@app.post("/api/config")
async def update_config(request: Request) -> dict[str, Any]:
    body = await request.json()
    updated = config_store.update_global(body)
    # Propagate global_mode to running bots if requested
    if body.get("applyModeToAllBots") and "global_mode" in body:
        new_mode = body["global_mode"]
        for b in config_store.list_bots():
            rt = bot_manager.get_runtime(b["id"])
            await rt.adapter.call_tool("set_mode", {"mode": new_mode})
    scan = mc_scanner.resolve_mc_paths(updated.get("mc_game_dir", ""))
    mods = mc_scanner.scan_mods_directory(scan.get("mods_dir"))
    saves = mc_scanner.list_saves(scan.get("saves_dir"))
    return {
        "ok": True,
        "config": updated,
        "mcInfo": scan,
        "installedMods": mods,
        "saves": saves,
    }


@app.post("/api/scan-dir")
async def scan_dir(request: Request) -> dict[str, Any]:
    body = await request.json()
    raw_dir = str(body.get("path", "")).strip()
    scan = mc_scanner.resolve_mc_paths(raw_dir)
    mods = mc_scanner.scan_mods_directory(scan.get("mods_dir"))
    saves = mc_scanner.list_saves(scan.get("saves_dir"))
    return {"ok": True, "mcInfo": scan, "installedMods": mods, "saves": saves}


# === Deep Mod JAR, Resource, Bytecode Search & Java Decompilation API ===
@app.post("/api/mods/inspect")
async def api_inspect_mod_jar(request: Request) -> dict[str, Any]:
    body = await request.json()
    return mod_inspector.inspect_mod_jar(
        str(body.get("modId", "")),
        bot_id=body.get("botId"),
        include_classes=bool(body.get("includeClasses", True)),
        class_filter=str(body.get("classFilter", "")),
        limit=int(body.get("limit", 120)),
    )


@app.post("/api/mods/resource")
async def api_read_mod_resource(request: Request) -> dict[str, Any]:
    body = await request.json()
    return mod_inspector.read_mod_resource(
        str(body.get("modId", "")),
        str(body.get("resourcePath", "")),
        bot_id=body.get("botId"),
        query=str(body.get("query", "")),
        max_chars=int(body.get("maxChars", 16000)),
    )


@app.post("/api/mods/search-classes")
async def api_search_mod_classes(request: Request) -> dict[str, Any]:
    body = await request.json()
    return mod_inspector.search_mod_classes(
        str(body.get("query", "")),
        mod_id=str(body.get("modId", "")),
        bot_id=body.get("botId"),
        search_content=bool(body.get("searchContent", True)),
        include_inner=bool(body.get("includeInner", False)),
        limit=int(body.get("limit", 40)),
    )


@app.post("/api/mods/decompile")
async def api_decompile_mod_class(request: Request) -> dict[str, Any]:
    body = await request.json()
    return await mod_inspector.decompile_mod_class(
        str(body.get("className", "")),
        mod_id=str(body.get("modId", "")),
        bot_id=body.get("botId"),
        method_filter=str(body.get("methodFilter", "")),
        prefer_source=bool(body.get("preferSource", True)),
        use_javap=bool(body.get("useJavap", False)),
        max_chars=int(body.get("maxChars", 24000)),
    )


@app.post("/api/mods/explain")
async def api_explain_mod_feature(request: Request) -> dict[str, Any]:
    body = await request.json()
    return await mod_inspector.explain_mod_feature(
        str(body.get("query", "")),
        mod_id=str(body.get("modId", "")),
        bot_id=body.get("botId"),
        decompile_top_classes=bool(body.get("decompileTopClasses", True)),
        decompile_limit=int(body.get("decompileLimit", 2)),
        max_source_chars=int(body.get("maxSourceChars", 10000)),
    )


# === Bot Fleet CRUD & Multi-Open Lifecycle ===
@app.get("/api/bots")
async def list_bots() -> dict[str, Any]:
    port = int(config_store.get_all().get("server_port", 3800))
    bots = bot_manager.snapshot_bots(port)
    for b in bots:
        lease = delegation_manager.get_lease(b["id"])
        b["delegation"] = lease.snapshot(port, log_limit=10) if lease and lease.active else None
    return {"ok": True, "bots": bots}


@app.post("/api/bots")
async def create_or_update_bot(request: Request) -> dict[str, Any]:
    body = await request.json()
    bot_id = str(body.get("id") or "").strip()
    if not bot_id:
        existing = config_store.list_bots()
        idx = len(existing) + 1
        while config_store.get_bot(f"bot-{idx}") is not None:
            idx += 1
        bot_id = f"bot-{idx}"
    saved = config_store.upsert_bot(bot_id, body)
    return {"ok": True, "bot": saved}


@app.put("/api/bots/{bot_id}")
async def update_bot(bot_id: str, request: Request) -> dict[str, Any]:
    body = await request.json()
    saved = config_store.upsert_bot(bot_id, body)
    # Leaving self_iterate automatically stops autonomous loop so lazy_mcp / human_copilot stays quiet
    if body.get("mode") in ("lazy_mcp", "human_copilot"):
        self_iteration_engine.stop(bot_id)
    # Sync live mode if running
    if any(k in body for k in ("mode", "human_policy", "human_yield_ms", "prevent_mouse_grab", "background_active")):
        rt = bot_manager.get_runtime(bot_id)
        if body.get("mode") == "lazy_mcp":
            rt.standby = True
        await rt.adapter.call_tool("set_mode", {
            "mode": saved["mode"],
            "humanPolicy": saved["human_policy"],
            "humanYieldMs": saved["human_yield_ms"],
            "preventMouseGrab": saved["prevent_mouse_grab"],
            "backgroundActive": saved["background_active"],
        })
    return {"ok": True, "bot": saved}


@app.delete("/api/bots/{bot_id}")
async def delete_bot(bot_id: str) -> dict[str, Any]:
    self_iteration_engine.stop(bot_id)
    bot_manager.stop_bot(bot_id)
    bot_manager._runtimes.pop(bot_id, None)
    deleted = config_store.delete_bot(bot_id)
    return {"ok": deleted, "botId": bot_id}


@app.post("/api/bots/{bot_id}/launch")
async def launch_bot(bot_id: str) -> dict[str, Any]:
    try:
        return bot_manager.launch_bot(bot_id)
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


@app.post("/api/bots/{bot_id}/stop")
async def stop_bot(bot_id: str) -> dict[str, Any]:
    self_iteration_engine.stop(bot_id)
    return bot_manager.stop_bot(bot_id)


@app.post("/api/fleet/launch-all")
async def launch_all() -> dict[str, Any]:
    return bot_manager.launch_all()


@app.post("/api/fleet/stop-all")
async def stop_all() -> dict[str, Any]:
    for b in config_store.list_bots():
        self_iteration_engine.stop(b["id"])
    return bot_manager.stop_all()


@app.post("/api/fleet/tile-windows")
async def tile_windows() -> dict[str, Any]:
    return bot_manager.tile_windows()


# === Per-Bot Tools, State, Logs, Groovy/Python Code Execution ===
@app.get("/api/bots/{bot_id}/tools")
async def get_bot_tools(bot_id: str) -> dict[str, Any]:
    rt = bot_manager.get_runtime(bot_id)
    return {"ok": True, "tools": await rt.adapter.list_tools()}


@app.post("/api/bots/{bot_id}/call/{tool_name}")
async def call_bot_tool(bot_id: str, tool_name: str, request: Request) -> dict[str, Any]:
    try:
        body = await request.json()
    except Exception:
        body = {}
    rt = bot_manager.get_runtime(bot_id)
    return await rt.adapter.call_tool(tool_name, body if isinstance(body, dict) else {})


@app.get("/api/bots/{bot_id}/logs")
async def get_bot_logs(bot_id: str, limit: int = 150) -> dict[str, Any]:
    rt = bot_manager.get_runtime(bot_id)
    return {"ok": True, "logs": rt.get_logs(limit)}


# === Self-Iteration Engine Endpoints ===
@app.get("/api/bots/{bot_id}/iteration")
async def get_iteration(bot_id: str) -> dict[str, Any]:
    return {"ok": True, "session": self_iteration_engine.get_session(bot_id).snapshot()}


@app.post("/api/bots/{bot_id}/iteration/start")
async def start_iteration(bot_id: str, request: Request) -> dict[str, Any]:
    try:
        body = await request.json()
    except Exception:
        body = {}
    return await self_iteration_engine.start(bot_id, body.get("goal"))


@app.post("/api/bots/{bot_id}/iteration/stop")
async def stop_iteration(bot_id: str) -> dict[str, Any]:
    return self_iteration_engine.stop(bot_id)


@app.post("/api/bots/{bot_id}/iteration/step")
async def step_iteration(bot_id: str) -> dict[str, Any]:
    return await self_iteration_engine.run_single_step(bot_id)


@app.post("/api/bots/{bot_id}/skills")
async def save_skill(bot_id: str, request: Request) -> dict[str, Any]:
    body = await request.json()
    sess = self_iteration_engine.get_session(bot_id)
    skill = sess.save_skill(
        str(body.get("name", "custom_skill")),
        str(body.get("language", "groovy")),
        str(body.get("description", "")),
        str(body.get("code", "")),
    )
    return {"ok": True, "skill": skill}


@app.delete("/api/bots/{bot_id}/skills/{skill_name}")
async def delete_skill(bot_id: str, skill_name: str) -> dict[str, Any]:
    sess = self_iteration_engine.get_session(bot_id)
    return {"ok": sess.delete_skill(skill_name)}


# === Microsoft Official Account Auth Endpoints ===
@app.get("/api/auth/accounts")
async def list_auth_accounts() -> dict[str, Any]:
    return {
        "ok": True,
        "accounts": account_store.list_public(),
        "officialLoginUrl": account_store.get_official_login_url(),
    }


@app.post("/api/auth/official/complete")
async def complete_official_auth(request: Request) -> dict[str, Any]:
    body = await request.json()
    return await account_store.complete_official_code_login(str(body.get("codeOrUrl", "")))


@app.post("/api/auth/device/start")
async def start_device_auth(request: Request) -> dict[str, Any]:
    body = await request.json()
    return await account_store.start_device_code(str(body.get("clientId", "")))


@app.post("/api/auth/device/poll")
async def poll_device_auth(request: Request) -> dict[str, Any]:
    body = await request.json()
    return await account_store.poll_device_code(str(body.get("flowId", "")))


@app.post("/api/auth/accounts/{account_id}/refresh")
async def refresh_auth_account(account_id: str) -> dict[str, Any]:
    return await account_store.refresh_account(account_id)


@app.delete("/api/auth/accounts/{account_id}")
async def delete_auth_account(account_id: str) -> dict[str, Any]:
    ok = account_store.delete_account(account_id)
    # Unbind bots referencing deleted account back to offline
    for b in config_store.list_bots():
        if b.get("account_id") == account_id:
            config_store.upsert_bot(b["id"], {"auth_type": "offline", "account_id": ""})
    return {"ok": ok}


# === Per-Bot Custom Skin & CustomSkinLoader Endpoints ===
@app.post("/api/bots/{bot_id}/skin/upload")
async def upload_bot_skin(bot_id: str, request: Request) -> dict[str, Any]:
    body = await request.json()
    try:
        return skin_manager.save_bot_skin_base64(
            bot_id,
            str(body.get("base64", "")),
            str(body.get("model", "classic")),
        )
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


@app.post("/api/bots/{bot_id}/skin/fetch-mojang")
async def fetch_mojang_skin(bot_id: str, request: Request) -> dict[str, Any]:
    body = await request.json()
    return await skin_manager.fetch_mojang_skin_for_bot(bot_id, str(body.get("username", "")))


@app.put("/api/bots/{bot_id}/skin/model")
async def update_bot_skin_model(bot_id: str, request: Request) -> dict[str, Any]:
    body = await request.json()
    patch: dict[str, Any] = {}
    if "model" in body:
        patch["skin_model"] = "slim" if str(body["model"]).lower() == "slim" else "classic"
    if "enabled" in body:
        patch["skin_enabled"] = bool(body["enabled"])
    saved = config_store.upsert_bot(bot_id, patch)
    return {"ok": True, "bot": saved}


@app.delete("/api/bots/{bot_id}/skin")
async def delete_bot_skin(bot_id: str) -> dict[str, Any]:
    return skin_manager.clear_bot_skin(bot_id)


@app.get("/api/bots/{bot_id}/skin.png")
async def get_bot_skin_png(bot_id: str) -> Response:
    p = skin_manager.skin_file_for_bot(bot_id)
    if not p.is_file():
        return Response(status_code=404)
    return FileResponse(p, media_type="image/png", headers={"Cache-Control": "no-cache"})


@app.get("/api/skins/by-user/{username}.json")
async def get_skin_meta_by_user(username: str) -> dict[str, Any]:
    found = skin_manager.resolve_skin_by_username(username)
    if not found:
        return {"ok": False}
    port = int(config_store.get_all().get("server_port", 3800))
    return {
        "ok": True,
        "username": found["username"],
        "model": found["model"],  # wide | slim
        "hash": found["hash"],
        "pngUrl": f"http://127.0.0.1:{port}/api/skins/by-user/{username}.png",
    }


@app.get("/api/skins/by-user/{username}.png")
async def get_skin_png_by_user(username: str) -> Response:
    found = skin_manager.resolve_skin_by_username(username)
    if not found:
        return Response(status_code=404)
    return FileResponse(found["path"], media_type="image/png", headers={"Cache-Control": "no-cache"})


@app.get("/api/skins/csl/{username}.json")
async def get_skin_csl(username: str) -> Response:
    """CustomSkinLoader standard JSON profile (cross-version / cross-loader compatible)."""
    found = skin_manager.resolve_skin_by_username(username)
    if not found:
        return Response(status_code=404)
    key = "slim" if found["model"] == "slim" else "default"
    return JSONResponse({"username": found["username"], "skins": {key: found["hash"]}})


@app.get("/api/skins/textures/{skin_hash}")
async def get_skin_texture_by_hash(skin_hash: str) -> Response:
    p = skin_manager.find_skin_by_hash(skin_hash)
    if not p:
        return Response(status_code=404)
    return FileResponse(p, media_type="image/png")


# === Sub-Agent / RL Delegation Proxy Endpoints ===
@app.get("/api/bots/{bot_id}/delegation")
async def get_bot_delegation(bot_id: str, includeClientLogs: bool = False, logLimit: int = 30) -> dict[str, Any]:
    return delegation_manager.get_status(bot_id, include_client_logs=includeClientLogs, log_limit=logLimit)


@app.post("/api/bots/{bot_id}/delegation/start")
async def start_bot_delegation(bot_id: str, request: Request) -> dict[str, Any]:
    body = await request.json()
    return await delegation_manager.delegate_control(
        bot_id,
        delegate_name=str(body.get("delegateName", "rl_agent")),
        delegate_type=str(body.get("delegateType", "mcp_token")),
        endpoint_url=str(body.get("endpointUrl", "")),
        python_code=str(body.get("pythonCode", "")),
        mode=body.get("mode"),
        step_interval_ms=int(body.get("stepIntervalMs", 250)),
        observe_entities=bool(body.get("observeEntities", True)),
        observe_screenshot=bool(body.get("observeScreenshot", False)),
        allowed_tools=body.get("allowedTools"),
        denied_tools=body.get("deniedTools"),
        params=body.get("params") if isinstance(body.get("params"), dict) else {},
        ttl_sec=int(body.get("ttlSec", 0)),
    )


@app.post("/api/bots/{bot_id}/delegation/command")
async def command_bot_delegation(bot_id: str, request: Request) -> dict[str, Any]:
    body = await request.json()
    return await delegation_manager.send_command(
        bot_id,
        str(body.get("command", "")),
        body.get("payload") if isinstance(body.get("payload"), dict) else {},
    )


@app.post("/api/bots/{bot_id}/delegation/revoke")
async def revoke_bot_delegation(bot_id: str, request: Request) -> dict[str, Any]:
    try:
        body = await request.json()
    except Exception:
        body = {}
    return await delegation_manager.revoke_delegation(
        bot_id,
        stop_movement=bool(body.get("stopMovement", True)),
        switch_mode=body.get("switchMode", "lazy_mcp"),
    )


@app.post("/api/bots/{bot_id}/delegate/{token}/mcp")
async def scoped_delegate_mcp_http(bot_id: str, token: str, request: Request) -> Response:
    req = await request.json()
    resp = await handle_scoped_delegate_mcp_request(bot_id, token, req)
    if resp is None:
        return Response(status_code=202)
    return JSONResponse(resp)


# === Standard MCP JSON-RPC 2.0 Endpoints (Fleet + Per-Bot, HTTP + SSE) ===
@app.get("/mcp")
async def fleet_mcp_info() -> dict[str, Any]:
    return {
        "protocol": "mcp-jsonrpc-2.0",
        "scope": "fleet",
        "endpoint": "/mcp",
        "sseEndpoint": "/sse",
    }


@app.post("/mcp")
async def fleet_mcp_http(request: Request) -> Response:
    req = await request.json()
    resp = await handle_fleet_mcp_request(req)
    if resp is None:
        return Response(status_code=202)
    return JSONResponse(resp)


@app.get("/sse")
async def fleet_mcp_sse() -> StreamingResponse:
    sid, queue = sse_broker.create()

    async def event_stream():
        try:
            yield f"event: endpoint\ndata: /messages?sessionId={sid}\n\n"
            while True:
                try:
                    msg = await asyncio.wait_for(queue.get(), timeout=15.0)
                    yield f"event: message\ndata: {json.dumps(msg, ensure_ascii=False)}\n\n"
                except asyncio.TimeoutError:
                    yield ": keepalive\n\n"
        finally:
            sse_broker.close(sid)

    return StreamingResponse(event_stream(), media_type="text/event-stream")


@app.post("/messages")
async def fleet_mcp_sse_msg(sessionId: str, request: Request) -> JSONResponse:
    req = await request.json()
    resp = await handle_fleet_mcp_request(req)
    if resp is not None:
        sse_broker.push(sessionId, resp)
    return JSONResponse({"accepted": True}, status_code=202)


@app.get("/api/bots/{bot_id}/mcp")
async def bot_mcp_info(bot_id: str) -> dict[str, Any]:
    return {
        "protocol": "mcp-jsonrpc-2.0",
        "scope": "bot",
        "botId": bot_id,
        "endpoint": f"/api/bots/{bot_id}/mcp",
        "sseEndpoint": f"/api/bots/{bot_id}/sse",
    }


@app.post("/api/bots/{bot_id}/mcp")
async def bot_mcp_http(bot_id: str, request: Request) -> Response:
    req = await request.json()
    resp = await handle_bot_mcp_request(bot_id, req, record_ext=True)
    if resp is None:
        return Response(status_code=202)
    return JSONResponse(resp)


@app.get("/api/bots/{bot_id}/sse")
async def bot_mcp_sse(bot_id: str) -> StreamingResponse:
    sid, queue = sse_broker.create()

    async def event_stream():
        try:
            yield f"event: endpoint\ndata: /api/bots/{bot_id}/messages?sessionId={sid}\n\n"
            while True:
                try:
                    msg = await asyncio.wait_for(queue.get(), timeout=15.0)
                    yield f"event: message\ndata: {json.dumps(msg, ensure_ascii=False)}\n\n"
                except asyncio.TimeoutError:
                    yield ": keepalive\n\n"
        finally:
            sse_broker.close(sid)

    return StreamingResponse(event_stream(), media_type="text/event-stream")


@app.post("/api/bots/{bot_id}/messages")
async def bot_mcp_sse_msg(bot_id: str, sessionId: str, request: Request) -> JSONResponse:
    req = await request.json()
    resp = await handle_bot_mcp_request(bot_id, req, record_ext=True)
    if resp is not None:
        sse_broker.push(sessionId, resp)
    return JSONResponse({"accepted": True}, status_code=202)


# === Serve Frontend Control UI ===
if WEB_DIR.is_dir():
    app.mount("/static", StaticFiles(directory=str(WEB_DIR)), name="static")


@app.get("/")
async def serve_index() -> FileResponse:
    return FileResponse(WEB_DIR / "index.html")


if __name__ == "__main__":
    import uvicorn

    port = int(config_store.get_all().get("server_port", 3800))
    print(f"[MCVP] Starting MC Virtual Player Control Center on http://127.0.0.1:{port}")
    uvicorn.run(app, host="127.0.0.1", port=port, log_level="info")
