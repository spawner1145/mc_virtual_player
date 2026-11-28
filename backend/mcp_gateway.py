"""Standard MCP JSON-RPC 2.0 Gateway (Streamable HTTP + SSE) for Orchestrator Fleet & Per-Bot endpoints."""
from __future__ import annotations

import asyncio
import json
import uuid
from typing import Any

from bot_manager import bot_manager
from config_store import config_store
from delegation_manager import delegation_manager
import mc_scanner
import mod_inspector
from ms_auth import account_store
from self_iteration import self_iteration_engine
import skin_manager

MCP_PROTOCOL_VERSION = "2024-11-05"

ORCHESTRATOR_TOOLS: list[dict[str, Any]] = [
    {
        "name": "list_bots",
        "description": "List all configured Minecraft virtual player bots, their running status, ports, modes, delegation state, and MCP endpoints.",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "get_global_config",
        "description": "Read global launcher config (mc_game_dir, java_path, global_mode, llm), detected MC version/loader, available versions, installed mods, and saves.",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "update_global_config",
        "description": "Update global launcher config: mc_game_dir, java_path, global_mode, mod_source_dirs, or llm settings.",
        "inputSchema": {"type": "object", "properties": {"mc_game_dir": {"type": "string"}, "java_path": {"type": "string"}, "global_mode": {"type": "string"}, "mod_source_dirs": {"type": "array", "items": {"type": "string"}}, "llm": {"type": "object"}}},
    },
    {
        "name": "scan_mc_directory",
        "description": "Scan any .minecraft or version directory to detect loader (Vanilla/NeoForge/Forge/Fabric/Quilt), MC version, available versions, mods, and saves.",
        "inputSchema": {"type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"]},
    },
    {
        "name": "create_bot",
        "description": "Create a new Minecraft virtual player bot profile (supports multi-open, offline or Microsoft auth, custom adapter_mode, server_address, etc.).",
        "inputSchema": {"type": "object", "properties": {"id": {"type": "string"}, "name": {"type": "string"}, "username": {"type": "string"}, "port": {"type": "integer"}, "mode": {"type": "string"}, "adapter_mode": {"type": "string"}, "server_address": {"type": "string"}, "auth_type": {"type": "string"}, "account_id": {"type": "string"}}},
    },
    {
        "name": "update_bot_config",
        "description": "Update configuration of an existing bot (mode, username, server_address, auth_type, account_id, skin_model, disabled_mods, self_iterate_goal, etc.).",
        "inputSchema": {"type": "object", "properties": {"botId": {"type": "string"}, "patch": {"type": "object"}}, "required": ["botId", "patch"]},
    },
    {
        "name": "delete_bot",
        "description": "Stop and permanently delete a bot profile.",
        "inputSchema": {"type": "object", "properties": {"botId": {"type": "string"}}, "required": ["botId"]},
    },
    {
        "name": "launch_bot",
        "description": "Launch a specific Minecraft virtual player client instance.",
        "inputSchema": {"type": "object", "properties": {"botId": {"type": "string"}}, "required": ["botId"]},
    },
    {
        "name": "stop_bot",
        "description": "Stop a running Minecraft virtual player client instance.",
        "inputSchema": {"type": "object", "properties": {"botId": {"type": "string"}}, "required": ["botId"]},
    },
    {
        "name": "launch_all_bots",
        "description": "Launch all configured virtual player bots simultaneously (multi-open).",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "stop_all_bots",
        "description": "Stop all running virtual player bots and any active self-iteration/delegation loops.",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "tile_windows",
        "description": "Arrange all running multi-opened Minecraft windows side-by-side on screen via Win32.",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "get_bot_logs",
        "description": "Read recent client stdout/stderr/system logs for a bot without interrupting it.",
        "inputSchema": {"type": "object", "properties": {"botId": {"type": "string"}, "limit": {"type": "integer"}}, "required": ["botId"]},
    },
    {
        "name": "list_auth_accounts",
        "description": "List logged-in official Microsoft Minecraft accounts and official login URL.",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "complete_ms_login",
        "description": "Complete Microsoft official account login using the pasted redirect URL (with ?code=...) or authorization code.",
        "inputSchema": {"type": "object", "properties": {"codeOrUrl": {"type": "string"}}, "required": ["codeOrUrl"]},
    },
    {
        "name": "fetch_bot_skin",
        "description": "Fetch an official Minecraft skin by username and assign it to a bot.",
        "inputSchema": {"type": "object", "properties": {"botId": {"type": "string"}, "mcUsername": {"type": "string"}}, "required": ["botId", "mcUsername"]},
    },
    {
        "name": "set_bot_skin_file",
        "description": "Set a bot's custom PNG skin from a local file path (or clear it when clear=true).",
        "inputSchema": {"type": "object", "properties": {"botId": {"type": "string"}, "filePath": {"type": "string"}, "model": {"type": "string"}, "clear": {"type": "boolean"}}, "required": ["botId"]},
    },
    {
        "name": "manage_skills",
        "description": "List, save, or delete reusable Groovy/Python skills in a bot's persistent Skill Library.",
        "inputSchema": {"type": "object", "properties": {"botId": {"type": "string"}, "action": {"type": "string"}, "name": {"type": "string"}, "language": {"type": "string"}, "description": {"type": "string"}, "code": {"type": "string"}}, "required": ["botId", "action"]},
    },
    {
        "name": "step_self_iteration",
        "description": "Execute a single Observe->Plan->Act->Reflect MCP self-iteration step on a bot.",
        "inputSchema": {"type": "object", "properties": {"botId": {"type": "string"}}, "required": ["botId"]},
    },
    {
        "name": "delegate_control",
        "description": "Hand off control of a bot to a sub-agent (RL HTTP policy server `http_policy`, inline `python_worker`, or scoped sub-agent MCP proxy `mcp_token`) while keeping Supervisor master control and monitoring.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "botId": {"type": "string"},
                "delegateName": {"type": "string"},
                "delegateType": {"type": "string"},
                "endpointUrl": {"type": "string"},
                "pythonCode": {"type": "string"},
                "mode": {"type": "string"},
                "stepIntervalMs": {"type": "integer"},
                "observeEntities": {"type": "boolean"},
                "observeScreenshot": {"type": "boolean"},
                "allowedTools": {"type": "array", "items": {"type": "string"}},
                "deniedTools": {"type": "array", "items": {"type": "string"}},
                "params": {"type": "object"},
                "ttlSec": {"type": "integer"},
            },
            "required": ["botId"],
        },
    },
    {
        "name": "get_delegation_status",
        "description": "Monitor a delegated sub-agent / RL trainer's metrics, rewards, step rate, sub-agent logs, and MC client logs without interrupting training.",
        "inputSchema": {"type": "object", "properties": {"botId": {"type": "string"}, "includeClientLogs": {"type": "boolean"}, "logLimit": {"type": "integer"}}, "required": ["botId"]},
    },
    {
        "name": "send_delegation_command",
        "description": "Send a live Supervisor command to a delegated sub-agent (`pause`, `resume`, `update_params`, `reset_episode`, or custom command).",
        "inputSchema": {"type": "object", "properties": {"botId": {"type": "string"}, "command": {"type": "string"}, "payload": {"type": "object"}}, "required": ["botId", "command"]},
    },
    {
        "name": "revoke_delegation",
        "description": "Immediately reclaim master control from a sub-agent/RL worker, revoke its token, stop movement, and optionally return to `lazy_mcp` standby.",
        "inputSchema": {"type": "object", "properties": {"botId": {"type": "string"}, "stopMovement": {"type": "boolean"}, "switchMode": {"type": "string"}}, "required": ["botId"]},
    },
    {
        "name": "set_bot_mode",
        "description": "Switch a bot between human_copilot (player + AI simultaneously), lazy_mcp (passive MCP standby, responds on demand), and self_iterate (autonomous MCP loop).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "botId": {"type": "string"},
                "mode": {"type": "string"},
                "humanPolicy": {"type": "string"},
            },
            "required": ["botId", "mode"],
        },
    },
    {
        "name": "bot_call",
        "description": "Invoke ANY virtual player tool (movement, actions, mod registries, Groovy execute_code, Python execute_python, screenshot, etc.) on a specific botId.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "botId": {"type": "string"},
                "tool": {"type": "string"},
                "arguments": {"type": "object"},
            },
            "required": ["botId", "tool"],
        },
    },
    {
        "name": "broadcast_tool",
        "description": "Invoke a tool across ALL running virtual player bots simultaneously (multi-bot squad command!).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "tool": {"type": "string"},
                "arguments": {"type": "object"},
            },
            "required": ["tool"],
        },
    },
    {
        "name": "start_self_iteration",
        "description": "Start autonomous MCP self-iteration mode on a bot with a goal.",
        "inputSchema": {
            "type": "object",
            "properties": {"botId": {"type": "string"}, "goal": {"type": "string"}},
            "required": ["botId"],
        },
    },
    {
        "name": "stop_self_iteration",
        "description": "Stop autonomous MCP self-iteration loop on a bot.",
        "inputSchema": {"type": "object", "properties": {"botId": {"type": "string"}}, "required": ["botId"]},
    },
    {
        "name": "inspect_mod_jar",
        "description": "Inspect an installed mod JAR's packages, gameplay logic classes, recipes, lang files, data JSONs, and game config files (works even without launching MC).",
        "inputSchema": {"type": "object", "properties": {"modId": {"type": "string"}, "botId": {"type": "string"}, "includeClasses": {"type": "boolean"}, "classFilter": {"type": "string"}, "limit": {"type": "integer"}}, "required": ["modId"]},
    },
    {
        "name": "read_mod_resource",
        "description": "Read any internal mod JAR text/JSON resource (recipes, lang/tooltips, guidebooks, skill/data JSONs) or game config file (prefix 'config/').",
        "inputSchema": {"type": "object", "properties": {"modId": {"type": "string"}, "resourcePath": {"type": "string"}, "botId": {"type": "string"}, "query": {"type": "string"}, "maxChars": {"type": "integer"}}, "required": ["resourcePath"]},
    },
    {
        "name": "search_mod_classes",
        "description": "Search mod .class files by class name AND JVM constant pool strings/symbols to locate the exact implementation of any item, skill, keybind, or mechanic.",
        "inputSchema": {"type": "object", "properties": {"query": {"type": "string"}, "modId": {"type": "string"}, "botId": {"type": "string"}, "searchContent": {"type": "boolean"}, "includeInner": {"type": "boolean"}, "limit": {"type": "integer"}}, "required": ["query"]},
    },
    {
        "name": "decompile_mod_class",
        "description": "Read local Java source (if available) or decompile a mod .class into clean Java source via CFR (cached, with JDK javap fallback) to understand exact mod usage & mechanics.",
        "inputSchema": {"type": "object", "properties": {"className": {"type": "string"}, "modId": {"type": "string"}, "botId": {"type": "string"}, "methodFilter": {"type": "string"}, "preferSource": {"type": "boolean"}, "useJavap": {"type": "boolean"}, "maxChars": {"type": "integer"}}, "required": ["className"]},
    },
    {
        "name": "explain_mod_feature",
        "description": "One-call Mod Usage Dossier: resolves Chinese/English names & tooltips, recipes, data definitions, keybindings, and auto-decompiles top logic classes.",
        "inputSchema": {"type": "object", "properties": {"query": {"type": "string"}, "modId": {"type": "string"}, "botId": {"type": "string"}, "decompileTopClasses": {"type": "boolean"}, "decompileLimit": {"type": "integer"}, "maxSourceChars": {"type": "integer"}}, "required": ["query"]},
    },
]


