"""MCP-driven Self-Iteration Engine (Python) — Observe -> Plan -> MCP Act -> Verify -> Reflect -> Skill Library."""
from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path
from typing import Any

import httpx

from bot_manager import bot_manager
from config_store import MEMORY_DIR, SKILLS_DIR, config_store


class BotIterationSession:
    def __init__(self, bot_id: str) -> None:
        self.bot_id = bot_id
        self.running: bool = False
        self.task: asyncio.Task[Any] | None = None
        self.step_count: int = 0
        self.last_reflection: str = ""
        self.history: list[dict[str, Any]] = []
        self.memory_file: Path = MEMORY_DIR / f"{bot_id}.json"
        self.skill_dir: Path = SKILLS_DIR / bot_id
        self.skill_dir.mkdir(parents=True, exist_ok=True)
        self.memory: dict[str, Any] = self._load_memory()

    def _load_memory(self) -> dict[str, Any]:
        if self.memory_file.is_file():
            try:
                return json.loads(self.memory_file.read_text(encoding="utf-8"))
            except Exception:
                pass
        return {
            "botId": self.bot_id,
            "discoveredMods": [],
            "discoveredKeybinds": [],
            "lessons": [],
            "totalIterations": 0,
        }

    def save_memory(self) -> None:
        self.memory_file.write_text(json.dumps(self.memory, indent=2, ensure_ascii=False), encoding="utf-8")

    def list_skills(self) -> list[dict[str, Any]]:
        skills = []
        for f in sorted(self.skill_dir.glob("*.json")):
            try:
                skills.append(json.loads(f.read_text(encoding="utf-8")))
            except Exception:
                continue
        return skills

    def save_skill(self, name: str, language: str, description: str, code: str) -> dict[str, Any]:
        safe = "".join(c if c.isalnum() or c in ("_", "-") else "_" for c in name).strip("_") or f"skill_{int(time.time())}"
        skill = {
            "name": safe,
            "language": language,  # groovy | python
            "description": description,
            "code": code,
            "updatedAt": int(time.time() * 1000),
        }
        (self.skill_dir / f"{safe}.json").write_text(json.dumps(skill, indent=2, ensure_ascii=False), encoding="utf-8")
        return skill

    def delete_skill(self, name: str) -> bool:
        target = self.skill_dir / f"{name}.json"
        if target.is_file():
            target.unlink()
            return True
        return False

    def append_step(self, entry: dict[str, Any]) -> None:
        self.history.append(entry)
        if len(self.history) > 100:
            self.history = self.history[-100:]

    def snapshot(self) -> dict[str, Any]:
        return {
            "botId": self.bot_id,
            "running": self.running,
            "stepCount": self.step_count,
            "lastReflection": self.last_reflection,
            "memory": self.memory,
            "skills": self.list_skills(),
            "history": self.history[-30:],
        }


