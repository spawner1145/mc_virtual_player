"""Microsoft / Xbox Live / Minecraft Java Edition Official Authentication Manager (100% Python).

Supports:
  1. Official Minecraft Auth-Code Flow (client_id=00000000402b5328, permanent official endpoint)
  2. Microsoft OAuth2 Device Code Flow (for custom/public Azure AD Client IDs)
  3. Automatic Refresh Token renewal before launching Minecraft
  4. Persistent multi-account storage in data/accounts.json
"""
from __future__ import annotations

import json
import threading
import time
import urllib.parse
from pathlib import Path
from typing import Any

import httpx

from config_store import DATA_DIR

ACCOUNTS_FILE = DATA_DIR / "accounts.json"

OFFICIAL_CLIENT_ID = "00000000402b5328"
OFFICIAL_REDIRECT_URI = "https://login.live.com/oauth20_desktop.srf"
OFFICIAL_AUTH_URL = "https://login.live.com/oauth20_authorize.srf"
OFFICIAL_TOKEN_URL = "https://login.live.com/oauth20_token.srf"

DEVICE_CODE_URL = "https://login.microsoftonline.com/consumers/oauth2/v2.0/devicecode"
DEVICE_TOKEN_URL = "https://login.microsoftonline.com/consumers/oauth2/v2.0/token"

XBL_AUTH_URL = "https://user.auth.xboxlive.com/user/authenticate"
XSTS_AUTH_URL = "https://xsts.auth.xboxlive.com/xsts/authorize"
MC_LOGIN_XBOX_URL = "https://api.minecraftservices.com/authentication/login_with_xbox"
MC_PROFILE_URL = "https://api.minecraftservices.com/minecraft/profile"


