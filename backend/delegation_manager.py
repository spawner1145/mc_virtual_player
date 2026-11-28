"""MCP Sub-Agent Delegation & RL Training Proxy Manager (100% Python).

Allows a Master Supervisor Agent (connected via MCP) to retain full master control
while delegating execution of a bot to a sub-agent:
  1. `http_policy`   — High-frequency Observe -> POST RL/Policy HTTP endpoint -> Act loop
  2. `python_worker` — Managed async Python sub-agent worker (`def step(obs, call, state, params)`)
  3. `mcp_token`     — Scoped Sub-Agent MCP Proxy endpoint (`/api/bots/{id}/delegate/{token}/mcp`)
                       with allowlist/denylist, live audit logs, pause/resume, and instant revocation.
"""
from __future__ import annotations

import asyncio
import collections
import contextlib
import io
import secrets
import time
import traceback
from typing import Any

import httpx

from bot_manager import bot_manager
from config_store import config_store

DEFAULT_DENIED_SUBAGENT_TOOLS = {
    "delegate_control",
    "revoke_delegation",
    "send_delegation_command",
    "set_mode",
    "create_bot",
    "delete_bot",
    "stop_bot",
}


class DelegationLease:
    def __init__(
        self,
        bot_id: str,
        delegate_name: str,
        delegate_type: str,
        *,
        endpoint_url: str = "",
        python_code: str = "",
        step_interval_ms: int = 250,
        observe_entities: bool = True,
        observe_screenshot: bool = False,
        allowed_tools: list[str] | None = None,
        denied_tools: list[str] | None = None,
        params: dict[str, Any] | None = None,
        ttl_sec: int = 0,
    ) -> None:
        self.bot_id = bot_id
        self.delegate_name = delegate_name or "sub_agent"
        self.delegate_type = delegate_type  # http_policy | python_worker | mcp_token
        self.token = f"mcvp_sub_{secrets.token_hex(12)}"
        self.endpoint_url = endpoint_url.strip()
        self.python_code = python_code
        self.step_interval_ms = max(50, min(30000, int(step_interval_ms)))
        self.observe_entities = bool(observe_entities)
        self.observe_screenshot = bool(observe_screenshot)
        self.allowed_tools: set[str] | None = set(allowed_tools) if allowed_tools else None
        self.denied_tools: set[str] = set(denied_tools) if denied_tools is not None else set(DEFAULT_DENIED_SUBAGENT_TOOLS)
        self.params: dict[str, Any] = dict(params or {})
        self.ttl_sec = max(0, int(ttl_sec))

        self.created_at = time.time()
        self.expires_at = (self.created_at + self.ttl_sec) if self.ttl_sec > 0 else 0.0
        self.active = True
        self.paused = False
        self.step_count = 0
        self.episode = 1
        self.cumulative_reward = 0.0
        self.last_reward = 0.0
        self.metrics: dict[str, Any] = {}
        self.error_count = 0
        self.last_error: str | None = None
        self.worker_state: dict[str, Any] = {}
        self.logs: collections.deque[dict[str, Any]] = collections.deque(maxlen=200)
        self.task: asyncio.Task[Any] | None = None
        self._compiled_ns: dict[str, Any] | None = None

    def is_expired(self) -> bool:
        return self.expires_at > 0 and time.time() > self.expires_at

    def is_tool_permitted(self, tool_name: str) -> tuple[bool, str]:
        if not self.active:
            return False, "Delegation lease has been revoked by Supervisor."
        if self.is_expired():
            self.active = False
            return False, "Delegation lease TTL expired."
        if self.paused:
            return False, "Delegation lease is currently paused by Supervisor."
        if tool_name in self.denied_tools:
            return False, f"Tool '{tool_name}' is denied for sub-agent '{self.delegate_name}'."
        if self.allowed_tools is not None and tool_name not in self.allowed_tools:
            return False, f"Tool '{tool_name}' is not in sub-agent '{self.delegate_name}' allowlist."
        return True, ""

    def log(self, kind: str, message: str, extra: dict[str, Any] | None = None) -> None:
        entry: dict[str, Any] = {
            "ts": int(time.time() * 1000),
            "step": self.step_count,
            "episode": self.episode,
            "kind": kind,
            "message": message,
        }
        if extra:
            entry["extra"] = extra
        self.logs.append(entry)

    def snapshot(self, server_port: int = 3800, log_limit: int = 25) -> dict[str, Any]:
        elapsed = max(0.001, time.time() - self.created_at)
        return {
            "active": self.active and not self.is_expired(),
            "paused": self.paused,
            "botId": self.bot_id,
            "delegateName": self.delegate_name,
            "delegateType": self.delegate_type,
            "endpointUrl": self.endpoint_url or None,
            "proxyMcpUrl": f"http://127.0.0.1:{server_port}/api/bots/{self.bot_id}/delegate/{self.token}/mcp",
            "token": self.token,
            "stepIntervalMs": self.step_interval_ms,
            "stepCount": self.step_count,
            "stepsPerSec": round(self.step_count / elapsed, 2),
            "episode": self.episode,
            "lastReward": round(self.last_reward, 4),
            "cumulativeReward": round(self.cumulative_reward, 4),
            "metrics": self.metrics,
            "params": self.params,
            "errorCount": self.error_count,
            "lastError": self.last_error,
            "allowedTools": sorted(self.allowed_tools) if self.allowed_tools is not None else None,
            "deniedTools": sorted(self.denied_tools),
            "createdAt": int(self.created_at * 1000),
            "recentLogs": list(self.logs)[-max(1, min(200, log_limit)):],
        }


