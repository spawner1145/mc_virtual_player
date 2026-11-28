"""Multi-instance Bot Fleet Manager (Python)."""
from __future__ import annotations

import asyncio
import collections
import re
import subprocess
import threading
import time
from typing import Any

import mc_launcher
import win32_driver
from bot_adapter import BotAdapter
from config_store import config_store

CHAT_LOG_RE = re.compile(r"\[CHAT\]\s*(.+)$")


class BotRuntime:
    def __init__(self, bot_id: str) -> None:
        self.bot_id = bot_id
        self.process: subprocess.Popen[str] | None = None
        self.pid: int | None = None
        self.started_at: float | None = None
        self.effective_adapter: str = "idle"
        self.instance_dir: str = ""
        self.mc_info: dict[str, Any] = {}
        self.bridge_online: bool = False
        self.last_status: dict[str, Any] = {}
        self.last_mcp_call_ts: float | None = None
        self.last_mcp_tool: str | None = None
        self.standby: bool = True
        self.logs: collections.deque[dict[str, Any]] = collections.deque(maxlen=400)
        self.chat_lines: collections.deque[dict[str, Any]] = collections.deque(maxlen=200)
        self._chat_seq = 0
        self.adapter = BotAdapter(bot_id, self)

    @property
    def is_running(self) -> bool:
        return self.process is not None and self.process.poll() is None

    def append_log(self, stream: str, line: str) -> None:
        ts = int(time.time() * 1000)
        self.logs.append({"ts": ts, "stream": stream, "text": line})
        m = CHAT_LOG_RE.search(line)
        if m:
            self._chat_seq += 1
            self.chat_lines.append({"id": self._chat_seq, "timestampMs": ts, "source": "log", "message": m.group(1)})

    def get_logs(self, limit: int = 120) -> list[dict[str, Any]]:
        return list(self.logs)[-max(1, min(400, limit)):]

    def get_chat_lines(self, limit: int = 40) -> list[dict[str, Any]]:
        return list(self.chat_lines)[-max(1, min(200, limit)):]