class SseSessionBroker:
    """Manages active MCP SSE streams for clients using legacy SSE transport."""

    def __init__(self) -> None:
        self._queues: dict[str, asyncio.Queue[dict[str, Any]]] = {}

    def create(self) -> tuple[str, asyncio.Queue[dict[str, Any]]]:
        sid = uuid.uuid4().hex
        q: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        self._queues[sid] = q
        return sid, q

    def push(self, sid: str, payload: dict[str, Any]) -> bool:
        q = self._queues.get(sid)
        if q is None:
            return False
        q.put_nowait(payload)
        return True

    def close(self, sid: str) -> None:
        self._queues.pop(sid, None)


sse_broker = SseSessionBroker()


def _format_mcp_tool_result(tool_name: str, result: dict[str, Any]) -> dict[str, Any]:
    content: list[dict[str, Any]] = []
    if tool_name == "capture_screenshot" and result.get("ok") and result.get("base64"):
        content.append({
            "type": "image",
            "data": result["base64"],
            "mimeType": result.get("mimeType", "image/png"),
        })
        meta = {k: v for k, v in result.items() if k != "base64"}
        content.append({"type": "text", "text": json.dumps(meta, ensure_ascii=False)})
    else:
        content.append({"type": "text", "text": json.dumps(result, ensure_ascii=False)})
    return {
        "content": content,
        "isError": not bool(result.get("ok", True)),
    }