class DelegationManager:
    def __init__(self) -> None:
        self._leases: dict[str, DelegationLease] = {}

    def get_lease(self, bot_id: str) -> DelegationLease | None:
        lease = self._leases.get(bot_id)
        if lease and lease.is_expired():
            lease.active = False
        return lease

    async def delegate_control(
        self,
        bot_id: str,
        *,
        delegate_name: str = "rl_agent",
        delegate_type: str = "mcp_token",
        endpoint_url: str = "",
        python_code: str = "",
        mode: str | None = None,
        step_interval_ms: int = 250,
        observe_entities: bool = True,
        observe_screenshot: bool = False,
        allowed_tools: list[str] | None = None,
        denied_tools: list[str] | None = None,
        params: dict[str, Any] | None = None,
        ttl_sec: int = 0,
    ) -> dict[str, Any]:
        bot_cfg = config_store.get_bot(bot_id)
        if not bot_cfg:
            return {"ok": False, "error": f"Bot not found: {bot_id}"}

        # Revoke any previous delegate cleanly
        await self.revoke_delegation(bot_id, stop_movement=False, switch_mode=None)

        # Optional mode switch (e.g. Supervisor switches lazy_mcp -> self_iterate before handing off to RL!)
        if mode:
            rt = bot_manager.get_runtime(bot_id)
            patch = {"mode": mode}
            if mode in ("self_iterate", "lazy_mcp"):
                patch.update({"human_policy": "ai_full", "prevent_mouse_grab": True, "background_active": True})
            config_store.upsert_bot(bot_id, patch)
            await rt.adapter.call_tool("set_mode", {
                "mode": mode,
                "humanPolicy": patch.get("human_policy", bot_cfg.get("human_policy", "ai_full")),
                "preventMouseGrab": patch.get("prevent_mouse_grab", True),
                "backgroundActive": True,
            })

        dtype = (delegate_type or "mcp_token").strip().lower()
        if dtype not in ("http_policy", "python_worker", "mcp_token"):
            return {"ok": False, "error": f"Unknown delegateType: {dtype} (use http_policy, python_worker, or mcp_token)"}
        if dtype == "http_policy" and not endpoint_url.strip():
            return {"ok": False, "error": "endpointUrl is required for delegateType='http_policy'"}
        if dtype == "python_worker" and not python_code.strip():
            return {"ok": False, "error": "pythonCode is required for delegateType='python_worker'"}

        lease = DelegationLease(
            bot_id,
            delegate_name,
            dtype,
            endpoint_url=endpoint_url,
            python_code=python_code,
            step_interval_ms=step_interval_ms,
            observe_entities=observe_entities,
            observe_screenshot=observe_screenshot,
            allowed_tools=allowed_tools,
            denied_tools=denied_tools,
            params=params,
            ttl_sec=ttl_sec,
        )

        # Pre-compile python_worker if selected
        if dtype == "python_worker":
            ns: dict[str, Any] = {}
            try:
                exec(compile(python_code, f"<delegate:{delegate_name}>", "exec"), ns, ns)
                if not callable(ns.get("step")):
                    return {"ok": False, "error": "pythonCode must define `def step(obs, call, state, params): ...`"}
                lease._compiled_ns = ns
            except Exception as exc:
                return {"ok": False, "error": f"Failed to compile python_worker: {exc}", "traceback": traceback.format_exc()[-2000:]}

        self._leases[bot_id] = lease
        lease.log("lifecycle", f"Supervisor delegated control to {delegate_name} ({dtype})")

        if dtype in ("http_policy", "python_worker"):
            lease.task = asyncio.create_task(self._worker_loop(lease))

        port = int(config_store.get_all().get("server_port", 3800))
        return {"ok": True, "delegation": lease.snapshot(port)}

    async def revoke_delegation(
        self,
        bot_id: str,
        *,
        stop_movement: bool = True,
        switch_mode: str | None = "lazy_mcp",
    ) -> dict[str, Any]:
        lease = self._leases.pop(bot_id, None)
        had_lease = lease is not None
        if lease:
            lease.active = False
            lease.log("lifecycle", "Supervisor revoked control")
            if lease.task and not lease.task.done():
                lease.task.cancel()

        rt = bot_manager.get_runtime(bot_id)
        if stop_movement:
            try:
                await rt.adapter.call_tool("enter_standby", {"reason": "supervisor_revoked"})
            except Exception:
                pass

        if switch_mode:
            config_store.upsert_bot(bot_id, {"mode": switch_mode})
            try:
                await rt.adapter.call_tool("set_mode", {"mode": switch_mode})
            except Exception:
                pass

        return {"ok": True, "revoked": had_lease, "botId": bot_id, "mode": switch_mode}

    async def send_command(
        self,
        bot_id: str,
        command: str,
        payload: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        lease = self.get_lease(bot_id)
        if not lease or not lease.active:
            return {"ok": False, "error": f"No active delegation on bot {bot_id}"}

        cmd = (command or "").strip().lower()
        payload = payload or {}
        if cmd == "pause":
            lease.paused = True
            lease.log("supervisor", "Paused sub-agent")
        elif cmd == "resume":
            lease.paused = False
            lease.log("supervisor", "Resumed sub-agent")
        elif cmd == "update_params":
            lease.params.update(payload)
            lease.log("supervisor", f"Updated params: {list(payload.keys())}", {"params": payload})
        elif cmd == "reset_episode":
            lease.episode += 1
            lease.cumulative_reward = 0.0
            lease.last_reward = 0.0
            lease.log("supervisor", f"Reset episode -> #{lease.episode}")
        else:
            # Forward custom command to python_worker hook or http_policy endpoint
            if lease.delegate_type == "python_worker" and lease._compiled_ns and callable(lease._compiled_ns.get("on_command")):
                try:
                    res = lease._compiled_ns["on_command"](cmd, payload, lease.worker_state, lease.params)
                    lease.log("supervisor", f"Custom command `{cmd}` handled", {"result": str(res)[:200]})
                except Exception as exc:
                    return {"ok": False, "error": str(exc)}
            elif lease.delegate_type == "http_policy" and lease.endpoint_url:
                try:
                    async with httpx.AsyncClient(timeout=10.0) as client:
                        r = await client.post(lease.endpoint_url, json={"type": "supervisor_command", "command": cmd, "payload": payload, "botId": bot_id})
                        lease.log("supervisor", f"Forwarded `{cmd}` to HTTP policy ({r.status_code})")
                except Exception as exc:
                    return {"ok": False, "error": str(exc)}
            else:
                lease.params[f"cmd_{cmd}"] = payload
                lease.log("supervisor", f"Stored command `{cmd}` in params")

        port = int(config_store.get_all().get("server_port", 3800))
        return {"ok": True, "delegation": lease.snapshot(port)}

    def get_status(self, bot_id: str, include_client_logs: bool = True, log_limit: int = 30) -> dict[str, Any]:
        lease = self.get_lease(bot_id)
        port = int(config_store.get_all().get("server_port", 3800))
        rt = bot_manager.get_runtime(bot_id)
        out: dict[str, Any] = {
            "ok": True,
            "botId": bot_id,
            "delegated": bool(lease and lease.active and not lease.is_expired()),
            "delegation": lease.snapshot(port, log_limit=log_limit) if lease else None,
            "botRunning": rt.is_running,
            "bridgeOnline": rt.bridge_online,
            "botStatus": rt.last_status,
        }
        if include_client_logs:
            out["clientLogs"] = rt.get_logs(min(80, log_limit))
        return out

    async def validate_and_call_scoped(self, bot_id: str, token: str, tool_name: str, args: dict[str, Any]) -> dict[str, Any]:
        lease = self.get_lease(bot_id)
        if not lease or lease.token != token:
            return {"ok": False, "error": "Invalid or revoked sub-agent delegation token."}
        permitted, reason = lease.is_tool_permitted(tool_name)
        if not permitted:
            lease.log("denied", f"Blocked `{tool_name}`: {reason}")
            return {"ok": False, "error": reason}

        lease.step_count += 1
        rt = bot_manager.get_runtime(bot_id)
        res = await rt.adapter.call_tool(tool_name, args)
        lease.log("mcp_call", f"Sub-agent called `{tool_name}` -> ok={res.get('ok', True)}")
        return res

    async def _collect_observation(self, lease: DelegationLease) -> dict[str, Any]:
        rt = bot_manager.get_runtime(lease.bot_id)
        status = await rt.adapter.call_tool("get_status", {})
        obs: dict[str, Any] = {
            "botId": lease.bot_id,
            "step": lease.step_count,
            "episode": lease.episode,
            "params": lease.params,
            "status": status,
        }
        if status.get("inGame"):
            obs["player"] = await rt.adapter.call_tool("get_player_state", {})
            if lease.observe_entities:
                obs["entities"] = await rt.adapter.call_tool("get_nearby_entities", {"radius": 20, "limit": 20})
        if lease.observe_screenshot:
            obs["screenshot"] = await rt.adapter.call_tool("capture_screenshot", {"maxWidth": 320, "maxHeight": 180})
        return obs

    async def _apply_policy_output(self, lease: DelegationLease, resp: Any) -> None:
        if not isinstance(resp, dict):
            return
        if "reward" in resp:
            try:
                rew = float(resp["reward"])
                lease.last_reward = rew
                lease.cumulative_reward += rew
            except Exception:
                pass
        if isinstance(resp.get("metrics"), dict):
            lease.metrics.update(resp["metrics"])
        if resp.get("done"):
            lease.episode += 1
            lease.log("episode", f"Episode finished (cumReward={lease.cumulative_reward:.3f}); starting episode #{lease.episode}")
            lease.cumulative_reward = 0.0

        rt = bot_manager.get_runtime(lease.bot_id)
        # Support single tool call, action list, or shorthand RL control dict
        actions: list[tuple[str, dict[str, Any]]] = []
        if "tool" in resp:
            actions.append((str(resp["tool"]), resp.get("arguments") or {}))
        if isinstance(resp.get("actions"), list):
            for a in resp["actions"]:
                if isinstance(a, dict) and a.get("tool"):
                    actions.append((str(a["tool"]), a.get("arguments") or {}))
        if isinstance(resp.get("movement"), dict):
            actions.append(("set_movement", resp["movement"]))
        if isinstance(resp.get("look"), dict):
            actions.append(("look_at", resp["look"]))
        if resp.get("attack"):
            actions.append(("attack", resp["attack"] if isinstance(resp["attack"], dict) else {}))
        if resp.get("groovy"):
            actions.append(("execute_code", {"code": str(resp["groovy"])}))

        for t_name, t_args in actions:
            ok, reason = lease.is_tool_permitted(t_name)
            if not ok:
                lease.log("denied", f"Blocked `{t_name}`: {reason}")
                continue
            await rt.adapter.call_tool(t_name, t_args)

        if resp.get("note"):
            lease.log("step", str(resp["note"]))

    async def _worker_loop(self, lease: DelegationLease) -> None:
        loop = asyncio.get_running_loop()
        rt = bot_manager.get_runtime(lease.bot_id)

        def call_sync(tool: str, args: dict[str, Any] | None = None) -> dict[str, Any]:
            ok, reason = lease.is_tool_permitted(tool)
            if not ok:
                return {"ok": False, "error": reason}
            fut = asyncio.run_coroutine_threadsafe(rt.adapter.call_tool(tool, args or {}), loop)
            return fut.result(timeout=20)

        try:
            async with httpx.AsyncClient(timeout=15.0) as client:
                while lease.active and not lease.is_expired():
                    if lease.paused:
                        await asyncio.sleep(0.25)
                        continue
                    t0 = time.time()
                    lease.step_count += 1
                    try:
                        obs = await self._collect_observation(lease)
                        if lease.delegate_type == "http_policy":
                            r = await client.post(lease.endpoint_url, json=obs)
                            r.raise_for_status()
                            await self._apply_policy_output(lease, r.json())
                        elif lease.delegate_type == "python_worker" and lease._compiled_ns:
                            step_fn = lease._compiled_ns["step"]
                            def _run_py() -> tuple[Any, str]:
                                buf = io.StringIO()
                                with contextlib.redirect_stdout(buf):
                                    ret = step_fn(obs, call_sync, lease.worker_state, lease.params)
                                return ret, buf.getvalue()
                            ret, stdout_txt = await asyncio.to_thread(_run_py)
                            if stdout_txt.strip():
                                lease.log("stdout", stdout_txt.strip()[:300])
                            await self._apply_policy_output(lease, ret)
                        lease.error_count = 0
                    except asyncio.CancelledError:
                        raise
                    except Exception as exc:
                        lease.error_count += 1
                        lease.last_error = str(exc)
                        lease.log("error", str(exc))
                        if lease.error_count >= 15:
                            lease.paused = True
                            lease.log("lifecycle", "Auto-paused after 15 consecutive errors; awaiting Supervisor.")

                    elapsed_ms = (time.time() - t0) * 1000.0
                    sleep_sec = max(0.02, (lease.step_interval_ms - elapsed_ms) / 1000.0)
                    await asyncio.sleep(sleep_sec)
        except asyncio.CancelledError:
            pass
        finally:
            lease.active = False


delegation_manager = DelegationManager()