class AccountStore:
    def __init__(self) -> None:
        self._lock = threading.RLock()
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        self._accounts: dict[str, dict[str, Any]] = self._load()
        self._pending_device: dict[str, dict[str, Any]] = {}

    def _load(self) -> dict[str, dict[str, Any]]:
        if ACCOUNTS_FILE.is_file():
            try:
                data = json.loads(ACCOUNTS_FILE.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    return data
            except Exception:
                pass
        return {}

    def _save_unlocked(self) -> None:
        ACCOUNTS_FILE.write_text(json.dumps(self._accounts, indent=2, ensure_ascii=False), encoding="utf-8")

    def list_public(self) -> list[dict[str, Any]]:
        """Return safe account summaries (without exposing raw secret tokens to the UI)."""
        now = int(time.time())
        with self._lock:
            out = []
            for acc in self._accounts.values():
                exp = int(acc.get("expires_at", 0))
                out.append({
                    "id": acc["id"],
                    "username": acc.get("username", ""),
                    "uuid": acc.get("uuid", ""),
                    "xuid": acc.get("xuid", ""),
                    "auth_flow": acc.get("auth_flow", "official_code"),
                    "skin_url": acc.get("skin_url", ""),
                    "expires_at": exp,
                    "expired": exp <= now + 120,
                    "has_refresh_token": bool(acc.get("refresh_token")),
                    "updated_at": acc.get("updated_at", 0),
                })
            return out

    def get_raw(self, account_id: str) -> dict[str, Any] | None:
        with self._lock:
            acc = self._accounts.get(account_id)
            return dict(acc) if acc else None

    def save_account(self, account: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            self._accounts[account["id"]] = account
            self._save_unlocked()
            return self.get_public_by_id(account["id"]) or {}

    def get_public_by_id(self, account_id: str) -> dict[str, Any] | None:
        for item in self.list_public():
            if item["id"] == account_id:
                return item
        return None

    def delete_account(self, account_id: str) -> bool:
        with self._lock:
            if account_id in self._accounts:
                del self._accounts[account_id]
                self._save_unlocked()
                return True
            return False

    # === Flow 1: Official Minecraft Browser Auth-Code URL (permanent official client_id) ===
    def get_official_login_url(self) -> str:
        params = {
            "client_id": OFFICIAL_CLIENT_ID,
            "response_type": "code",
            "redirect_uri": OFFICIAL_REDIRECT_URI,
            "scope": "XboxLive.signin offline_access",
            "prompt": "select_account",
        }
        return f"{OFFICIAL_AUTH_URL}?{urllib.parse.urlencode(params)}"

    async def complete_official_code_login(self, code_or_url: str) -> dict[str, Any]:
        raw = code_or_url.strip()
        code = raw
        if "code=" in raw:
            parsed = urllib.parse.urlparse(raw)
            qs = urllib.parse.parse_qs(parsed.query)
            if qs.get("code"):
                code = qs["code"][0]
            else:
                # Fallback if user pasted fragment/query directly
                code = raw.split("code=", 1)[1].split("&", 1)[0]
        if not code:
            return {"ok": False, "error": "未能从粘贴内容中解析到授权 code，请完整复制登录跳转后的浏览器网址。"}

        async with httpx.AsyncClient(timeout=25.0) as client:
            r = await client.post(
                OFFICIAL_TOKEN_URL,
                data={
                    "client_id": OFFICIAL_CLIENT_ID,
                    "code": code,
                    "grant_type": "authorization_code",
                    "redirect_uri": OFFICIAL_REDIRECT_URI,
                    "scope": "XboxLive.signin offline_access",
                },
                headers={"Content-Type": "application/x-www-form-urlencoded"},
            )
            if r.status_code != 200:
                return {"ok": False, "error": f"Microsoft Token 换取失败 ({r.status_code}): {r.text[:300]}"}
            ms_tok = r.json()

        return await self._exchange_ms_token_to_mc(
            client_id=OFFICIAL_CLIENT_ID,
            auth_flow="official_code",
            ms_access_token=ms_tok["access_token"],
            ms_refresh_token=ms_tok.get("refresh_token", ""),
        )

    # === Flow 2: Device Code Flow (requires a public Azure AD Client ID) ===
    async def start_device_code(self, client_id: str) -> dict[str, Any]:
        cid = (client_id or "").strip()
        if not cid:
            return {"ok": False, "error": "设备码登录需要提供公开的 Azure AD Client ID（或直接使用免配置的「官方网页授权登录」）。"}
        async with httpx.AsyncClient(timeout=20.0) as client:
            r = await client.post(
                DEVICE_CODE_URL,
                data={"client_id": cid, "scope": "XboxLive.signin offline_access"},
                headers={"Content-Type": "application/x-www-form-urlencoded"},
            )
            if r.status_code != 200:
                return {"ok": False, "error": f"获取设备码失败 ({r.status_code}): {r.text[:300]}"}
            data = r.json()
        flow_id = f"dev_{int(time.time() * 1000)}"
        self._pending_device[flow_id] = {
            "client_id": cid,
            "device_code": data["device_code"],
            "expires_at": time.time() + int(data.get("expires_in", 900)),
        }
        return {
            "ok": True,
            "flowId": flow_id,
            "userCode": data.get("user_code"),
            "verificationUri": data.get("verification_uri", "https://www.microsoft.com/link"),
            "message": data.get("message", ""),
            "expiresIn": data.get("expires_in", 900),
            "interval": data.get("interval", 5),
        }

    async def poll_device_code(self, flow_id: str) -> dict[str, Any]:
        pending = self._pending_device.get(flow_id)
        if not pending:
            return {"ok": False, "status": "not_found", "error": "设备码会话不存在或已结束"}
        if time.time() > pending["expires_at"]:
            self._pending_device.pop(flow_id, None)
            return {"ok": False, "status": "expired", "error": "设备码已过期，请重新获取"}

        async with httpx.AsyncClient(timeout=20.0) as client:
            r = await client.post(
                DEVICE_TOKEN_URL,
                data={
                    "grant_type": "urn:ietf:params:oauth:grant-type:device_code",
                    "client_id": pending["client_id"],
                    "device_code": pending["device_code"],
                },
                headers={"Content-Type": "application/x-www-form-urlencoded"},
            )
            data = r.json()
            if r.status_code != 200:
                err = data.get("error", "")
                if err in ("authorization_pending", "slow_down"):
                    return {"ok": True, "status": "pending"}
                self._pending_device.pop(flow_id, None)
                return {"ok": False, "status": "error", "error": data.get("error_description") or err}

        self._pending_device.pop(flow_id, None)
        res = await self._exchange_ms_token_to_mc(
            client_id=pending["client_id"],
            auth_flow="device_code",
            ms_access_token=data["access_token"],
            ms_refresh_token=data.get("refresh_token", ""),
        )
        if res.get("ok"):
            res["status"] = "completed"
        return res

    # === Full XBL -> XSTS -> Minecraft Services Token Chain ===
    async def _exchange_ms_token_to_mc(
        self,
        client_id: str,
        auth_flow: str,
        ms_access_token: str,
        ms_refresh_token: str,
    ) -> dict[str, Any]:
        rps_ticket = f"d={ms_access_token}" if auth_flow == "device_code" else f"d={ms_access_token}"
        async with httpx.AsyncClient(timeout=25.0) as client:
            # 1. Xbox Live Auth
            xbl_r = await client.post(
                XBL_AUTH_URL,
                json={
                    "Properties": {
                        "AuthMethod": "RPS",
                        "SiteName": "user.auth.xboxlive.com",
                        "RpsTicket": rps_ticket,
                    },
                    "RelyingParty": "http://auth.xboxlive.com",
                    "TokenType": "JWT",
                },
                headers={"Content-Type": "application/json", "Accept": "application/json"},
            )
            if xbl_r.status_code != 200:
                # Retry without d= prefix for live.com tokens if needed
                xbl_r = await client.post(
                    XBL_AUTH_URL,
                    json={
                        "Properties": {
                            "AuthMethod": "RPS",
                            "SiteName": "user.auth.xboxlive.com",
                            "RpsTicket": ms_access_token,
                        },
                        "RelyingParty": "http://auth.xboxlive.com",
                        "TokenType": "JWT",
                    },
                    headers={"Content-Type": "application/json", "Accept": "application/json"},
                )
            if xbl_r.status_code != 200:
                return {"ok": False, "error": f"Xbox Live 认证失败 ({xbl_r.status_code}): {xbl_r.text[:250]}"}
            xbl_data = xbl_r.json()
            xbl_token = xbl_data["Token"]
            uhs = xbl_data["DisplayClaims"]["xui"][0]["uhs"]

            # 2. XSTS Auth
            xsts_r = await client.post(
                XSTS_AUTH_URL,
                json={
                    "Properties": {
                        "SandboxId": "RETAIL",
                        "UserTokens": [xbl_token],
                    },
                    "RelyingParty": "rp://api.minecraftservices.com/",
                    "TokenType": "JWT",
                },
                headers={"Content-Type": "application/json", "Accept": "application/json"},
            )
            if xsts_r.status_code != 200:
                xerr = xsts_r.json().get("XErr") if xsts_r.headers.get("content-type", "").startswith("application/json") else None
                hint = {
                    2148916233: "该微软账号尚未创建 Xbox 档案，请先登录 xbox.com 创建。",
                    2148916238: "该账号为未成年人账号，需加入微软家庭组。",
                }.get(xerr, xsts_r.text[:250])
                return {"ok": False, "error": f"XSTS 认证失败: {hint}"}
            xsts_data = xsts_r.json()
            xsts_token = xsts_data["Token"]
            xuid = xsts_data["DisplayClaims"]["xui"][0].get("xid", "0")

            # 3. Minecraft Services Login
            mc_r = await client.post(
                MC_LOGIN_XBOX_URL,
                json={"identityToken": f"XBL3.0 x={uhs};{xsts_token}"},
                headers={"Content-Type": "application/json", "Accept": "application/json"},
            )
            if mc_r.status_code != 200:
                return {"ok": False, "error": f"Minecraft 令牌换取失败 ({mc_r.status_code}): {mc_r.text[:250]}"}
            mc_tok = mc_r.json()
            mc_access_token = mc_tok["access_token"]
            expires_in = int(mc_tok.get("expires_in", 86400))

            # 4. Minecraft Profile (UUID + Username + Official Skin URL)
            prof_r = await client.get(
                MC_PROFILE_URL,
                headers={"Authorization": f"Bearer {mc_access_token}"},
            )
            if prof_r.status_code != 200:
                return {"ok": False, "error": f"获取 Minecraft 档案失败（请确认该账号已购买 Java 版）: {prof_r.text[:250]}"}
            prof = prof_r.json()

        raw_uuid = str(prof["id"]).replace("-", "")
        dashed_uuid = (
            f"{raw_uuid[0:8]}-{raw_uuid[8:12]}-{raw_uuid[12:16]}-{raw_uuid[16:20]}-{raw_uuid[20:32]}"
            if len(raw_uuid) == 32
            else raw_uuid
        )
        skin_url = ""
        for sk in prof.get("skins", []):
            if sk.get("state") == "ACTIVE" and sk.get("url"):
                skin_url = sk["url"]
                break

        account = {
            "id": dashed_uuid,
            "username": prof["name"],
            "uuid": dashed_uuid,
            "xuid": str(xuid),
            "client_id": client_id,
            "auth_flow": auth_flow,
            "access_token": mc_access_token,
            "refresh_token": ms_refresh_token,
            "skin_url": skin_url,
            "expires_at": int(time.time()) + expires_in,
            "updated_at": int(time.time()),
        }
        pub = self.save_account(account)
        return {"ok": True, "account": pub}

    async def refresh_account(self, account_id: str) -> dict[str, Any]:
        acc = self.get_raw(account_id)
        if not acc:
            return {"ok": False, "error": f"账号不存在: {account_id}"}
        refresh_tok = acc.get("refresh_token")
        if not refresh_tok:
            return {"ok": False, "error": "该账号没有保存 refresh_token，请重新登录。"}

        auth_flow = acc.get("auth_flow", "official_code")
        client_id = acc.get("client_id", OFFICIAL_CLIENT_ID)
        token_url = DEVICE_TOKEN_URL if auth_flow == "device_code" else OFFICIAL_TOKEN_URL
        form: dict[str, str] = {
            "client_id": client_id,
            "refresh_token": refresh_tok,
            "grant_type": "refresh_token",
            "scope": "XboxLive.signin offline_access",
        }
        if auth_flow != "device_code":
            form["redirect_uri"] = OFFICIAL_REDIRECT_URI

        async with httpx.AsyncClient(timeout=25.0) as client:
            r = await client.post(
                token_url,
                data=form,
                headers={"Content-Type": "application/x-www-form-urlencoded"},
            )
            if r.status_code != 200:
                return {"ok": False, "error": f"刷新令牌失败 ({r.status_code}): {r.text[:250]}"}
            ms_tok = r.json()

        return await self._exchange_ms_token_to_mc(
            client_id=client_id,
            auth_flow=auth_flow,
            ms_access_token=ms_tok["access_token"],
            ms_refresh_token=ms_tok.get("refresh_token") or refresh_tok,
        )

    def ensure_fresh_sync(self, account_id: str) -> dict[str, Any]:
        """Synchronously ensure a stored Microsoft account has a valid non-expired MC access_token for launch."""
        acc = self.get_raw(account_id)
        if not acc:
            raise ValueError(f"正版账号不存在: {account_id}")
        now = int(time.time())
        if int(acc.get("expires_at", 0)) > now + 300:
            return acc
        # Run refresh in a dedicated worker thread with its own event loop (safe inside FastAPI async context!)
        import asyncio
        from concurrent.futures import ThreadPoolExecutor

        def _worker() -> dict[str, Any]:
            return asyncio.run(self.refresh_account(account_id))

        with ThreadPoolExecutor(max_workers=1) as pool:
            res = pool.submit(_worker).result(timeout=35)
        if not res.get("ok"):
            raise RuntimeError(f"正版令牌已过期且自动刷新失败: {res.get('error')}")
        fresh = self.get_raw(account_id)
        assert fresh is not None
        return fresh


account_store = AccountStore()
