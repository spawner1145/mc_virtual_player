"""Universal Multi-Open Minecraft Launcher (100% Python; Vanilla/NeoForge/Forge/Fabric/Quilt)."""
from __future__ import annotations

import hashlib
import json
import os
import platform
import shutil
import subprocess
import uuid
from pathlib import Path
from typing import Any

from config_store import INSTANCES_DIR, PROJECT_ROOT, config_store
from mc_scanner import resolve_mc_paths
from ms_auth import account_store

NATIVE_NEOFORGE_MOD_JAR = PROJECT_ROOT / "mod" / "build" / "libs" / "mc-virtual-player-neoforge-1.21.1-0.1.0.jar"
UNIVERSAL_AGENT_JAR = PROJECT_ROOT / "agent" / "dist" / "mcvp-agent.jar"


def offline_uuid(username: str) -> str:
    """Standard Minecraft offline-mode UUID v3."""
    digest = bytearray(hashlib.md5(f"OfflinePlayer:{username}".encode("utf-8")).digest())
    digest[6] = (digest[6] & 0x0F) | 0x30
    digest[8] = (digest[8] & 0x3F) | 0x80
    return str(uuid.UUID(bytes=bytes(digest)))


def _eval_rules(rules: list[dict[str, Any]] | None, features: dict[str, bool]) -> bool:
    if not rules:
        return True
    allowed = False
    is_x86 = platform.machine().lower() in ("x86", "i386", "i686")
    for rule in rules:
        action = rule.get("action", "allow")
        matches = True
        os_rule = rule.get("os")
        if isinstance(os_rule, dict):
            if "name" in os_rule and os_rule["name"] != "windows":
                matches = False
            if "arch" in os_rule:
                if os_rule["arch"] == "x86" and not is_x86:
                    matches = False
                if os_rule["arch"] in ("x64", "amd64") and is_x86:
                    matches = False
        feat_rule = rule.get("features")
        if isinstance(feat_rule, dict):
            for fk, fv in feat_rule.items():
                if bool(features.get(fk, False)) != bool(fv):
                    matches = False
                    break
        if matches:
            allowed = (action == "allow")
    return allowed


def _load_merged_version_json(vjson_path: Path, mc_root: Path) -> dict[str, Any]:
    """Load version JSON and recursively merge inheritsFrom parent (Fabric/Forge/Quilt support)."""
    data = json.loads(vjson_path.read_text(encoding="utf-8"))
    parent_id = data.get("inheritsFrom")
    if not parent_id:
        return data

    parent_json = mc_root / "versions" / parent_id / f"{parent_id}.json"
    if not parent_json.is_file():
        return data

    parent = _load_merged_version_json(parent_json, mc_root)
    merged = dict(parent)
    for k, v in data.items():
        if k == "libraries":
            merged["libraries"] = list(parent.get("libraries", [])) + list(v)
        elif k == "arguments" and isinstance(v, dict):
            p_args = parent.get("arguments", {}) if isinstance(parent.get("arguments"), dict) else {}
            merged["arguments"] = {
                "game": list(p_args.get("game", [])) + list(v.get("game", [])),
                "jvm": list(p_args.get("jvm", [])) + list(v.get("jvm", [])),
            }
        else:
            merged[k] = v
    return merged


def _maven_to_relpath(coord: str) -> str:
    parts = coord.split(":")
    group = parts[0].replace(".", "/")
    artifact = parts[1]
    version = parts[2]
    classifier = f"-{parts[3]}" if len(parts) > 3 else ""
    ext = "jar"
    if "@" in version:
        version, ext = version.split("@", 1)
    if "@" in classifier:
        classifier, ext = classifier.split("@", 1)
    return f"{group}/{artifact}/{version}/{artifact}-{version}{classifier}.{ext}"


def _link_or_copy_file(src: Path, dst: Path) -> None:
    if dst.exists():
        try:
            dst.unlink()
        except Exception:
            pass
    try:
        os.link(src, dst)
    except Exception:
        shutil.copy2(src, dst)


def _create_junction(target: Path, link_path: Path) -> None:
    if link_path.exists() or link_path.is_symlink():
        return
    if not target.is_dir():
        return
    try:
        subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(link_path), str(target)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )
    except Exception:
        pass