class BotManager:
    def __init__(self) -> None:
        self._runtimes: dict[str, BotRuntime] = {}
        self._poll_task: asyncio.Task[Any] | None = None

    def get_runtime(self, bot_id: str) -> BotRuntime:
        rt = self._runtimes.get(bot_id)
        if rt is None:
            rt = BotRuntime(bot_id)
            self._runtimes[bot_id] = rt
        return rt

    async def start_background_poller(self) -> None:
        if self._poll_task is None or self._poll_task.done():
            self._poll_task = asyncio.create_task(self._poll_loop())

    async def _poll_loop(self) -> None:
        while True:
            try:
                for bot_cfg in config_store.list_bots():
                    rt = self.get_runtime(bot_cfg["id"])
                    if rt.is_running:
                        health = await rt.adapter.probe_bridge()
                        rt.bridge_online = bool(health and health.get("ok"))
                        if rt.bridge_online:
                            st = await rt.adapter.call_tool("get_status", {})
                            if st.get("ok"):
                                rt.last_status = st
                    else:
                        # Still probe in case an external MC client is already listening on this port!
                        health = await rt.adapter.probe_bridge()
                        rt.bridge_online = bool(health and health.get("ok"))
                        if rt.bridge_online:
                            st = await rt.adapter.call_tool("get_status", {})
                            if st.get("ok"):
                                rt.last_status = st
                        else:
                            rt.last_status = {}
            except Exception:
                pass
            await asyncio.sleep(2.0)

    def launch_bot(self, bot_id: str) -> dict[str, Any]:
        bot_cfg = config_store.get_bot(bot_id)
        if not bot_cfg:
            return {"ok": False, "error": f"Bot not found: {bot_id}"}
        rt = self.get_runtime(bot_id)
        if rt.is_running:
            return {"ok": True, "alreadyRunning": True, "pid": rt.pid}

        global_cfg = config_store.get_all()
        game_dir = config_store.effective_game_dir(bot_cfg)
        java_path = global_cfg.get("java_path", "java")

        plan = mc_launcher.build_launch_command(bot_cfg, game_dir, java_path)
        rt.effective_adapter = plan["effective_adapter"]
        rt.instance_dir = plan["instance_dir"]
        rt.mc_info = plan["mc_info"]
        rt.append_log(
            "system",
            f"[MCVP] Launching {bot_id} (user={plan['username']}, adapter={rt.effective_adapter}, "
            f"loader={rt.mc_info.get('loader')}, mc={rt.mc_info.get('mc_version')}, port={bot_cfg['port']})",
        )

        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        proc = subprocess.Popen(
            plan["cmd"],
            cwd=plan["cwd"],
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
            creationflags=creationflags,
        )
        rt.process = proc
        rt.pid = proc.pid
        rt.started_at = time.time()

        def _reader() -> None:
            assert proc.stdout is not None
            try:
                for raw_line in proc.stdout:
                    line = raw_line.rstrip("\r\n")
                    if line:
                        rt.append_log("stdout", line)
            finally:
                code = proc.poll()
                rt.append_log("system", f"[MCVP] Process exited with code {code}")
                rt.bridge_online = False

        threading.Thread(target=_reader, name=f"mcvp-log-{bot_id}", daemon=True).start()

        return {
            "ok": True,
            "botId": bot_id,
            "pid": proc.pid,
            "effectiveAdapter": rt.effective_adapter,
            "instanceDir": rt.instance_dir,
            "loader": rt.mc_info.get("loader"),
            "mcVersion": rt.mc_info.get("mc_version"),
            "port": bot_cfg["port"],
        }

    def stop_bot(self, bot_id: str) -> dict[str, Any]:
        rt = self.get_runtime(bot_id)
        if not rt.is_running or rt.process is None:
            rt.bridge_online = False
            return {"ok": True, "wasRunning": False}
        rt.append_log("system", f"[MCVP] Stopping bot {bot_id} (PID {rt.pid})...")
        try:
            rt.process.terminate()
            try:
                rt.process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                rt.process.kill()
        except Exception as exc:
            return {"ok": False, "error": str(exc)}
        finally:
            rt.bridge_online = False
            rt.pid = None
        return {"ok": True, "wasRunning": True}

    def launch_all(self) -> dict[str, Any]:
        results = {}
        for bot in config_store.list_bots():
            try:
                results[bot["id"]] = self.launch_bot(bot["id"])
            except Exception as exc:
                results[bot["id"]] = {"ok": False, "error": str(exc)}
        return {"ok": True, "results": results}

    def stop_all(self) -> dict[str, Any]:
        results = {}
        for bot in config_store.list_bots():
            results[bot["id"]] = self.stop_bot(bot["id"])
        return {"ok": True, "results": results}

    def tile_windows(self) -> dict[str, Any]:
        """Arrange all running multi-opened MC windows neatly in a grid."""
        hwnds: list[tuple[str, int]] = []
        for bot in config_store.list_bots():
            rt = self.get_runtime(bot["id"])
            if rt.is_running and rt.pid:
                hwnd = win32_driver.find_window_by_pid(rt.pid)
                if hwnd:
                    hwnds.append((bot["id"], hwnd))
        if not hwnds:
            return {"ok": False, "error": "No running Minecraft windows found"}

        cols = 2 if len(hwnds) > 1 else 1
        rows = (len(hwnds) + cols - 1) // cols
        screen_w = win32_driver.user32.GetSystemMetrics(0)
        screen_h = win32_driver.user32.GetSystemMetrics(1) - 48
        cell_w = max(640, screen_w // cols)
        cell_h = max(360, screen_h // rows)

        moved = []
        for idx, (bid, hwnd) in enumerate(hwnds):
            col = idx % cols
            row = idx // cols
            win32_driver.focus_window(hwnd)
            ok = win32_driver.move_window(hwnd, col * cell_w, row * cell_h, cell_w, cell_h)
            moved.append({"botId": bid, "hwnd": hwnd, "ok": ok})
        return {"ok": True, "arranged": moved}

    def snapshot_bots(self, server_port: int = 3800) -> list[dict[str, Any]]:
        out = []
        for bot in config_store.list_bots():
            bid = bot["id"]
            rt = self.get_runtime(bid)
            hwnd = win32_driver.find_window_by_pid(rt.pid) if rt.is_running and rt.pid else None
            out.append({
                **bot,
                "runtime": {
                    "running": rt.is_running,
                    "pid": rt.pid,
                    "startedAt": rt.started_at,
                    "bridgeOnline": rt.bridge_online,
                    "effectiveAdapter": rt.effective_adapter,
                    "instanceDir": rt.instance_dir,
                    "window": win32_driver.get_window_info(hwnd) if hwnd else None,
                    "status": rt.last_status,
                    "lastMcpCallTs": int(rt.last_mcp_call_ts * 1000) if rt.last_mcp_call_ts else None,
                    "lastMcpTool": rt.last_mcp_tool,
                    "standby": rt.standby,
                },
                "endpoints": {
                    "mcpHttp": f"http://127.0.0.1:{server_port}/api/bots/{bid}/mcp",
                    "mcpSse": f"http://127.0.0.1:{server_port}/api/bots/{bid}/sse",
                    "restBase": f"http://127.0.0.1:{server_port}/api/bots/{bid}",
                    "directBridge": f"http://127.0.0.1:{bot['port']}",
                },
            })
        return out


bot_manager = BotManager()