async def handle_bot_mcp_request(
    bot_id: str,
    req: dict[str, Any],
    record_ext: bool = True,
) -> dict[str, Any] | None:
    """Handle standard MCP JSON-RPC 2.0 request scoped to a single bot."""
    method = str(req.get("method", ""))
    req_id = req.get("id")
    params = req.get("params") if isinstance(req.get("params"), dict) else {}

    if method.startswith("notifications/"):
        return None

    bot_cfg = config_store.get_bot(bot_id)
    if not bot_cfg:
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "error": {"code": -32004, "message": f"Bot not found: {bot_id}"},
        }

    rt = bot_manager.get_runtime(bot_id)

    if method == "initialize":
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "protocolVersion": MCP_PROTOCOL_VERSION,
                "capabilities": {"tools": {}, "resources": {}},
                "serverInfo": {"name": f"mc-virtual-player-{bot_id}", "version": "0.1.0"},
            },
        }
    if method == "ping":
        return {"jsonrpc": "2.0", "id": req_id, "result": {}}

    if method == "tools/list":
        tools = await rt.adapter.list_tools()
        return {"jsonrpc": "2.0", "id": req_id, "result": {"tools": tools}}

    if method == "tools/call":
        t_name = str(params.get("name", ""))
        t_args = params.get("arguments") if isinstance(params.get("arguments"), dict) else {}
        import time as _time
        rt.last_mcp_call_ts = _time.time()
        rt.last_mcp_tool = t_name
        rt.standby = (t_name in ("enter_standby", "stop_movement"))
        res = await rt.adapter.call_tool(t_name, t_args)
        if record_ext:
            self_iteration_engine.record_external_mcp_call(bot_id, t_name, t_args, res)
        return {"jsonrpc": "2.0", "id": req_id, "result": _format_mcp_tool_result(t_name, res)}

    if method == "resources/list":
        resources = [
            {"uri": f"mcvp://{bot_id}/status", "name": f"{bot_id} Status", "mimeType": "application/json"},
            {"uri": f"mcvp://{bot_id}/player", "name": f"{bot_id} Player State", "mimeType": "application/json"},
            {"uri": f"mcvp://{bot_id}/inventory", "name": f"{bot_id} Inventory", "mimeType": "application/json"},
            {"uri": f"mcvp://{bot_id}/mods", "name": f"{bot_id} Installed Mods", "mimeType": "application/json"},
            {"uri": f"mcvp://{bot_id}/keybindings", "name": f"{bot_id} Keybindings", "mimeType": "application/json"},
            {"uri": f"mcvp://{bot_id}/iteration", "name": f"{bot_id} Self-Iteration Memory & Skills", "mimeType": "application/json"},
        ]
        return {"jsonrpc": "2.0", "id": req_id, "result": {"resources": resources}}

    if method == "resources/read":
        uri = str(params.get("uri", ""))
        suffix = uri.rsplit("/", 1)[-1]
        if suffix == "iteration":
            data = self_iteration_engine.get_session(bot_id).snapshot()
        else:
            tool_map = {
                "status": "get_status",
                "player": "get_player_state",
                "inventory": "get_inventory",
                "mods": "list_mods",
                "keybindings": "list_keybindings",
            }
            data = await rt.adapter.call_tool(tool_map.get(suffix, "get_status"), {})
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "contents": [{"uri": uri, "mimeType": "application/json", "text": json.dumps(data, ensure_ascii=False)}]
            },
        }

    return {
        "jsonrpc": "2.0",
        "id": req_id,
        "error": {"code": -32601, "message": f"Method not found: {method}"},
    }