def _prepare_isolated_instance(
    bot_cfg: dict[str, Any],
    mc_info: dict[str, Any],
    effective_adapter: str,
) -> Path:
    """Create isolated per-bot gameDir for safe local multi-open without mutating base MC dir."""
    bot_id = bot_cfg["id"]
    inst_dir = INSTANCES_DIR / bot_id
    inst_dir.mkdir(parents=True, exist_ok=True)
    (inst_dir / "logs").mkdir(exist_ok=True)
    (inst_dir / "saves").mkdir(exist_ok=True)

    base_ver_dir = Path(mc_info["version_dir"]) if mc_info.get("version_dir") else None

    # Junction read-only asset folders (resourcepacks, shaderpacks, defaultconfigs, etc.)
    if base_ver_dir and base_ver_dir.is_dir():
        for folder_name in ("resourcepacks", "shaderpacks", "defaultconfigs"):
            src_folder = base_ver_dir / folder_name
            if src_folder.is_dir():
                _create_junction(src_folder, inst_dir / folder_name)

        # Copy config/ once so each bot can mutate its own config files safely
        src_cfg = base_ver_dir / "config"
        dst_cfg = inst_dir / "config"
        if src_cfg.is_dir() and not dst_cfg.exists():
            shutil.copytree(src_cfg, dst_cfg, dirs_exist_ok=True)

        # Copy saves/ once (skipping session.lock) so each multi-opened bot has its own isolated copy
        src_saves = base_ver_dir / "saves"
        dst_saves = inst_dir / "saves"
        if src_saves.is_dir() and not any(dst_saves.iterdir()):
            try:
                shutil.copytree(
                    src_saves,
                    dst_saves,
                    dirs_exist_ok=True,
                    ignore=shutil.ignore_patterns("session.lock"),
                )
            except Exception:
                pass

    # Sync mods/ into isolated instance without touching base mods/
    inst_mods = inst_dir / "mods"
    inst_mods.mkdir(exist_ok=True)
    # Remove stale jars first
    for old_jar in inst_mods.glob("*.jar"):
        try:
            old_jar.unlink()
        except Exception:
            pass

    disabled_patterns = [str(x).strip().lower() for x in (bot_cfg.get("disabled_mods") or []) if str(x).strip()]
    base_mods_dir = Path(mc_info["mods_dir"]) if mc_info.get("mods_dir") else None
    if base_mods_dir and base_mods_dir.is_dir():
        for jar in base_mods_dir.glob("*.jar"):
            lower_name = jar.name.lower()
            if any(pat in lower_name for pat in disabled_patterns):
                continue
            _link_or_copy_file(jar, inst_mods / jar.name)

    # Inject optional native NeoForge 1.21.1 mod only when selected
    if effective_adapter == "neoforge_mod" and NATIVE_NEOFORGE_MOD_JAR.is_file():
        _link_or_copy_file(NATIVE_NEOFORGE_MOD_JAR, inst_mods / NATIVE_NEOFORGE_MOD_JAR.name)

    # Patch options.txt so multi-opened bots NEVER pause on lost focus or show tutorial popups
    opt_file = inst_dir / "options.txt"
    base_opt = (base_ver_dir / "options.txt") if base_ver_dir else None
    lines: dict[str, str] = {}
    source_opt = opt_file if opt_file.is_file() else (base_opt if base_opt and base_opt.is_file() else None)
    if source_opt:
        for line in source_opt.read_text(encoding="utf-8", errors="ignore").splitlines():
            if ":" in line:
                k, v = line.split(":", 1)
                lines[k.strip()] = v.strip()

    lines["pauseOnLostFocus"] = "false"
    lines["onboardAccessibility"] = "false"
    lines["tutorialStep"] = "none"
    lines["fullscreen"] = "false"
    lines["overrideWidth"] = str(int(bot_cfg.get("window_width", 960)))
    lines["overrideHeight"] = str(int(bot_cfg.get("window_height", 540)))
    if bot_cfg.get("mute_sound", True):
        lines["soundCategory_master"] = "0.0"

    opt_file.write_text("\n".join(f"{k}:{v}" for k, v in lines.items()) + "\n", encoding="utf-8")
    return inst_dir


def resolve_effective_adapter(bot_cfg: dict[str, Any], mc_info: dict[str, Any]) -> str:
    req = (bot_cfg.get("adapter_mode") or "auto").strip().lower()
    if req in ("universal_agent", "neoforge_mod", "python_only"):
        return req
    # Auto-select richest adapter for the detected MC version & loader
    if (
        mc_info.get("loader") == "neoforge"
        and str(mc_info.get("mc_version", "")).startswith("1.21.1")
        and NATIVE_NEOFORGE_MOD_JAR.is_file()
    ):
        return "neoforge_mod"
    if UNIVERSAL_AGENT_JAR.is_file():
        return "universal_agent"
    return "python_only"


