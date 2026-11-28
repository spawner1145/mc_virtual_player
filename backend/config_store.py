"""Persistent configuration store for MC Virtual Player."""
from __future__ import annotations

import json
import os
import shutil
import threading
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = PROJECT_ROOT / "data"
INSTANCES_DIR = PROJECT_ROOT / "instances"
SKILLS_DIR = DATA_DIR / "skills"
MEMORY_DIR = DATA_DIR / "memory"
CONFIG_FILE = DATA_DIR / "config.json"

DEFAULT_GAME_DIR = str(Path(os.environ.get("APPDATA", str(Path.home()))) / ".minecraft")


def detect_java_executable() -> str:
    found = shutil.which("java")
    if found:
        return found
    return "java"


def default_config() -> dict[str, Any]:
    return {
        "mc_game_dir": DEFAULT_GAME_DIR,
        "java_path": detect_java_executable(),
        "server_port": 3800,
        "global_mode": "human_copilot",
        "mod_source_dirs": [],
        "llm": {
            "engine": "local_explorer",  # local_explorer | llm | external_mcp
            "base_url": "https://api.openai.com/v1",
            "api_key": "",
            "model": "gpt-4o-mini",
            "temperature": 0.3,
            "max_steps": 30,
            "step_delay_sec": 3.0,
        },
        "bots": {
            "bot-1": {
                "id": "bot-1",
                "name": "VirtualPlayer-1",
                "username": "MCVP_Bot1",
                "port": 25580,
                "adapter_mode": "auto",  # auto | universal_agent | neoforge_mod | python_only
                "mc_game_dir": "",  # empty = inherit global mc_game_dir
                "server_address": "",
                "world_name": "",
                "mode": "human_copilot",  # human_copilot | self_iterate
                "human_policy": "assist_merge",  # assist_merge | yield_on_human | ai_full
                "human_yield_ms": 1500,
                "prevent_mouse_grab": False,
                "background_active": True,
                "window_width": 960,
                "window_height": 540,
                "ram_mb": 3072,
                "mute_sound": True,
                "disabled_mods": [],
                "external_interfaces": [],
                "self_iterate_goal": "探索当前世界与已加载模组注册的功能，记录关键按键与物品注册表，并编写一个可复用的 Groovy 巡检技能。",
            },
            "bot-2": {
                "id": "bot-2",
                "name": "VirtualPlayer-2",
                "username": "MCVP_Bot2",
                "port": 25581,
                "adapter_mode": "auto",
                "mc_game_dir": "",
                "server_address": "",
                "world_name": "",
                "mode": "self_iterate",
                "human_policy": "ai_full",
                "human_yield_ms": 1500,
                "prevent_mouse_grab": True,
                "background_active": True,
                "window_width": 854,
                "window_height": 480,
                "ram_mb": 2560,
                "mute_sound": True,
                "disabled_mods": ["photon-mcp"],
                "external_interfaces": [],
                "self_iterate_goal": "自主加入世界并持续观察周围环境，利用 MCP 与 Groovy 工具迭代探索与交互能力。",
            },
        },
    }


class ConfigStore:
    def __init__(self) -> None:
        self._lock = threading.RLock()
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        INSTANCES_DIR.mkdir(parents=True, exist_ok=True)
        SKILLS_DIR.mkdir(parents=True, exist_ok=True)
        MEMORY_DIR.mkdir(parents=True, exist_ok=True)
        self._data = self._load()

    def _load(self) -> dict[str, Any]:
        if CONFIG_FILE.exists():
            try:
                loaded = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
                base = default_config()
                base.update({k: v for k, v in loaded.items() if k not in ("llm", "bots")})
                if isinstance(loaded.get("llm"), dict):
                    base["llm"].update(loaded["llm"])
                if isinstance(loaded.get("bots"), dict):
                    base["bots"] = loaded["bots"]
                return base
            except Exception:
                pass
        cfg = default_config()
        self._save_unlocked(cfg)
        return cfg

    def _save_unlocked(self, data: dict[str, Any]) -> None:
        CONFIG_FILE.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")

    def get_all(self) -> dict[str, Any]:
        with self._lock:
            return json.loads(json.dumps(self._data))

    def update_global(self, patch: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            for key in ("mc_game_dir", "java_path", "global_mode", "mod_source_dirs"):
                if key in patch and patch[key] is not None:
                    self._data[key] = patch[key]
            if isinstance(patch.get("llm"), dict):
                self._data["llm"].update(patch["llm"])
            self._save_unlocked(self._data)
            return json.loads(json.dumps(self._data))

    def get_bot(self, bot_id: str) -> dict[str, Any] | None:
        with self._lock:
            bot = self._data["bots"].get(bot_id)
            return json.loads(json.dumps(bot)) if bot else None

    def list_bots(self) -> list[dict[str, Any]]:
        with self._lock:
            return [json.loads(json.dumps(b)) for b in self._data["bots"].values()]

    def upsert_bot(self, bot_id: str, patch: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            existing = self._data["bots"].get(bot_id)
            if existing is None:
                used_ports = {int(b.get("port", 25580)) for b in self._data["bots"].values()}
                next_port = 25580
                while next_port in used_ports:
                    next_port += 1
                existing = {
                    "id": bot_id,
                    "name": patch.get("name") or f"VirtualPlayer-{bot_id}",
                    "username": patch.get("username") or f"MCVP_{bot_id.replace('-', '_')}",
                    "auth_type": "offline",  # offline | microsoft
                    "account_id": "",
                    "skin_enabled": False,
                    "skin_model": "classic",  # classic | slim
                    "skin_hash": "",
                    "skin_source": "",
                    "port": int(patch.get("port") or next_port),
                    "adapter_mode": "auto",
                    "mc_game_dir": "",
                    "server_address": "",
                    "world_name": "",
                    "mode": self._data.get("global_mode", "human_copilot"),
                    "human_policy": "assist_merge",
                    "human_yield_ms": 1500,
                    "prevent_mouse_grab": False,
                    "background_active": True,
                    "window_width": 960,
                    "window_height": 540,
                    "ram_mb": 3072,
                    "mute_sound": True,
                    "disabled_mods": [],
                    "external_interfaces": [],
                    "self_iterate_goal": "观察当前游戏环境并利用 MCP 工具完成自主探索与技能迭代。",
                }
            existing.update({k: v for k, v in patch.items() if k != "id" and v is not None})
            existing["id"] = bot_id
            existing["port"] = int(existing.get("port", 25580))
            if existing.get("mode") in ("self_iterate", "lazy_mcp") and "human_policy" not in patch:
                existing["human_policy"] = "ai_full"
                existing["prevent_mouse_grab"] = True
                existing["background_active"] = True
            self._data["bots"][bot_id] = existing
            self._save_unlocked(self._data)
            return json.loads(json.dumps(existing))

    def delete_bot(self, bot_id: str) -> bool:
        with self._lock:
            if bot_id in self._data["bots"]:
                del self._data["bots"][bot_id]
                self._save_unlocked(self._data)
                return True
            return False

    def effective_game_dir(self, bot_cfg: dict[str, Any]) -> str:
        override = (bot_cfg.get("mc_game_dir") or "").strip()
        return override if override else self._data.get("mc_game_dir", DEFAULT_GAME_DIR)


config_store = ConfigStore()