async def handle_fleet_mcp_request(req: dict[str, Any]) -> dict[str, Any] | None:
    """Handle orchestrator-wide MCP JSON-RPC 2.0 request across all multi-opened bots."""
    method = str(req.get("method", ""))
    req_id = req.get("id")
    params = req.get("params") if isinstance(req.get("params"), dict) else {}

    if method.startswith("notifications/"):
        return None

    if method == "initialize":
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "protocolVersion": MCP_PROTOCOL_VERSION,
                "capabilities": {"tools": {}, "resources": {}},
                "serverInfo": {"name": "mc-virtual-player-fleet", "version": "0.1.0"},
            },
        }
    if method == "ping":
        return {"jsonrpc": "2.0", "id": req_id, "result": {}}

    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": req_id, "result": {"tools": ORCHESTRATOR_TOOLS}}

    if method == "tools/call":
        t_name = str(params.get("name", ""))
        t_args = params.get("arguments") if isinstance(params.get("arguments"), dict) else {}
        if t_name == "list_bots":
            bots = bot_manager.snapshot_bots(config_store.get_all().get("server_port", 3800))
            for b in bots:
                lease = delegation_manager.get_lease(b["id"])
                b["delegation"] = lease.snapshot(config_store.get_all().get("server_port", 3800), log_limit=5) if lease and lease.active else None
            res = {"ok": True, "bots": bots}
        elif t_name == "get_global_config":
            cfg = config_store.get_all()
            scan = mc_scanner.resolve_mc_paths(cfg.get("mc_game_dir", ""))
            res = {
                "ok": True,
                "config": cfg,
                "mcInfo": scan,
                "installedMods": mc_scanner.scan_mods_directory(scan.get("mods_dir")),
                "saves": mc_scanner.list_saves(scan.get("saves_dir")),
            }
        elif t_name == "update_global_config":
            updated = config_store.update_global(t_args)
            scan = mc_scanner.resolve_mc_paths(updated.get("mc_game_dir", ""))
            res = {"ok": True, "config": updated, "mcInfo": scan}
        elif t_name == "scan_mc_directory":
            scan = mc_scanner.resolve_mc_paths(str(t_args.get("path", "")))
            res = {
                "ok": True,
                "mcInfo": scan,
                "installedMods": mc_scanner.scan_mods_directory(scan.get("mods_dir")),
                "saves": mc_scanner.list_saves(scan.get("saves_dir")),
            }
        elif t_name == "create_bot":
            bid = str(t_args.get("id") or "").strip()
            if not bid:
                idx = len(config_store.list_bots()) + 1
                while config_store.get_bot(f"bot-{idx}") is not None:
                    idx += 1
                bid = f"bot-{idx}"
            res = {"ok": True, "bot": config_store.upsert_bot(bid, t_args)}
        elif t_name == "update_bot_config":
            bid = str(t_args.get("botId", ""))
            patch = t_args.get("patch") if isinstance(t_args.get("patch"), dict) else {}
            res = {"ok": True, "bot": config_store.upsert_bot(bid, patch)}
        elif t_name == "delete_bot":
            bid = str(t_args.get("botId", ""))
            await delegation_manager.revoke_delegation(bid, stop_movement=False, switch_mode=None)
            self_iteration_engine.stop(bid)
            bot_manager.stop_bot(bid)
            res = {"ok": config_store.delete_bot(bid), "botId": bid}
        elif t_name == "launch_bot":
            res = bot_manager.launch_bot(str(t_args.get("botId", "")))
        elif t_name == "stop_bot":
            bid = str(t_args.get("botId", ""))
            await delegation_manager.revoke_delegation(bid, stop_movement=False, switch_mode=None)
            res = bot_manager.stop_bot(bid)
        elif t_name == "launch_all_bots":
            res = bot_manager.launch_all()
        elif t_name == "stop_all_bots":
            for b in config_store.list_bots():
                await delegation_manager.revoke_delegation(b["id"], stop_movement=False, switch_mode=None)
                self_iteration_engine.stop(b["id"])
            res = bot_manager.stop_all()
        elif t_name == "tile_windows":
            res = bot_manager.tile_windows()
        elif t_name == "get_bot_logs":
            bid = str(t_args.get("botId", ""))
            res = {"ok": True, "botId": bid, "logs": bot_manager.get_runtime(bid).get_logs(int(t_args.get("limit", 80)))}
        elif t_name == "list_auth_accounts":
            res = {"ok": True, "accounts": account_store.list_public(), "officialLoginUrl": account_store.get_official_login_url()}
        elif t_name == "complete_ms_login":
            res = await account_store.complete_official_code_login(str(t_args.get("codeOrUrl", "")))
        elif t_name == "fetch_bot_skin":
            res = await skin_manager.fetch_mojang_skin_for_bot(str(t_args.get("botId", "")), str(t_args.get("mcUsername", "")))
        elif t_name == "set_bot_skin_file":
            bid = str(t_args.get("botId", ""))
            if t_args.get("clear"):
                res = skin_manager.clear_bot_skin(bid)
            else:
                from pathlib import Path
                fp = Path(str(t_args.get("filePath", "")).strip())
                if not fp.is_file():
                    res = {"ok": False, "error": f"Skin PNG file not found: {fp}"}
                else:
                    res = skin_manager.save_bot_skin_bytes(bid, fp.read_bytes(), model=str(t_args.get("model", "classic")), source=f"file:{fp.name}")
        elif t_name == "manage_skills":
            bid = str(t_args.get("botId", ""))
            act = str(t_args.get("action", "list")).lower()
            sess = self_iteration_engine.get_session(bid)
            if act == "save":
                sk = sess.save_skill(
                    str(t_args.get("name", "skill")),
                    str(t_args.get("language", "groovy")),
                    str(t_args.get("description", "")),
                    str(t_args.get("code", "")),
                )
                res = {"ok": True, "skill": sk}
            elif act == "delete":
                res = {"ok": sess.delete_skill(str(t_args.get("name", "")))}
            else:
                res = {"ok": True, "skills": sess.list_skills()}
        elif t_name == "step_self_iteration":
            res = await self_iteration_engine.run_single_step(str(t_args.get("botId", "")))
        elif t_name == "inspect_mod_jar":
            res = mod_inspector.inspect_mod_jar(
                str(t_args.get("modId", "")),
                bot_id=t_args.get("botId"),
                include_classes=bool(t_args.get("includeClasses", True)),
                class_filter=str(t_args.get("classFilter", "")),
                limit=int(t_args.get("limit", 120)),
            )
        elif t_name == "read_mod_resource":
            res = mod_inspector.read_mod_resource(
                str(t_args.get("modId", "")),
                str(t_args.get("resourcePath", "")),
                bot_id=t_args.get("botId"),
                query=str(t_args.get("query", "")),
                max_chars=int(t_args.get("maxChars", 16000)),
            )
        elif t_name == "search_mod_classes":
            res = mod_inspector.search_mod_classes(
                str(t_args.get("query", "")),
                mod_id=str(t_args.get("modId", "")),
                bot_id=t_args.get("botId"),
                search_content=bool(t_args.get("searchContent", True)),
                include_inner=bool(t_args.get("includeInner", False)),
                limit=int(t_args.get("limit", 40)),
            )
        elif t_name == "decompile_mod_class":
            res = await mod_inspector.decompile_mod_class(
                str(t_args.get("className", "")),
                mod_id=str(t_args.get("modId", "")),
                bot_id=t_args.get("botId"),
                method_filter=str(t_args.get("methodFilter", "")),
                prefer_source=bool(t_args.get("preferSource", True)),
                use_javap=bool(t_args.get("useJavap", False)),
                max_chars=int(t_args.get("maxChars", 24000)),
            )
        elif t_name == "explain_mod_feature":
            res = await mod_inspector.explain_mod_feature(
                str(t_args.get("query", "")),
                mod_id=str(t_args.get("modId", "")),
                bot_id=t_args.get("botId"),
                decompile_top_classes=bool(t_args.get("decompileTopClasses", True)),
                decompile_limit=int(t_args.get("decompileLimit", 2)),
                max_source_chars=int(t_args.get("maxSourceChars", 10000)),
            )
        elif t_name == "delegate_control":
            bid = str(t_args.get("botId", ""))
            res = await delegation_manager.delegate_control(
                bid,
                delegate_name=str(t_args.get("delegateName", "rl_agent")),
                delegate_type=str(t_args.get("delegateType", "mcp_token")),
                endpoint_url=str(t_args.get("endpointUrl", "")),
                python_code=str(t_args.get("pythonCode", "")),
                mode=t_args.get("mode"),
                step_interval_ms=int(t_args.get("stepIntervalMs", 250)),
                observe_entities=bool(t_args.get("observeEntities", True)),
                observe_screenshot=bool(t_args.get("observeScreenshot", False)),
                allowed_tools=t_args.get("allowedTools"),
                denied_tools=t_args.get("deniedTools"),
                params=t_args.get("params") if isinstance(t_args.get("params"), dict) else {},
                ttl_sec=int(t_args.get("ttlSec", 0)),
            )
        elif t_name == "get_delegation_status":
            res = delegation_manager.get_status(
                str(t_args.get("botId", "")),
                include_client_logs=bool(t_args.get("includeClientLogs", True)),
                log_limit=int(t_args.get("logLimit", 30)),
            )
        elif t_name == "send_delegation_command":
            res = await delegation_manager.send_command(
                str(t_args.get("botId", "")),
                str(t_args.get("command", "")),
                t_args.get("payload") if isinstance(t_args.get("payload"), dict) else {},
            )
        elif t_name == "revoke_delegation":
            res = await delegation_manager.revoke_delegation(
                str(t_args.get("botId", "")),
                stop_movement=bool(t_args.get("stopMovement", True)),
                switch_mode=t_args.get("switchMode", "lazy_mcp"),
            )
        elif t_name == "set_bot_mode":
            bid = str(t_args.get("botId", ""))
            rt = bot_manager.get_runtime(bid)
            res = await rt.adapter.call_tool("set_mode", t_args)
        elif t_name == "bot_call":
            bid = str(t_args.get("botId", ""))
            rt = bot_manager.get_runtime(bid)
            res = await rt.adapter.call_tool(str(t_args.get("tool", "")), t_args.get("arguments") or {})
        elif t_name == "broadcast_tool":
            tool = str(t_args.get("tool", ""))
            args = t_args.get("arguments") or {}
            out = {}
            for b in config_store.list_bots():
                rt = bot_manager.get_runtime(b["id"])
                if rt.is_running or rt.bridge_online:
                    out[b["id"]] = await rt.adapter.call_tool(tool, args)
            res = {"ok": True, "results": out}
        elif t_name == "start_self_iteration":
            res = await self_iteration_engine.start(str(t_args.get("botId", "")), t_args.get("goal"))
        elif t_name == "stop_self_iteration":
            res = self_iteration_engine.stop(str(t_args.get("botId", "")))
        else:
            res = {"ok": False, "error": f"Unknown orchestrator tool: {t_name}"}
        return {"jsonrpc": "2.0", "id": req_id, "result": _format_mcp_tool_result(t_name, res)}

    if method == "resources/list":
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "resources": [
                    {"uri": "mcvp://fleet/bots", "name": "All Virtual Player Bots", "mimeType": "application/json"}
                ]
            },
        }

    if method == "resources/read":
        data = bot_manager.snapshot_bots(config_store.get_all().get("server_port", 3800))
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "contents": [{"uri": "mcvp://fleet/bots", "mimeType": "application/json", "text": json.dumps(data, ensure_ascii=False)}]
            },
        }

    return {
        "jsonrpc": "2.0",
        "id": req_id,
        "error": {"code": -32601, "message": f"Method not found: {method}"},
    }