def build_launch_command(
    bot_cfg: dict[str, Any],
    mc_game_dir: str,
    java_path: str,
) -> dict[str, Any]:
    """Construct complete cross-version Java launch command and isolated instance directory."""
    mc_info = resolve_mc_paths(mc_game_dir)
    if not mc_info.get("version_json"):
        raise FileNotFoundError(f"Could not find a Minecraft version .json inside: {mc_game_dir}")

    vjson_path = Path(mc_info["version_json"])
    mc_root = Path(mc_info["mc_root"])
    ver_data = _load_merged_version_json(vjson_path, mc_root)

    effective_adapter = resolve_effective_adapter(bot_cfg, mc_info)
    inst_dir = _prepare_isolated_instance(bot_cfg, mc_info, effective_adapter)

    libs_dir = Path(mc_info["libraries_dir"]) if mc_info.get("libraries_dir") else (mc_root / "libraries")
    assets_dir = Path(mc_info["assets_dir"]) if mc_info.get("assets_dir") else (mc_root / "assets")
    natives_dir = Path(mc_info["natives_dir"]) if mc_info.get("natives_dir") else (inst_dir / "natives")
    natives_dir.mkdir(parents=True, exist_ok=True)

    # Resolve & deduplicate classpath jars
    cp_entries: list[str] = []
    seen_cp: set[str] = set()
    for lib in ver_data.get("libraries", []):
        if not _eval_rules(lib.get("rules"), {}):
            continue
        rel = None
        dl = lib.get("downloads")
        if isinstance(dl, dict) and isinstance(dl.get("artifact"), dict):
            rel = dl["artifact"].get("path")
        if not rel and lib.get("name"):
            rel = _maven_to_relpath(lib["name"])
        if not rel:
            continue
        jar_path = libs_dir / Path(rel)
        norm = str(jar_path.resolve()) if jar_path.exists() else str(jar_path)
        if jar_path.exists() and norm.lower() not in seen_cp:
            seen_cp.add(norm.lower())
            cp_entries.append(str(jar_path))

    # Add version jar (or inherited vanilla jar)
    vjar = mc_info.get("version_jar")
    if not vjar and ver_data.get("inheritsFrom"):
        parent_jar = mc_root / "versions" / ver_data["inheritsFrom"] / f"{ver_data['inheritsFrom']}.jar"
        if parent_jar.is_file():
            vjar = str(parent_jar)
    if vjar and Path(vjar).is_file():
        norm_v = str(Path(vjar).resolve()).lower()
        if norm_v not in seen_cp:
            cp_entries.append(str(vjar))

    auth_type = str(bot_cfg.get("auth_type") or "offline").strip().lower()
    account_id = str(bot_cfg.get("account_id") or "").strip()
    if auth_type == "microsoft" and account_id:
        acc = account_store.ensure_fresh_sync(account_id)
        username = str(acc["username"])
        bot_uuid = str(acc["uuid"])
        access_token = str(acc["access_token"])
        auth_xuid = str(acc.get("xuid") or "0")
        user_type = "msa"
        # Keep displayed username synced with the Microsoft account
        if bot_cfg.get("username") != username:
            config_store.upsert_bot(bot_cfg["id"], {"username": username})
    else:
        username = bot_cfg.get("username") or f"MCVP_{bot_cfg['id']}"
        bot_uuid = offline_uuid(username)
        access_token = "0"
        auth_xuid = "0"
        user_type = "legacy"

    asset_index = ver_data.get("assets") or (ver_data.get("assetIndex", {}).get("id") if isinstance(ver_data.get("assetIndex"), dict) else "17")
    server_addr = (bot_cfg.get("server_address") or "").strip()
    world_name = (bot_cfg.get("world_name") or "").strip()
    ram_mb = max(1024, int(bot_cfg.get("ram_mb", 3072)))
    orchestrator_port = int(config_store.get_all().get("server_port", 3800))

    features = {
        "is_demo_user": False,
        "has_custom_resolution": True,
        "has_quick_plays_support": False,
        "is_quick_play_singleplayer": False,
        "is_quick_play_multiplayer": bool(server_addr),
        "is_quick_play_realms": False,
    }

    variables = {
        "auth_player_name": username,
        "version_name": str(ver_data.get("id", mc_info["version_id"])),
        "game_directory": str(inst_dir),
        "assets_root": str(assets_dir),
        "game_assets": str(assets_dir),
        "assets_index_name": str(asset_index),
        "auth_uuid": bot_uuid,
        "auth_access_token": access_token,
        "clientid": "mcvp",
        "auth_xuid": auth_xuid,
        "user_type": user_type,
        "version_type": "MCVirtualPlayer",
        "user_properties": "{}",
        "natives_directory": str(natives_dir),
        "launcher_name": "MCVirtualPlayer",
        "launcher_version": "0.1.0",
        "classpath": os.pathsep.join(cp_entries),
        "library_directory": str(libs_dir),
        "classpath_separator": os.pathsep,
        "resolution_width": str(int(bot_cfg.get("window_width", 960))),
        "resolution_height": str(int(bot_cfg.get("window_height", 540))),
        "quickPlayMultiplayer": server_addr,
        "quickPlaySingleplayer": world_name,
        "quickPlayPath": str(inst_dir / "quickplay.json"),
        "quickPlayRealms": "",
    }

    def subst(s: str) -> str:
        out = s
        for k, v in variables.items():
            out = out.replace(f"${{{k}}}", v)
        return out

    def expand_args(raw_list: list[Any]) -> list[str]:
        out: list[str] = []
        for item in raw_list:
            if isinstance(item, str):
                out.append(subst(item))
            elif isinstance(item, dict):
                if _eval_rules(item.get("rules"), features):
                    val = item.get("value")
                    if isinstance(val, list):
                        out.extend(subst(str(x)) for x in val)
                    elif isinstance(val, str):
                        out.append(subst(val))
        return out

    jvm_args: list[str] = [
        f"-Xms{min(1024, ram_mb)}m",
        f"-Xmx{ram_mb}m",
        "-XX:+UseG1GC",
        f"-Dmcvp.botId={bot_cfg['id']}",
        "-Dmcvp.host=127.0.0.1",
        f"-Dmcvp.port={int(bot_cfg['port'])}",
        f"-Dmcvp.orchestratorUrl=http://127.0.0.1:{orchestrator_port}",
        f"-Dmcvp.mode={bot_cfg.get('mode', 'human_copilot')}",
        f"-Dmcvp.humanPolicy={bot_cfg.get('human_policy', 'assist_merge')}",
        f"-Dmcvp.humanYieldMs={int(bot_cfg.get('human_yield_ms', 1500))}",
        f"-Dmcvp.preventMouseGrab={str(bool(bot_cfg.get('prevent_mouse_grab', False))).lower()}",
        f"-Dmcvp.backgroundActive={str(bool(bot_cfg.get('background_active', True))).lower()}",
    ]
    if server_addr:
        jvm_args.append(f"-Dmcvp.autoJoin={server_addr}")
    if world_name:
        jvm_args.append(f"-Dmcvp.autoWorld={world_name}")

    # Inject universal loader-agnostic JavaAgent when adapter is universal_agent
    if effective_adapter == "universal_agent" and UNIVERSAL_AGENT_JAR.is_file():
        agent_opts = f"port={int(bot_cfg['port'])},botId={bot_cfg['id']},mode={bot_cfg.get('mode', 'human_copilot')}"
        jvm_args.append(f"-javaagent:{UNIVERSAL_AGENT_JAR}={agent_opts}")

    args_obj = ver_data.get("arguments")
    if isinstance(args_obj, dict):
        jvm_args.extend(expand_args(args_obj.get("jvm", [])))
        game_args = expand_args(args_obj.get("game", []))
    else:
        # Legacy Minecraft 1.12.2 and earlier (minecraftArguments)
        jvm_args.extend([f"-Djava.library.path={natives_dir}", "-cp", variables["classpath"]])
        mc_args_str = str(ver_data.get("minecraftArguments", ""))
        game_args = [subst(tok) for tok in mc_args_str.split() if tok]
        if server_addr:
            host, _, port_str = server_addr.partition(":")
            game_args.extend(["--server", host])
            if port_str:
                game_args.extend(["--port", port_str])

    main_class = str(ver_data.get("mainClass", "net.minecraft.client.main.Main"))
    cmd = [java_path, *jvm_args, main_class, *game_args]

    return {
        "cmd": cmd,
        "cwd": str(inst_dir),
        "instance_dir": str(inst_dir),
        "effective_adapter": effective_adapter,
        "mc_info": mc_info,
        "username": username,
        "uuid": bot_uuid,
    }
