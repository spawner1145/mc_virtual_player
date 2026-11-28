"""Unified Bot Interface Adapter — merges JVM bridge, Python Win32 driver, static mod scanner, external MCPs, and Python/Groovy execution."""
from __future__ import annotations

import asyncio
import contextlib
import io
import time
import traceback
from typing import Any

import httpx

import mc_scanner
import mod_inspector
import win32_driver
from config_store import config_store

# Unified tool catalog always available regardless of MC version / loader
UNIVERSAL_TOOLS: list[dict[str, Any]] = [
    {"name": "get_status", "description": "Get bot status, adapter mode, runtime mode (human_copilot/self_iterate), human idle ms, window info, and in-game summary.", "inputSchema": {"type": "object", "properties": {}}},
    {"name": "set_mode", "description": "Switch bot mode (human_copilot / lazy_mcp / self_iterate) and human override policy (assist_merge / yield_on_human / ai_full).", "inputSchema": {"type": "object", "properties": {"mode": {"type": "string"}, "humanPolicy": {"type": "string"}, "humanYieldMs": {"type": "integer"}, "preventMouseGrab": {"type": "boolean"}, "backgroundActive": {"type": "boolean"}}}},
    {"name": "enter_standby", "description": "Stop all active actions/movement and put the bot into quiet passive standby (ideal for lazy_mcp mode once an Agent finishes its task).", "inputSchema": {"type": "object", "properties": {"reason": {"type": "string"}}}},
    {"name": "connect_server", "description": "Join a multiplayer Minecraft server (host or host:port).", "inputSchema": {"type": "object", "properties": {"address": {"type": "string"}, "name": {"type": "string"}}}},
    {"name": "disconnect", "description": "Disconnect from current server/world.", "inputSchema": {"type": "object", "properties": {}}},
    {"name": "join_singleplayer", "description": "List or open a singleplayer world.", "inputSchema": {"type": "object", "properties": {"worldName": {"type": "string"}, "listOnly": {"type": "boolean"}}}},
    {"name": "open_lan", "description": "Open current singleplayer world to LAN (optionally setting onlineMode=false so all multi-opened offline bots can join without invalid-session errors!).", "inputSchema": {"type": "object", "properties": {"port": {"type": "integer"}, "gameMode": {"type": "string"}, "allowCommands": {"type": "boolean"}, "onlineMode": {"type": "boolean"}}}},
    {"name": "respawn", "description": "Respawn player if dead.", "inputSchema": {"type": "object", "properties": {}}},
    {"name": "get_player_state", "description": "Read player position, health, food, rotation, effects, vanilla & mod attributes, crosshair target.", "inputSchema": {"type": "object", "properties": {}}},
    {"name": "get_inventory", "description": "Read hotbar, inventory, armor, offhand, and open container slots.", "inputSchema": {"type": "object", "properties": {}}},
    {"name": "get_nearby_entities", "description": "List nearby mobs, players, and mod entities.", "inputSchema": {"type": "object", "properties": {"radius": {"type": "number"}, "typeFilter": {"type": "string"}, "hostileOnly": {"type": "boolean"}, "playersOnly": {"type": "boolean"}, "limit": {"type": "integer"}}}},
    {"name": "scan_blocks", "description": "Scan nearby blocks matching query or exact block id.", "inputSchema": {"type": "object", "properties": {"radius": {"type": "integer"}, "query": {"type": "string"}, "exactId": {"type": "string"}, "limit": {"type": "integer"}}}},
    {"name": "get_block_at", "description": "Inspect block state and BlockEntity NBT at (x, y, z).", "inputSchema": {"type": "object", "properties": {"x": {"type": "integer"}, "y": {"type": "integer"}, "z": {"type": "integer"}}}},
    {"name": "get_world_info", "description": "Read dimension, time, weather, server address, and online players.", "inputSchema": {"type": "object", "properties": {}}},
    {"name": "get_chat_history", "description": "Read recent incoming chat and log messages.", "inputSchema": {"type": "object", "properties": {"limit": {"type": "integer"}, "sinceId": {"type": "integer"}}}},
    {"name": "get_screen_info", "description": "Inspect open vanilla or mod GUI screen, widgets, and container slots.", "inputSchema": {"type": "object", "properties": {}}},
    {"name": "capture_screenshot", "description": "Capture live client screenshot as base64 PNG (works on ALL MC versions via framebuffer or Win32 PrintWindow).", "inputSchema": {"type": "object", "properties": {"maxWidth": {"type": "integer"}, "maxHeight": {"type": "integer"}}}},
    {"name": "set_movement", "description": "Control player movement (forward, strafe, jump, sneak, sprint, durationTicks).", "inputSchema": {"type": "object", "properties": {"forward": {"type": "number"}, "strafe": {"type": "number"}, "jump": {"type": "boolean"}, "sneak": {"type": "boolean"}, "sprint": {"type": "boolean"}, "durationTicks": {"type": "integer"}}}},
    {"name": "stop_movement", "description": "Stop all movement, navigation, held keys, and mining.", "inputSchema": {"type": "object", "properties": {}}},
    {"name": "look_at", "description": "Aim view at (x,y,z), entityId, or explicit yaw/pitch.", "inputSchema": {"type": "object", "properties": {"x": {"type": "number"}, "y": {"type": "number"}, "z": {"type": "number"}, "entityId": {"type": "integer"}, "yaw": {"type": "number"}, "pitch": {"type": "number"}, "speed": {"type": "number"}}}},
    {"name": "navigate_to", "description": "Autonomously navigate to (x,y,z) or follow entityId.", "inputSchema": {"type": "object", "properties": {"x": {"type": "number"}, "y": {"type": "number"}, "z": {"type": "number"}, "entityId": {"type": "integer"}, "range": {"type": "number"}, "sprint": {"type": "boolean"}, "timeoutTicks": {"type": "integer"}}}},
    {"name": "get_navigation_status", "description": "Get navigation and mining task status.", "inputSchema": {"type": "object", "properties": {}}},
    {"name": "attack", "description": "Attack entity by entityId or left-click crosshair.", "inputSchema": {"type": "object", "properties": {"entityId": {"type": "integer"}, "aim": {"type": "boolean"}}}},
    {"name": "use_item", "description": "Right-click use held item (supports holdTicks for eating, bows, shields, mod skills).", "inputSchema": {"type": "object", "properties": {"hand": {"type": "string"}, "holdTicks": {"type": "integer"}}}},
    {"name": "mine_block", "description": "Continuously mine block at (x,y,z).", "inputSchema": {"type": "object", "properties": {"x": {"type": "integer"}, "y": {"type": "integer"}, "z": {"type": "integer"}, "face": {"type": "string"}, "timeoutTicks": {"type": "integer"}}}},
    {"name": "place_block", "description": "Place block against (x,y,z) face.", "inputSchema": {"type": "object", "properties": {"x": {"type": "integer"}, "y": {"type": "integer"}, "z": {"type": "integer"}, "face": {"type": "string"}, "slot": {"type": "integer"}, "itemId": {"type": "string"}}}},
    {"name": "interact_block", "description": "Right-click interact with block at (x,y,z).", "inputSchema": {"type": "object", "properties": {"x": {"type": "integer"}, "y": {"type": "integer"}, "z": {"type": "integer"}, "face": {"type": "string"}}}},
    {"name": "interact_entity", "description": "Right-click interact with entityId.", "inputSchema": {"type": "object", "properties": {"entityId": {"type": "integer"}, "hand": {"type": "string"}}}},
    {"name": "select_hotbar", "description": "Select hotbar slot 0..8 or itemId substring.", "inputSchema": {"type": "object", "properties": {"slot": {"type": "integer"}, "itemId": {"type": "string"}}}},
    {"name": "inventory_click", "description": "Click container/inventory slot.", "inputSchema": {"type": "object", "properties": {"slotIndex": {"type": "integer"}, "button": {"type": "integer"}, "clickType": {"type": "string"}}}},
    {"name": "drop_item", "description": "Drop held item or swap_offhand.", "inputSchema": {"type": "object", "properties": {"action": {"type": "string"}, "all": {"type": "boolean"}}}},
    {"name": "send_chat", "description": "Send chat message or /command.", "inputSchema": {"type": "object", "properties": {"message": {"type": "string"}}}},
    {"name": "screen_action", "description": "Interact with open GUI screen (close, click_widget, click_xy, type_text, key_press).", "inputSchema": {"type": "object", "properties": {"action": {"type": "string"}, "widgetIndex": {"type": "integer"}, "widgetText": {"type": "string"}, "x": {"type": "number"}, "y": {"type": "number"}, "text": {"type": "string"}, "keyCode": {"type": "integer"}}}},
    {"name": "trigger_keybind", "description": "Trigger ANY vanilla or mod KeyMapping (or Win32 key on any MC version).", "inputSchema": {"type": "object", "properties": {"keyName": {"type": "string"}, "action": {"type": "string"}, "durationTicks": {"type": "integer"}}}},
    {"name": "list_mods", "description": "List all loaded & installed mods (works across NeoForge, Forge, Fabric, Quilt, Vanilla).", "inputSchema": {"type": "object", "properties": {"query": {"type": "string"}}}},
    {"name": "query_registry", "description": "Read vanilla & mod-registered items, blocks, entities, effects, recipes, keybinds, or custom registries (live JVM + static JAR fallback).", "inputSchema": {"type": "object", "properties": {"registry": {"type": "string"}, "modId": {"type": "string"}, "query": {"type": "string"}, "limit": {"type": "integer"}, "offset": {"type": "integer"}}}},
    {"name": "list_keybindings", "description": "List all vanilla & mod registered keybindings.", "inputSchema": {"type": "object", "properties": {"query": {"type": "string"}, "category": {"type": "string"}}}},
    {"name": "list_commands", "description": "Inspect available commands (vanilla, server, and mod commands).", "inputSchema": {"type": "object", "properties": {"prefix": {"type": "string"}}}},
    {"name": "inspect_class", "description": "Reflect on any loaded Minecraft/Mod Java class in the live JVM.", "inputSchema": {"type": "object", "properties": {"className": {"type": "string"}, "query": {"type": "string"}}}},
    {"name": "inspect_mod_jar", "description": "Inspect a mod JAR's packages, gameplay logic classes (items/skills/keybinds/entities/commands), recipes, lang files, data JSONs, and game config files.", "inputSchema": {"type": "object", "properties": {"modId": {"type": "string"}, "includeClasses": {"type": "boolean"}, "classFilter": {"type": "string"}, "limit": {"type": "integer"}}, "required": ["modId"]}},
    {"name": "read_mod_resource", "description": "Read any internal mod JAR resource (recipe JSON, lang/tooltip JSON, skill/data JSON, guidebook, mixin config) or game config file (prefix 'config/').", "inputSchema": {"type": "object", "properties": {"modId": {"type": "string"}, "resourcePath": {"type": "string"}, "query": {"type": "string"}, "maxChars": {"type": "integer"}}, "required": ["resourcePath"]}},
    {"name": "search_mod_classes", "description": "Search mod .class files by class name AND JVM constant pool strings/symbols (e.g. find which class implements an item, skill, or keybind).", "inputSchema": {"type": "object", "properties": {"query": {"type": "string"}, "modId": {"type": "string"}, "searchContent": {"type": "boolean"}, "includeInner": {"type": "boolean"}, "limit": {"type": "integer"}}, "required": ["query"]}},
    {"name": "decompile_mod_class", "description": "Read original local Java source (if available) or decompile a mod .class into clean readable Java source via CFR (cached, with JDK javap fallback) to understand exact gameplay mechanics.", "inputSchema": {"type": "object", "properties": {"className": {"type": "string"}, "modId": {"type": "string"}, "methodFilter": {"type": "string"}, "preferSource": {"type": "boolean"}, "useJavap": {"type": "boolean"}, "maxChars": {"type": "integer"}}, "required": ["className"]}},
    {"name": "explain_mod_feature", "description": "One-call Mod Usage Dossier: resolves Chinese/English names & tooltips, recipes, data definitions, keybindings, and auto-decompiles the top logic classes for any item/skill/feature.", "inputSchema": {"type": "object", "properties": {"query": {"type": "string"}, "modId": {"type": "string"}, "decompileTopClasses": {"type": "boolean"}, "decompileLimit": {"type": "integer"}, "maxSourceChars": {"type": "integer"}}, "required": ["query"]}},
    {"name": "execute_code", "description": "Execute Groovy 4.0 code inside the live Minecraft JVM (works via Native Mod OR Universal Loader-Agnostic JVM Agent!).", "inputSchema": {"type": "object", "properties": {"code": {"type": "string"}, "onClientThread": {"type": "boolean"}, "timeoutMs": {"type": "integer"}}}},
    {"name": "execute_python", "description": "Execute Python code inside the controller with pre-bound `call(tool, args)`, `win32`, `hwnd`, `bot_cfg`, `state`, and `mods`!", "inputSchema": {"type": "object", "properties": {"code": {"type": "string"}}}},
    {"name": "manage_hooks", "description": "List, enable, disable, remove, or clear Groovy per-tick hooks.", "inputSchema": {"type": "object", "properties": {"action": {"type": "string"}, "name": {"type": "string"}}}},
    {"name": "focus_window", "description": "Bring this bot's Minecraft window to foreground (Win32).", "inputSchema": {"type": "object", "properties": {}}},
    {"name": "list_external_interfaces", "description": "List & probe federated external mod MCP/HTTP interfaces attached to this bot (e.g. photon-mcp, axiom-mcp, custom endpoints).", "inputSchema": {"type": "object", "properties": {}}},
    {"name": "call_external_interface", "description": "Invoke a tool on an external mod MCP/HTTP interface registered on this bot.", "inputSchema": {"type": "object", "properties": {"interfaceName": {"type": "string"}, "tool": {"type": "string"}, "arguments": {"type": "object"}}}},
    {"name": "get_bot_logs", "description": "Read recent stdout/stderr/system logs from this Minecraft client without interrupting gameplay or RL training.", "inputSchema": {"type": "object", "properties": {"limit": {"type": "integer"}}}},
    {"name": "update_bot_config", "description": "Update this bot's configuration (username, server_address, mode, adapter_mode, auth_type, account_id, skin_model, self_iterate_goal, etc.).", "inputSchema": {"type": "object", "properties": {"patch": {"type": "object"}}}},
    {"name": "start_self_iteration", "description": "Start autonomous MCP self-iteration loop on this bot.", "inputSchema": {"type": "object", "properties": {"goal": {"type": "string"}}}},
    {"name": "stop_self_iteration", "description": "Stop autonomous MCP self-iteration loop on this bot.", "inputSchema": {"type": "object", "properties": {}}},
    {"name": "delegate_control", "description": "Delegate control of this bot to a sub-agent (RL HTTP policy server `http_policy`, inline `python_worker`, or scoped sub-agent MCP proxy `mcp_token`) while keeping Supervisor master control.", "inputSchema": {"type": "object", "properties": {"delegateName": {"type": "string"}, "delegateType": {"type": "string"}, "endpointUrl": {"type": "string"}, "pythonCode": {"type": "string"}, "mode": {"type": "string"}, "stepIntervalMs": {"type": "integer"}, "observeEntities": {"type": "boolean"}, "observeScreenshot": {"type": "boolean"}, "allowedTools": {"type": "array", "items": {"type": "string"}}, "deniedTools": {"type": "array", "items": {"type": "string"}}, "params": {"type": "object"}, "ttlSec": {"type": "integer"}}}},
    {"name": "get_delegation_status", "description": "Monitor active sub-agent/RL delegation progress, steps/sec, episode, cumulative reward, metrics, sub-agent logs, and optional MC client logs without interrupting training.", "inputSchema": {"type": "object", "properties": {"includeClientLogs": {"type": "boolean"}, "logLimit": {"type": "integer"}}}},
    {"name": "send_delegation_command", "description": "Send a live Supervisor command to the active sub-agent/RL worker (`pause`, `resume`, `update_params`, `reset_episode`, or custom command).", "inputSchema": {"type": "object", "properties": {"command": {"type": "string"}, "payload": {"type": "object"}}}},
    {"name": "revoke_delegation", "description": "Immediately revoke sub-agent/RL control, invalidate its MCP token, stop movement, and optionally return to `lazy_mcp` standby.", "inputSchema": {"type": "object", "properties": {"stopMovement": {"type": "boolean"}, "switchMode": {"type": "string"}}}},
]