async def handle_scoped_delegate_mcp_request(
    bot_id: str,
    token: str,
    req: dict[str, Any],
) -> dict[str, Any] | None:
    """Scoped MCP JSON-RPC 2.0 endpoint for a delegated sub-agent / RL client."""
    method = str(req.get("method", ""))
    req_id = req.get("id")
    params = req.get("params") if isinstance(req.get("params"), dict) else {}

    if method.startswith("notifications/"):
        return None

    lease = delegation_manager.get_lease(bot_id)
    if not lease or lease.token != token or not lease.active or lease.is_expired():
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "error": {"code": -32001, "message": "Invalid, expired, or revoked sub-agent delegation token."},
        }

    if method == "initialize":
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "protocolVersion": MCP_PROTOCOL_VERSION,
                "capabilities": {"tools": {}},
                "serverInfo": {
                    "name": f"mcvp-subagent-{bot_id}-{lease.delegate_name}",
                    "version": "0.1.0",
                },
            },
        }
    if method == "ping":
        return {"jsonrpc": "2.0", "id": req_id, "result": {}}

    if method == "tools/list":
        rt = bot_manager.get_runtime(bot_id)
        all_tools = await rt.adapter.list_tools()
        filtered = []
        for t in all_tools:
            name = t["name"]
            if name in lease.denied_tools:
                continue
            if lease.allowed_tools is not None and name not in lease.allowed_tools:
                continue
            filtered.append(t)
        return {"jsonrpc": "2.0", "id": req_id, "result": {"tools": filtered}}

    if method == "tools/call":
        t_name = str(params.get("name", ""))
        t_args = params.get("arguments") if isinstance(params.get("arguments"), dict) else {}
        res = await delegation_manager.validate_and_call_scoped(bot_id, token, t_name, t_args)
        return {"jsonrpc": "2.0", "id": req_id, "result": _format_mcp_tool_result(t_name, res)}

    return {
        "jsonrpc": "2.0",
        "id": req_id,
        "error": {"code": -32601, "message": f"Method not found: {method}"},
    }
