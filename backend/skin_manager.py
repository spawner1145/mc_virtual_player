"""Per-Bot Custom Skin Manager (PNG upload, Mojang username fetch, local skin HTTP + CustomSkinLoader API)."""
from __future__ import annotations

import base64
import hashlib
import io
import json
from pathlib import Path
from typing import Any

import httpx
from PIL import Image

from config_store import DATA_DIR, config_store

SKINS_DIR = DATA_DIR / "skins"
SKINS_DIR.mkdir(parents=True, exist_ok=True)


def skin_file_for_bot(bot_id: str) -> Path:
    return SKINS_DIR / f"{bot_id}.png"


def _normalize_png_bytes(raw: bytes) -> tuple[bytes, int, int]:
    img = Image.open(io.BytesIO(raw)).convert("RGBA")
    out = io.BytesIO()
    img.save(out, format="PNG")
    return out.getvalue(), img.width, img.height


def save_bot_skin_bytes(bot_id: str, raw_bytes: bytes, model: str = "classic", source: str = "upload") -> dict[str, Any]:
    SKINS_DIR.mkdir(parents=True, exist_ok=True)
    png_bytes, w, h = _normalize_png_bytes(raw_bytes)
    sha = hashlib.sha256(png_bytes).hexdigest()[:16]
    dest = skin_file_for_bot(bot_id)
    dest.write_bytes(png_bytes)

    norm_model = "slim" if str(model).lower() == "slim" else "classic"
    config_store.upsert_bot(bot_id, {
        "skin_enabled": True,
        "skin_model": norm_model,
        "skin_hash": sha,
        "skin_source": source,
    })
    return {
        "ok": True,
        "botId": bot_id,
        "width": w,
        "height": h,
        "model": norm_model,
        "hash": sha,
        "source": source,
    }


def save_bot_skin_base64(bot_id: str, b64_data: str, model: str = "classic") -> dict[str, Any]:
    raw_str = b64_data.strip()
    if "," in raw_str and raw_str.lower().startswith("data:"):
        raw_str = raw_str.split(",", 1)[1]
    raw_bytes = base64.b64decode(raw_str)
    return save_bot_skin_bytes(bot_id, raw_bytes, model=model, source="upload")


def clear_bot_skin(bot_id: str) -> dict[str, Any]:
    p = skin_file_for_bot(bot_id)
    if p.is_file():
        p.unlink()
    config_store.upsert_bot(bot_id, {
        "skin_enabled": False,
        "skin_hash": "",
        "skin_source": "",
    })
    return {"ok": True, "botId": bot_id}


async def fetch_mojang_skin_for_bot(bot_id: str, mc_username: str) -> dict[str, Any]:
    name = mc_username.strip()
    if not name:
        return {"ok": False, "error": "请输入正版玩家名"}
    try:
        async with httpx.AsyncClient(timeout=20.0) as client:
            r1 = await client.get(f"https://api.mojang.com/users/profiles/minecraft/{name}")
            if r1.status_code != 200:
                return {"ok": False, "error": f"未找到正版玩家 `{name}` (HTTP {r1.status_code})"}
            uuid_hex = r1.json()["id"]

            r2 = await client.get(f"https://sessionserver.mojang.com/session/minecraft/profile/{uuid_hex}")
            if r2.status_code != 200:
                return {"ok": False, "error": f"拉取玩家档案失败 (HTTP {r2.status_code})"}
            props = r2.json().get("properties", [])
            tex_b64 = next((p["value"] for p in props if p.get("name") == "textures"), None)
            if not tex_b64:
                return {"ok": False, "error": "该玩家未设置皮肤纹理"}

            tex_json = json.loads(base64.b64decode(tex_b64).decode("utf-8"))
            skin_info = tex_json.get("textures", {}).get("SKIN", {})
            skin_url = skin_info.get("url")
            if not skin_url:
                return {"ok": False, "error": "档案中没有 SKIN URL"}

            model = "slim" if skin_info.get("metadata", {}).get("model") == "slim" else "classic"
            r3 = await client.get(skin_url)
            r3.raise_for_status()
            return save_bot_skin_bytes(bot_id, r3.content, model=model, source=f"mojang:{name}")
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


def resolve_skin_by_username(username: str) -> dict[str, Any] | None:
    """Find configured custom skin matching an in-game username (case-insensitive)."""
    needle = username.strip().lower()
    if not needle:
        return None
    for bot in config_store.list_bots():
        if not bot.get("skin_enabled"):
            continue
        b_user = str(bot.get("username", "")).strip().lower()
        # Also match Microsoft account username if bot uses microsoft auth
        if b_user == needle or bot["id"].lower() == needle:
            p = skin_file_for_bot(bot["id"])
            if p.is_file():
                model = "slim" if bot.get("skin_model") == "slim" else "classic"
                return {
                    "botId": bot["id"],
                    "username": bot.get("username"),
                    "model": "slim" if model == "slim" else "wide",
                    "skinModel": model,
                    "hash": bot.get("skin_hash") or hashlib.sha256(p.read_bytes()).hexdigest()[:16],
                    "path": p,
                }
    return None


def find_skin_by_hash(skin_hash: str) -> Path | None:
    h = skin_hash.strip().lower()
    for bot in config_store.list_bots():
        if str(bot.get("skin_hash", "")).lower() == h:
            p = skin_file_for_bot(bot["id"])
            if p.is_file():
                return p
    return None