class BotAdapter:
    """Unified control & interface facade for a single bot instance."""

    def __init__(self, bot_id: str, runtime_ref: Any) -> None:
        self.bot_id = bot_id
        self.runtime = runtime_ref
        self.python_state: dict[str, Any] = {}
        self._client = httpx.AsyncClient(timeout=httpx.Timeout(20.0, connect=1.2))

    def _cfg(self) -> dict[str, Any]:
        return config_store.get_bot(self.bot_id) or {"id": self.bot_id, "port": 25580}

    def _bridge_url(self) -> str:
        port = int(self._cfg().get("port", 25580))
        return f"http://127.0.0.1:{port}"

    def _hwnd(self) -> int | None:
        pid = self.runtime.pid
        if not pid:
            return None
        return win32_driver.find_window_by_pid(pid)

    def _is_human_yielding_universal(self) -> bool:
        cfg = self._cfg()
        if cfg.get("mode") == "human_copilot" and cfg.get("human_policy") == "yield_on_human":
            hwnd = self._hwnd()
            winfo = win32_driver.get_window_info(hwnd) if hwnd else None
            if winfo and winfo.get("focused"):
                return win32_driver.get_human_idle_ms() < int(cfg.get("human_yield_ms", 1500))
        return False

    async def probe_bridge(self) -> dict[str, Any] | None:
        try:
            r = await self._client.get(f"{self._bridge_url()}/api/health", timeout=1.2)
            if r.status_code == 200:
                return r.json()
        except Exception:
            return None
        return None

    async def list_tools(self) -> list[dict[str, Any]]:
        tools = list(UNIVERSAL_TOOLS)
        # Also append federated tools from attached external MCP interfaces
        ext_list = self._cfg().get("external_interfaces") or []
        for ext in ext_list:
            name = ext.get("name", "ext")
            url = (ext.get("url") or "").strip()
            if not url:
                continue
            ext_tools = await self._fetch_external_mcp_tools(url)
            for et in ext_tools:
                tools.append({
                    "name": f"ext__{name}__{et['name']}",
                    "description": f"[External:{name}] {et.get('description', '')}",
                    "inputSchema": et.get("inputSchema", {"type": "object", "properties": {}}),
                })
        return tools

    async def _fetch_external_mcp_tools(self, url: str) -> list[dict[str, Any]]:
        try:
            r = await self._client.post(
                url,
                json={"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}},
                timeout=2.5,
            )
            if r.status_code == 200:
                data = r.json()
                return data.get("result", {}).get("tools", [])
        except Exception:
            pass
        return []

    async def call_tool(self, tool_name: str, args: dict[str, Any] | None = None) -> dict[str, Any]:
        args = args or {}

        # Federated external MCP tool routing: ext__<iface>__<tool>
        if tool_name.startswith("ext__"):
            parts = tool_name.split("__", 2)
            if len(parts) == 3:
                return await self._call_external_interface(parts[1], parts[2], args)

        # Pure Python orchestrator tools
        if tool_name == "execute_python":
            return await self._execute_python(str(args.get("code", "")))
        if tool_name == "focus_window":
            hwnd = self._hwnd()
            ok = win32_driver.focus_window(hwnd) if hwnd else False
            return {"ok": ok, "hwnd": hwnd}
        if tool_name == "list_external_interfaces":
            return await self._list_external_interfaces()
        if tool_name == "call_external_interface":
            return await self._call_external_interface(
                str(args.get("interfaceName", "")),
                str(args.get("tool", "")),
                args.get("arguments") or {},
            )
        if tool_name == "inspect_mod_jar":
            return mod_inspector.inspect_mod_jar(
                str(args.get("modId", "")),
                bot_id=self.bot_id,
                include_classes=bool(args.get("includeClasses", True)),
                class_filter=str(args.get("classFilter", "")),
                limit=int(args.get("limit", 120)),
            )
        if tool_name == "read_mod_resource":
            return mod_inspector.read_mod_resource(
                str(args.get("modId", "")),
                str(args.get("resourcePath", "")),
                bot_id=self.bot_id,
                query=str(args.get("query", "")),
                max_chars=int(args.get("maxChars", 16000)),
            )
        if tool_name == "search_mod_classes":
            return mod_inspector.search_mod_classes(
                str(args.get("query", "")),
                mod_id=str(args.get("modId", "")),
                bot_id=self.bot_id,
                search_content=bool(args.get("searchContent", True)),
                include_inner=bool(args.get("includeInner", False)),
                limit=int(args.get("limit", 40)),
            )
        if tool_name == "decompile_mod_class":
            return await mod_inspector.decompile_mod_class(
                str(args.get("className", "")),
                mod_id=str(args.get("modId", "")),
                bot_id=self.bot_id,
                method_filter=str(args.get("methodFilter", "")),
                prefer_source=bool(args.get("preferSource", True)),
                use_javap=bool(args.get("useJavap", False)),
                max_chars=int(args.get("maxChars", 24000)),
            )
        if tool_name == "explain_mod_feature":
            return await mod_inspector.explain_mod_feature(
                str(args.get("query", "")),
                mod_id=str(args.get("modId", "")),
                bot_id=self.bot_id,
                decompile_top_classes=bool(args.get("decompileTopClasses", True)),
                decompile_limit=int(args.get("decompileLimit", 2)),
                max_source_chars=int(args.get("maxSourceChars", 10000)),
            )
        if tool_name == "get_bot_logs":
            return {"ok": True, "botId": self.bot_id, "logs": self.runtime.get_logs(int(args.get("limit", 80)))}
        if tool_name == "update_bot_config":
            patch = args.get("patch") if isinstance(args.get("patch"), dict) else args
            saved = config_store.upsert_bot(self.bot_id, patch)
            return {"ok": True, "bot": saved}
        if tool_name == "start_self_iteration":
            from self_iteration import self_iteration_engine
            return await self_iteration_engine.start(self.bot_id, args.get("goal"))
        if tool_name == "stop_self_iteration":
            from self_iteration import self_iteration_engine
            return self_iteration_engine.stop(self.bot_id)
        if tool_name == "delegate_control":
            from delegation_manager import delegation_manager
            return await delegation_manager.delegate_control(
                self.bot_id,
                delegate_name=str(args.get("delegateName", "rl_agent")),
                delegate_type=str(args.get("delegateType", "mcp_token")),
                endpoint_url=str(args.get("endpointUrl", "")),
                python_code=str(args.get("pythonCode", "")),
                mode=args.get("mode"),
                step_interval_ms=int(args.get("stepIntervalMs", 250)),
                observe_entities=bool(args.get("observeEntities", True)),
                observe_screenshot=bool(args.get("observeScreenshot", False)),
                allowed_tools=args.get("allowedTools"),
                denied_tools=args.get("deniedTools"),
                params=args.get("params") if isinstance(args.get("params"), dict) else {},
                ttl_sec=int(args.get("ttlSec", 0)),
            )
        if tool_name == "get_delegation_status":
            from delegation_manager import delegation_manager
            return delegation_manager.get_status(
                self.bot_id,
                include_client_logs=bool(args.get("includeClientLogs", True)),
                log_limit=int(args.get("logLimit", 30)),
            )
        if tool_name == "send_delegation_command":
            from delegation_manager import delegation_manager
            return await delegation_manager.send_command(
                self.bot_id,
                str(args.get("command", "")),
                args.get("payload") if isinstance(args.get("payload"), dict) else {},
            )
        if tool_name == "revoke_delegation":
            from delegation_manager import delegation_manager
            return await delegation_manager.revoke_delegation(
                self.bot_id,
                stop_movement=bool(args.get("stopMovement", True)),
                switch_mode=args.get("switchMode", "lazy_mcp"),
            )

        # Mode sync updates BOTH persistent config AND live JVM bridge
        if tool_name == "set_mode":
            patch: dict[str, Any] = {}
            if "mode" in args:
                patch["mode"] = args["mode"]
            if "humanPolicy" in args:
                patch["human_policy"] = args["humanPolicy"]
            if "humanYieldMs" in args:
                patch["human_yield_ms"] = int(args["humanYieldMs"])
            if "preventMouseGrab" in args:
                patch["prevent_mouse_grab"] = bool(args["preventMouseGrab"])
            if "backgroundActive" in args:
                patch["background_active"] = bool(args["backgroundActive"])
            if patch:
                config_store.upsert_bot(self.bot_id, patch)

        if tool_name == "enter_standby":
            self.runtime.standby = True
            bridge_res = await self._call_jvm_bridge("enter_standby", args)
            if bridge_res is not None and not bridge_res.get("fallbackToPython"):
                bridge_res.update(self._python_status_extras())
                return bridge_res
            return {"ok": True, "standby": True, "reason": args.get("reason", "idle"), **self._python_status_extras()}

        # Try live JVM bridge first (Native NeoForge Mod OR Universal JVM Agent)
        bridge_res = await self._call_jvm_bridge(tool_name, args)
        if bridge_res is not None and not bridge_res.get("fallbackToPython"):
            # Enrich get_status with Python runtime & Win32 window info
            if tool_name == "get_status":
                bridge_res.update(self._python_status_extras())
            return bridge_res

        # Universal Python Fallback (works on ANY MC version & loader without any mod!)
        return await self._python_fallback(tool_name, args)

    async def _call_jvm_bridge(self, tool_name: str, args: dict[str, Any]) -> dict[str, Any] | None:
        # Fail fast if bridge isn't known online so unresponsive ports never stall the MCP/UI
        if self.runtime.bridge_online:
            req_timeout = 25.0 if tool_name in ("execute_code", "capture_screenshot") else 8.0
        else:
            req_timeout = 1.0
        try:
            r = await self._client.post(f"{self._bridge_url()}/api/call/{tool_name}", json=args, timeout=req_timeout)
            if r.status_code == 200:
                self.runtime.bridge_online = True
                return r.json()
        except Exception:
            self.runtime.bridge_online = False
            return None
        return None

    def _python_status_extras(self) -> dict[str, Any]:
        cfg = self._cfg()
        hwnd = self._hwnd()
        return {
            "running": self.runtime.is_running,
            "pid": self.runtime.pid,
            "effectiveAdapter": self.runtime.effective_adapter,
            "mcLoader": self.runtime.mc_info.get("loader"),
            "mcVersion": self.runtime.mc_info.get("mc_version"),
            "window": win32_driver.get_window_info(hwnd) if hwnd else None,
            "osHumanIdleMs": win32_driver.get_human_idle_ms(),
            "configuredMode": cfg.get("mode"),
            "configuredHumanPolicy": cfg.get("human_policy"),
        }

    async def _python_fallback(self, tool_name: str, args: dict[str, Any]) -> dict[str, Any]:
        cfg = self._cfg()
        game_dir = config_store.effective_game_dir(cfg)
        mc_info = mc_scanner.resolve_mc_paths(game_dir)
        hwnd = self._hwnd()

        if tool_name in ("get_status", "set_mode"):
            return {
                "ok": True,
                "backend": "python_universal_driver",
                "botId": self.bot_id,
                "port": cfg.get("port"),
                "mode": cfg.get("mode"),
                "humanPolicy": cfg.get("human_policy"),
                "humanYieldMs": cfg.get("human_yield_ms"),
                "inGame": bool(hwnd),
                **self._python_status_extras(),
            }

        if tool_name == "capture_screenshot":
            if not hwnd:
                return {"ok": False, "error": "Minecraft window not found (is the bot launched?)"}
            return await asyncio.to_thread(
                win32_driver.capture_window_screenshot,
                hwnd,
                int(args.get("maxWidth", 854)),
                int(args.get("maxHeight", 480)),
            )

        if tool_name == "list_mods":
            mods = mc_scanner.scan_mods_directory(mc_info.get("mods_dir"))
            q = str(args.get("query", "")).strip().lower()
            if q:
                mods = [m for m in mods if q in (m["mod_id"] + " " + m["name"] + " " + m["description"]).lower()]
            return {"ok": True, "source": "python_jar_scanner", "count": len(mods), "mods": mods}

        if tool_name == "query_registry":
            reg = str(args.get("registry", "all"))
            if reg == "list_registries":
                return {
                    "ok": True,
                    "source": "python_jar_scanner",
                    "builtinRegistries": [
                        {"id": "item", "source": "static_jar"},
                        {"id": "block", "source": "static_jar"},
                        {"id": "entity_type", "source": "static_jar"},
                        {"id": "keybindings", "source": "static_jar"},
                        {"id": "mob_effect", "source": "static_jar"},
                        {"id": "recipe", "source": "static_jar"},
                    ],
                    "dynamicRegistries": [],
                }
            return await asyncio.to_thread(
                mc_scanner.extract_static_mod_catalog,
                mc_info.get("mods_dir"),
                reg,
                args.get("modId"),
                args.get("query"),
                int(args.get("limit", 120)),
            )

        if tool_name == "list_keybindings":
            cat = await asyncio.to_thread(
                mc_scanner.extract_static_mod_catalog,
                mc_info.get("mods_dir"),
                "key",
                None,
                args.get("query"),
                200,
            )
            return {"ok": True, "source": "python_jar_scanner", "count": len(cat["entries"]), "keybindings": cat["entries"]}

        if tool_name == "get_chat_history":
            limit = int(args.get("limit", 40))
            return {"ok": True, "source": "log_tail", "messages": self.runtime.get_chat_lines(limit)}

        if tool_name == "join_singleplayer":
            saves = mc_scanner.list_saves(mc_info.get("saves_dir"))
            return {"ok": True, "source": "python_scanner", "worlds": saves}

        # Universal Win32 control actions (respecting human_copilot yield policy!)
        if self._is_human_yielding_universal():
            return {"ok": True, "yieldedToHuman": True, "reason": "Human input detected within yield window"}

        if tool_name == "trigger_keybind":
            key_name = str(args.get("keyName", ""))
            action = str(args.get("action", "click"))
            dur_ms = int(args.get("durationTicks", 2)) * 50
            return await asyncio.to_thread(win32_driver.send_key, hwnd or 0, key_name, action, dur_ms)

        if tool_name == "set_movement":
            fwd = float(args.get("forward", 0))
            strafe = float(args.get("strafe", 0))
            dur_ms = max(100, int(args.get("durationTicks", 20)) * 50)
            key = "w" if fwd > 0.1 else ("s" if fwd < -0.1 else ("a" if strafe > 0.1 else ("d" if strafe < -0.1 else "space")))
            return await asyncio.to_thread(win32_driver.send_key, hwnd or 0, key, "hold", dur_ms)

        if tool_name == "attack":
            return await asyncio.to_thread(win32_driver.send_mouse_click, hwnd or 0, "left", None, None, 60)

        if tool_name == "use_item":
            hold_ms = max(60, int(args.get("holdTicks", 1)) * 50)
            return await asyncio.to_thread(win32_driver.send_mouse_click, hwnd or 0, "right", None, None, hold_ms)

        if tool_name == "select_hotbar":
            slot = int(args.get("slot", 0))
            key = str(max(1, min(9, slot + 1)))
            return await asyncio.to_thread(win32_driver.send_key, hwnd or 0, key, "click", 60)

        if tool_name == "send_chat":
            msg = str(args.get("message", ""))
            if not hwnd:
                return {"ok": False, "error": "Minecraft window not found"}
            def _do_chat() -> dict[str, Any]:
                win32_driver.send_key(hwnd, "t", "click", 50)
                time.sleep(0.15)
                win32_driver.type_text(hwnd, msg)
                time.sleep(0.05)
                win32_driver.send_key(hwnd, "enter", "click", 50)
                return {"ok": True, "driver": "win32", "sent": msg}
            return await asyncio.to_thread(_do_chat)

        if tool_name == "screen_action":
            act = str(args.get("action", "")).lower()
            if act == "close":
                return await asyncio.to_thread(win32_driver.send_key, hwnd or 0, "esc", "click", 60)
            if act == "click_xy":
                return await asyncio.to_thread(win32_driver.send_mouse_click, hwnd or 0, "left", args.get("x"), args.get("y"), 60)
            if act == "type_text":
                return await asyncio.to_thread(win32_driver.type_text, hwnd or 0, str(args.get("text", "")))

        return {
            "ok": False,
            "error": f"Tool '{tool_name}' requires the live JVM bridge (launch the bot with adapter_mode=auto/neoforge_mod/universal_agent).",
            "bridgeUrl": self._bridge_url(),
            "running": self.runtime.is_running,
        }

    async def _list_external_interfaces(self) -> dict[str, Any]:
        ext_list = self._cfg().get("external_interfaces") or []
        results = []
        for ext in ext_list:
            name = ext.get("name", "unnamed")
            url = (ext.get("url") or "").strip()
            tools = await self._fetch_external_mcp_tools(url) if url else []
            results.append({
                "name": name,
                "url": url,
                "online": len(tools) > 0,
                "toolCount": len(tools),
                "tools": [t.get("name") for t in tools[:50]],
            })
        return {"ok": True, "interfaces": results}

    async def _call_external_interface(self, iface_name: str, tool: str, arguments: dict[str, Any]) -> dict[str, Any]:
        ext_list = self._cfg().get("external_interfaces") or []
        target = next((e for e in ext_list if e.get("name") == iface_name), None)
        if not target or not target.get("url"):
            return {"ok": False, "error": f"External interface not found: {iface_name}"}
        try:
            r = await self._client.post(
                target["url"],
                json={
                    "jsonrpc": "2.0",
                    "id": int(time.time() * 1000),
                    "method": "tools/call",
                    "params": {"name": tool, "arguments": arguments},
                },
                timeout=20.0,
            )
            return {"ok": r.status_code == 200, "status": r.status_code, "response": r.json()}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    async def _execute_python(self, code: str) -> dict[str, Any]:
        """Execute user/AI Python snippet with full access to bot tools, Win32, mod scanner, and persistent state."""
        if not code.strip():
            return {"ok": False, "error": "Python code is empty"}
        t0 = time.time()
        loop = asyncio.get_running_loop()

        def call_sync(tool: str, args: dict[str, Any] | None = None) -> dict[str, Any]:
            fut = asyncio.run_coroutine_threadsafe(self.call_tool(tool, args or {}), loop)
            return fut.result(timeout=25)

        def _run() -> dict[str, Any]:
            stdout_buf = io.StringIO()
            env: dict[str, Any] = {
                "bot_id": self.bot_id,
                "bot_cfg": self._cfg(),
                "hwnd": self._hwnd(),
                "call": call_sync,
                "win32": win32_driver,
                "scanner": mc_scanner,
                "state": self.python_state,
                "result": None,
            }
            try:
                with contextlib.redirect_stdout(stdout_buf):
                    exec(compile(code, "<mcvp_python>", "exec"), env, env)
                return {
                    "ok": True,
                    "result": env.get("result"),
                    "stdout": stdout_buf.getvalue(),
                    "durationMs": int((time.time() - t0) * 1000),
                }
            except Exception as exc:
                return {
                    "ok": False,
                    "error": str(exc),
                    "traceback": traceback.format_exc()[-3000:],
                    "stdout": stdout_buf.getvalue(),
                    "durationMs": int((time.time() - t0) * 1000),
                }

        return await asyncio.to_thread(_run)