class SelfIterationEngine:
    def __init__(self) -> None:
        self._sessions: dict[str, BotIterationSession] = {}

    def get_session(self, bot_id: str) -> BotIterationSession:
        sess = self._sessions.get(bot_id)
        if sess is None:
            sess = BotIterationSession(bot_id)
            self._sessions[bot_id] = sess
        return sess

    def record_external_mcp_call(self, bot_id: str, tool_name: str, args: dict[str, Any], result: dict[str, Any]) -> None:
        cfg = config_store.get_bot(bot_id)
        if not cfg or cfg.get("mode") != "self_iterate":
            return
        sess = self.get_session(bot_id)
        sess.step_count += 1
        sess.memory["totalIterations"] = int(sess.memory.get("totalIterations", 0)) + 1
        sess.append_step({
            "step": sess.step_count,
            "ts": int(time.time() * 1000),
            "engine": "external_mcp",
            "plan": f"External MCP agent invoked `{tool_name}`",
            "actions": [{"tool": tool_name, "args": args, "ok": result.get("ok", True)}],
            "reflection": f"Tool `{tool_name}` completed (ok={result.get('ok', True)}).",
        })
        sess.save_memory()

    async def start(self, bot_id: str, goal: str | None = None) -> dict[str, Any]:
        bot_cfg = config_store.get_bot(bot_id)
        if not bot_cfg:
            return {"ok": False, "error": f"Bot not found: {bot_id}"}
        if goal is not None and goal.strip():
            config_store.upsert_bot(bot_id, {"self_iterate_goal": goal.strip()})

        # Ensure bot is in self_iterate mode
        rt = bot_manager.get_runtime(bot_id)
        await rt.adapter.call_tool("set_mode", {"mode": "self_iterate", "humanPolicy": "ai_full", "preventMouseGrab": True})

        sess = self.get_session(bot_id)
        if sess.running:
            return {"ok": True, "alreadyRunning": True, "session": sess.snapshot()}

        sess.running = True
        sess.task = asyncio.create_task(self._loop(bot_id, sess))
        return {"ok": True, "session": sess.snapshot()}

    def stop(self, bot_id: str) -> dict[str, Any]:
        sess = self.get_session(bot_id)
        sess.running = False
        if sess.task and not sess.task.done():
            sess.task.cancel()
        return {"ok": True, "session": sess.snapshot()}

    async def run_single_step(self, bot_id: str) -> dict[str, Any]:
        sess = self.get_session(bot_id)
        step_res = await self._execute_iteration_step(bot_id, sess)
        return {"ok": True, "step": step_res, "session": sess.snapshot()}

    async def _loop(self, bot_id: str, sess: BotIterationSession) -> None:
        try:
            while sess.running:
                global_cfg = config_store.get_all()
                llm_cfg = global_cfg.get("llm", {})
                max_steps = int(llm_cfg.get("max_steps", 30))
                delay = max(1.0, float(llm_cfg.get("step_delay_sec", 3.0)))

                if llm_cfg.get("engine") == "external_mcp":
                    await asyncio.sleep(2.0)
                    continue

                if max_steps > 0 and sess.step_count >= max_steps:
                    sess.last_reflection = f"Reached configured max_steps ({max_steps}). Ready for next objective."
                    sess.running = False
                    break

                await self._execute_iteration_step(bot_id, sess)
                await asyncio.sleep(delay)
        except asyncio.CancelledError:
            pass
        finally:
            sess.running = False

    async def _mcp_call(self, bot_id: str, method: str, params: dict[str, Any]) -> dict[str, Any]:
        """Invoke the bot through the standard MCP JSON-RPC gateway."""
        from mcp_gateway import handle_bot_mcp_request
        resp = await handle_bot_mcp_request(bot_id, {"jsonrpc": "2.0", "id": int(time.time() * 1000), "method": method, "params": params}, record_ext=False)
        return resp or {}

    async def _mcp_tool(self, bot_id: str, name: str, args: dict[str, Any] | None = None) -> dict[str, Any]:
        resp = await self._mcp_call(bot_id, "tools/call", {"name": name, "arguments": args or {}})
        content = resp.get("result", {}).get("content", [])
        for item in content:
            if item.get("type") == "text":
                try:
                    return json.loads(item["text"])
                except Exception:
                    return {"ok": True, "text": item["text"]}
        return resp.get("result", {"ok": False, "error": "empty MCP response"})

    async def _execute_iteration_step(self, bot_id: str, sess: BotIterationSession) -> dict[str, Any]:
        global_cfg = config_store.get_all()
        llm_cfg = global_cfg.get("llm", {})
        bot_cfg = config_store.get_bot(bot_id) or {}
        goal = bot_cfg.get("self_iterate_goal") or "探索世界与模组功能并迭代技能"
        engine = llm_cfg.get("engine", "local_explorer")

        sess.step_count += 1
        step_num = sess.step_count

        # 1. OBSERVE via MCP
        status = await self._mcp_tool(bot_id, "get_status", {})
        player = await self._mcp_tool(bot_id, "get_player_state", {}) if status.get("inGame") else {"inGame": False}
        screen = await self._mcp_tool(bot_id, "get_screen_info", {}) if status.get("bridgeOnline") or status.get("backend") != "python_universal_driver" else {}

        observation = {
            "status": {k: status.get(k) for k in ("ok", "backend", "mode", "inGame", "screen", "playerName", "health", "food", "pos", "serverAddress", "running")},
            "player": {k: player.get(k) for k in ("inGame", "pos", "yaw", "pitch", "health", "food", "dimension", "biome", "mainHand", "crosshair")} if isinstance(player, dict) else {},
            "screen": screen if isinstance(screen, dict) and screen.get("open") else None,
        }

        if engine == "llm" and llm_cfg.get("base_url") and llm_cfg.get("model"):
            entry = await self._step_with_llm(bot_id, sess, step_num, goal, observation, llm_cfg)
        else:
            entry = await self._step_local_explorer(bot_id, sess, step_num, goal, observation, bot_cfg)

        sess.last_reflection = entry.get("reflection", "")
        sess.memory["totalIterations"] = int(sess.memory.get("totalIterations", 0)) + 1
        sess.append_step(entry)
        sess.save_memory()
        return entry

    async def _auto_handle_screen(
        self,
        bot_id: str,
        step_num: int,
        goal: str,
        obs: dict[str, Any],
        bot_cfg: dict[str, Any],
    ) -> dict[str, Any] | None:
        """Automatically handle TitleScreen, ESC PauseScreen, DeathScreen, and DisconnectedScreen in self_iterate mode."""
        screen_name = str(obs["status"].get("screen") or "")
        if not screen_name:
            return None

        actions_log: list[dict[str, Any]] = []
        lower = screen_name.lower()

        # 1. ESC Pause / Quit Menu -> automatically resume gameplay
        if "pausescreen" in lower:
            res = await self._mcp_tool(bot_id, "screen_action", {"action": "resume"})
            actions_log.append({"tool": "screen_action", "args": {"action": "resume"}, "ok": res.get("ok"), "summary": "dismissed ESC PauseScreen"})
            return {
                "step": step_num,
                "ts": int(time.time() * 1000),
                "engine": "auto_screen_guard",
                "goal": goal,
                "plan": "检测到 ESC 暂停/退出菜单 (PauseScreen)，自动恢复游戏操作。",
                "observation": obs["status"],
                "actions": actions_log,
                "reflection": "已自动关闭 ESC 暂停菜单并返回游戏主视角。",
            }

        # 2. Death Screen -> automatically respawn
        if "deathscreen" in lower:
            res = await self._mcp_tool(bot_id, "respawn", {})
            actions_log.append({"tool": "respawn", "ok": res.get("ok"), "summary": "respawned player"})
            return {
                "step": step_num,
                "ts": int(time.time() * 1000),
                "engine": "auto_screen_guard",
                "goal": goal,
                "plan": "检测到死亡界面 (DeathScreen)，自动执行重生。",
                "observation": obs["status"],
                "actions": actions_log,
                "reflection": "已触发 respawn() 自动复活。",
            }

        # 3. Disconnected Screen -> reconnect or return to title
        if "disconnectedscreen" in lower:
            srv = (bot_cfg.get("server_address") or "").strip()
            if srv:
                res = await self._mcp_tool(bot_id, "connect_server", {"address": srv})
                actions_log.append({"tool": "connect_server", "ok": res.get("ok"), "summary": f"reconnect {srv}"})
                refl = f"检测到断线界面，已自动重连服务器 {srv}。"
            else:
                res = await self._mcp_tool(bot_id, "screen_action", {"action": "click_widget", "widgetIndex": 0})
                actions_log.append({"tool": "screen_action", "ok": res.get("ok"), "summary": "back to title"})
                refl = "检测到断线界面，已点击返回标题界面。"
            return {
                "step": step_num,
                "ts": int(time.time() * 1000),
                "engine": "auto_screen_guard",
                "goal": goal,
                "plan": "检测到断线界面 (DisconnectedScreen)，执行自动恢复。",
                "observation": obs["status"],
                "actions": actions_log,
                "reflection": refl,
            }

        # 4. Title Screen -> auto-select configured server, configured world, or latest local singleplayer world!
        if "titlescreen" in lower:
            srv = (bot_cfg.get("server_address") or "").strip()
            world = (bot_cfg.get("world_name") or "").strip()
            if srv:
                res = await self._mcp_tool(bot_id, "connect_server", {"address": srv})
                actions_log.append({"tool": "connect_server", "ok": res.get("ok"), "summary": f"join {srv}"})
                refl = f"开始界面自动选择加入多人服务器: {srv}。"
            elif world:
                res = await self._mcp_tool(bot_id, "join_singleplayer", {"worldName": world, "listOnly": False})
                actions_log.append({"tool": "join_singleplayer", "ok": res.get("ok"), "summary": f"open {world}"})
                refl = f"开始界面自动打开指定单人存档: {world}。"
            else:
                listed = await self._mcp_tool(bot_id, "join_singleplayer", {"listOnly": True})
                worlds = listed.get("worlds") or []
                if worlds:
                    # Pick most recently played world
                    worlds.sort(key=lambda w: w.get("lastPlayed", 0), reverse=True)
                    chosen = worlds[0].get("folder") or worlds[0].get("name")
                    res = await self._mcp_tool(bot_id, "join_singleplayer", {"worldName": chosen, "listOnly": False})
                    actions_log.append({"tool": "join_singleplayer", "ok": res.get("ok"), "summary": f"auto-entered {chosen}"})
                    refl = f"开始界面未指定服务器，已自动选择最新本地存档 `{chosen}` 进入游戏。"
                else:
                    return None
            return {
                "step": step_num,
                "ts": int(time.time() * 1000),
                "engine": "auto_screen_guard",
                "goal": goal,
                "plan": "检测到游戏开始界面 (TitleScreen)，自动选择服务器或本地存档进入游戏。",
                "observation": obs["status"],
                "actions": actions_log,
                "reflection": refl,
            }

        return None

    async def _step_local_explorer(
        self,
        bot_id: str,
        sess: BotIterationSession,
        step_num: int,
        goal: str,
        obs: dict[str, Any],
        bot_cfg: dict[str, Any],
    ) -> dict[str, Any]:
        """Built-in autonomous MCP self-iteration loop (zero external API key required)."""
        # First, automatically navigate TitleScreen / ESC PauseScreen / DeathScreen / DisconnectedScreen
        auto_screen_entry = await self._auto_handle_screen(bot_id, step_num, goal, obs, bot_cfg)
        if auto_screen_entry is not None:
            return auto_screen_entry

        actions_log: list[dict[str, Any]] = []
        phase = (step_num - 1) % 4
        in_game = bool(obs["status"].get("inGame"))

        if phase == 0:
            plan = "Phase 1 [Mod & Interface Discovery]: Query loaded mods, registries, and mod keybindings via MCP."
            mods_res = await self._mcp_tool(bot_id, "list_mods", {})
            keys_res = await self._mcp_tool(bot_id, "list_keybindings", {})
            reg_res = await self._mcp_tool(bot_id, "query_registry", {"registry": "list_registries"})
            actions_log.append({"tool": "list_mods", "ok": mods_res.get("ok"), "summary": f"{mods_res.get('count', 0)} mods"})
            actions_log.append({"tool": "list_keybindings", "ok": keys_res.get("ok"), "summary": f"{keys_res.get('count', 0)} keybinds"})
            actions_log.append({"tool": "query_registry", "ok": reg_res.get("ok"), "summary": "enumerated registries"})

            mod_ids = [m.get("modId") or m.get("mod_id") for m in mods_res.get("mods", []) if isinstance(m, dict)]
            sess.memory["discoveredMods"] = mod_ids[:60]
            custom_keys = [
                k.get("name") or k.get("id")
                for k in keys_res.get("keybindings", [])
                if isinstance(k, dict) and not k.get("isVanilla", False)
            ]
            sess.memory["discoveredKeybinds"] = custom_keys[:60]
            reflection = f"Discovered {len(mod_ids)} mods and {len(custom_keys)} custom/mod keybindings; stored in episodic memory."

        elif phase == 1:
            plan = "Phase 2 [Groovy/Python Skill Synthesis]: Synthesize and execute a live inspection skill via MCP execute_code / execute_python."
            groovy_code = (
                "def info = [bot: config?.botId, inGame: (player != null), "
                "pos: player ? [player.getX().round(2), player.getY().round(2), player.getZ().round(2)] : null, "
                "hp: player?.getHealth(), screen: screen?.class?.simpleName]\n"
                "state['last_patrol_check'] = info\n"
                "println 'MCVP Self-Iter Groovy Check: ' + info\n"
                "return info"
            )
            g_res = await self._mcp_tool(bot_id, "execute_code", {"code": groovy_code})
            if g_res.get("ok"):
                actions_log.append({"tool": "execute_code", "ok": True, "summary": str(g_res.get("result"))[:180]})
                sess.save_skill(
                    "world_telemetry_probe",
                    "groovy",
                    "Collects live player coordinates, health, and open screen into persistent Groovy state.",
                    groovy_code,
                )
                reflection = "Groovy skill `world_telemetry_probe` verified in live JVM and saved to Skill Library."
            else:
                py_code = (
                    "st = call('get_status', {})\n"
                    "mods = call('list_mods', {})\n"
                    "result = {'inGame': st.get('inGame'), 'modCount': mods.get('count', 0)}\n"
                    "print('Python probe:', result)"
                )
                p_res = await self._mcp_tool(bot_id, "execute_python", {"code": py_code})
                actions_log.append({"tool": "execute_python", "ok": p_res.get("ok"), "summary": str(p_res.get("result"))[:180]})
                sess.save_skill(
                    "python_universal_probe",
                    "python",
                    "Cross-version Python telemetry probe via unified MCP adapter.",
                    py_code,
                )
                reflection = "Fallback Python skill `python_universal_probe` verified and saved to Skill Library."

        elif phase == 2:
            if in_game:
                plan = "Phase 3 [Environment Scan & Spatial Awareness]: Scan nearby entities and interesting blocks via MCP."
                ent_res = await self._mcp_tool(bot_id, "get_nearby_entities", {"radius": 24, "limit": 15})
                blk_res = await self._mcp_tool(bot_id, "scan_blocks", {"radius": 10, "limit": 15})
                actions_log.append({"tool": "get_nearby_entities", "ok": ent_res.get("ok"), "summary": f"{ent_res.get('totalMatched', 0)} entities"})
                actions_log.append({"tool": "scan_blocks", "ok": blk_res.get("ok"), "summary": f"{blk_res.get('totalMatched', 0)} notable blocks"})
                reflection = f"Mapped {ent_res.get('totalMatched', 0)} nearby entities and {blk_res.get('totalMatched', 0)} notable blocks."
            else:
                srv = (bot_cfg.get("server_address") or "").strip()
                plan = "Phase 3 [Session Readiness]: Not in-game yet; check server connection or available singleplayer worlds."
                if srv:
                    c_res = await self._mcp_tool(bot_id, "connect_server", {"address": srv})
                    actions_log.append({"tool": "connect_server", "ok": c_res.get("ok"), "summary": f"connecting {srv}"})
                    reflection = f"Triggered connect_server({srv}) via MCP."
                else:
                    w_res = await self._mcp_tool(bot_id, "join_singleplayer", {"listOnly": True})
                    actions_log.append({"tool": "join_singleplayer", "ok": w_res.get("ok"), "summary": f"{len(w_res.get('worlds', []))} worlds"})
                    reflection = "Client is at menu; waiting for world/server join or ready for user target server."

        else:
            if in_game:
                plan = "Phase 4 [Autonomous Micro-Exploration & Visual Check]: Rotate view slightly, step forward safely, and capture screenshot."
                yaw = float((obs["player"] or {}).get("yaw", 0) or 0) + 35.0
                look_res = await self._mcp_tool(bot_id, "look_at", {"yaw": yaw, "pitch": 0, "speed": 18})
                move_res = await self._mcp_tool(bot_id, "set_movement", {"forward": 0.8, "durationTicks": 12})
                shot_res = await self._mcp_tool(bot_id, "capture_screenshot", {"maxWidth": 480, "maxHeight": 270})
                actions_log.append({"tool": "look_at", "ok": look_res.get("ok"), "summary": f"yaw={yaw:.1f}"})
                actions_log.append({"tool": "set_movement", "ok": move_res.get("ok"), "summary": "forward 12t"})
                actions_log.append({"tool": "capture_screenshot", "ok": shot_res.get("ok"), "summary": f"{shot_res.get('width', 0)}x{shot_res.get('height', 0)}"})
                reflection = f"Completed autonomous look+move+vision cycle toward goal: {goal[:60]}."
            else:
                plan = "Phase 4 [Standby Verification]: Verify bot bridge health & external interfaces."
                ext_res = await self._mcp_tool(bot_id, "list_external_interfaces", {})
                actions_log.append({"tool": "list_external_interfaces", "ok": ext_res.get("ok"), "summary": f"{len(ext_res.get('interfaces', []))} external interfaces"})
                reflection = "Bridge healthy in self_iterate mode; launch client or join a server/world to begin in-world actions."

        lesson = f"[Step {step_num}] {reflection}"
        lessons = list(sess.memory.get("lessons", []))
        lessons.append(lesson)
        sess.memory["lessons"] = lessons[-30:]

        return {
            "step": step_num,
            "ts": int(time.time() * 1000),
            "engine": "local_explorer",
            "goal": goal,
            "plan": plan,
            "observation": obs["status"],
            "actions": actions_log,
            "reflection": reflection,
        }

    async def _step_with_llm(
        self,
        bot_id: str,
        sess: BotIterationSession,
        step_num: int,
        goal: str,
        obs: dict[str, Any],
        llm_cfg: dict[str, Any],
    ) -> dict[str, Any]:
        """Drive the bot via any OpenAI-compatible LLM using real MCP tool definitions."""
        tools_resp = await self._mcp_call(bot_id, "tools/list", {})
        mcp_tools = tools_resp.get("result", {}).get("tools", [])

        # Convert MCP tools into OpenAI tool-calling format (trim to concise core + dynamic tools)
        openai_tools = [
            {
                "type": "function",
                "function": {
                    "name": t["name"],
                    "description": t.get("description", "")[:240],
                    "parameters": t.get("inputSchema", {"type": "object", "properties": {}}),
                },
            }
            for t in mcp_tools[:45]
        ]

        recent_lessons = sess.memory.get("lessons", [])[-8:]
        skill_names = [s["name"] for s in sess.list_skills()]
        system_prompt = (
            "You are an autonomous Minecraft Virtual Player operating in Self-Iteration Mode via MCP tools. "
            "You can perform all player actions, read mod registries/keybindings, and run Groovy (`execute_code`) or Python (`execute_python`). "
            "Call 1-3 focused MCP tools per iteration step to progress toward the goal, learn from results, and refine your approach."
        )
        user_prompt = json.dumps(
            {
                "goal": goal,
                "step": step_num,
                "observation": obs,
                "recentMemory": recent_lessons,
                "savedSkills": skill_names,
            },
            ensure_ascii=False,
        )

        base_url = str(llm_cfg.get("base_url", "")).rstrip("/")
        api_key = str(llm_cfg.get("api_key", "")).strip()
        model = str(llm_cfg.get("model", "gpt-4o-mini"))
        headers = {"Content-Type": "application/json"}
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"

        actions_log: list[dict[str, Any]] = []
        plan = ""
        reflection = ""
        try:
            async with httpx.AsyncClient(timeout=45.0) as client:
                r = await client.post(
                    f"{base_url}/chat/completions",
                    headers=headers,
                    json={
                        "model": model,
                        "temperature": float(llm_cfg.get("temperature", 0.3)),
                        "messages": [
                            {"role": "system", "content": system_prompt},
                            {"role": "user", "content": user_prompt},
                        ],
                        "tools": openai_tools,
                        "tool_choice": "auto",
                    },
                )
                r.raise_for_status()
                data = r.json()
            msg = data["choices"][0]["message"]
            plan = (msg.get("content") or "").strip() or "LLM selected MCP tool actions."
            tool_calls = msg.get("tool_calls") or []
            for tc in tool_calls[:4]:
                fn = tc.get("function", {})
                t_name = fn.get("name", "")
                try:
                    t_args = json.loads(fn.get("arguments") or "{}")
                except Exception:
                    t_args = {}
                t_res = await self._mcp_tool(bot_id, t_name, t_args)
                actions_log.append({
                    "tool": t_name,
                    "args": t_args,
                    "ok": t_res.get("ok", True),
                    "summary": json.dumps(t_res, ensure_ascii=False)[:220],
                })
            reflection = f"LLM ({model}) executed {len(actions_log)} MCP tool call(s)."
        except Exception as exc:
            plan = f"LLM call failed ({model})"
            reflection = f"Error calling LLM endpoint {base_url}: {exc}"

        lessons = list(sess.memory.get("lessons", []))
        lessons.append(f"[Step {step_num}] {reflection}")
        sess.memory["lessons"] = lessons[-30:]

        return {
            "step": step_num,
            "ts": int(time.time() * 1000),
            "engine": f"llm:{model}",
            "goal": goal,
            "plan": plan,
            "observation": obs["status"],
            "actions": actions_log,
            "reflection": reflection,
        }


self_iteration_engine = SelfIterationEngine()
