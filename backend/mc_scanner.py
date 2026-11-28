"""Universal Minecraft version, loader, and mod JAR scanner (100% Python, all loaders/versions)."""
from __future__ import annotations

import json
import re
import tomllib
import zipfile
from pathlib import Path
from typing import Any


def resolve_mc_paths(raw_dir: str) -> dict[str, Any]:
    """Resolve version dir, .minecraft root, version json, libraries, assets, natives, mods, saves."""
    p = Path(raw_dir).expanduser()
    result: dict[str, Any] = {
        "input_dir": str(p),
        "exists": p.exists(),
        "version_dir": None,
        "mc_root": None,
        "version_id": None,
        "version_json": None,
        "version_jar": None,
        "libraries_dir": None,
        "assets_dir": None,
        "natives_dir": None,
        "mods_dir": None,
        "saves_dir": None,
        "loader": "unknown",
        "mc_version": "unknown",
        "available_versions": [],
    }
    if not p.exists():
        return result

    # Case 1: User gave a .minecraft root directly
    if (p / "versions").is_dir() and not _find_version_json(p):
        mc_root = p
        versions = _list_versions_in_root(mc_root)
        result["mc_root"] = str(mc_root)
        result["available_versions"] = versions
        if versions:
            first_ver = Path(versions[0]["path"])
            return resolve_mc_paths(str(first_ver))
        return result

    # Case 2: User gave a version folder like .minecraft/versions/1.21.1-NeoForge_21.1.252
    version_dir = p
    vjson = _find_version_json(version_dir)
    mc_root = _find_mc_root(version_dir)

    result["version_dir"] = str(version_dir)
    result["mc_root"] = str(mc_root) if mc_root else str(version_dir)
    if mc_root and (mc_root / "versions").is_dir():
        result["available_versions"] = _list_versions_in_root(mc_root)

    if vjson:
        result["version_json"] = str(vjson)
        result["version_id"] = vjson.stem
        vjar = version_dir / f"{vjson.stem}.jar"
        if vjar.exists():
            result["version_jar"] = str(vjar)
        meta = inspect_version_json(vjson)
        result["loader"] = meta["loader"]
        result["mc_version"] = meta["mc_version"]
        result["main_class"] = meta["main_class"]
        result["inherits_from"] = meta.get("inherits_from")

    if mc_root:
        if (mc_root / "libraries").is_dir():
            result["libraries_dir"] = str(mc_root / "libraries")
        if (mc_root / "assets").is_dir():
            result["assets_dir"] = str(mc_root / "assets")

    # Natives directory
    for cand in [
        version_dir / f"{version_dir.name}-natives",
        version_dir / "natives",
    ]:
        if cand.is_dir():
            result["natives_dir"] = str(cand)
            break
    if not result["natives_dir"]:
        for sub in version_dir.glob("*-natives"):
            if sub.is_dir():
                result["natives_dir"] = str(sub)
                break

    # Mods & saves (version-isolated first, fallback to mc_root)
    if (version_dir / "mods").is_dir():
        result["mods_dir"] = str(version_dir / "mods")
    elif mc_root and (mc_root / "mods").is_dir():
        result["mods_dir"] = str(mc_root / "mods")

    if (version_dir / "saves").is_dir():
        result["saves_dir"] = str(version_dir / "saves")
    elif mc_root and (mc_root / "saves").is_dir():
        result["saves_dir"] = str(mc_root / "saves")

    return result


def _find_version_json(folder: Path) -> Path | None:
    exact = folder / f"{folder.name}.json"
    if exact.is_file():
        return exact
    for jf in folder.glob("*.json"):
        try:
            data = json.loads(jf.read_text(encoding="utf-8"))
            if isinstance(data, dict) and ("mainClass" in data or "libraries" in data):
                return jf
        except Exception:
            continue
    return None


def _find_mc_root(version_dir: Path) -> Path | None:
    # Check parent.parent (standard .minecraft/versions/<ver>)
    for anc in [version_dir.parent.parent, version_dir.parent, version_dir]:
        if (anc / "libraries").is_dir() or (anc / "assets").is_dir():
            return anc
    return None


def _list_versions_in_root(mc_root: Path) -> list[dict[str, Any]]:
    vroot = mc_root / "versions"
    out = []
    if not vroot.is_dir():
        return out
    for sub in sorted(vroot.iterdir()):
        if not sub.is_dir():
            continue
        vj = _find_version_json(sub)
        if not vj:
            continue
        meta = inspect_version_json(vj)
        out.append({
            "id": vj.stem,
            "path": str(sub),
            "loader": meta["loader"],
            "mc_version": meta["mc_version"],
            "has_mods": (sub / "mods").is_dir(),
        })
    return out


def inspect_version_json(vjson_path: Path) -> dict[str, Any]:
    data = json.loads(vjson_path.read_text(encoding="utf-8"))
    main_cls = str(data.get("mainClass", ""))
    vid = str(data.get("id", vjson_path.stem))
    inherits = data.get("inheritsFrom")
    client_ver = data.get("clientVersion")

    game_args = []
    if isinstance(data.get("arguments"), dict):
        for item in data["arguments"].get("game", []):
            if isinstance(item, str):
                game_args.append(item)

    raw_text = (vid + " " + main_cls + " " + " ".join(game_args)).lower()
    if "neoforge" in raw_text or "--fml.neoforgeversion" in raw_text:
        loader = "neoforge"
    elif "fabric" in raw_text or "knotclient" in raw_text:
        loader = "fabric"
    elif "quilt" in raw_text:
        loader = "quilt"
    elif "forge" in raw_text or "modlauncher" in raw_text or "fml" in raw_text:
        loader = "forge"
    else:
        loader = "vanilla"

    mc_version = client_ver or inherits
    if not mc_version:
        for i, arg in enumerate(game_args):
            if arg in ("--fml.mcVersion", "--fml.mcversion") and i + 1 < len(game_args):
                mc_version = game_args[i + 1]
                break
    if not mc_version:
        m = re.search(r"(\d+\.\d+(?:\.\d+)?)", vid)
        mc_version = m.group(1) if m else "unknown"

    return {
        "id": vid,
        "loader": loader,
        "mc_version": str(mc_version),
        "main_class": main_cls,
        "inherits_from": inherits,
    }


def scan_mods_directory(mods_dir: str | None) -> list[dict[str, Any]]:
    """Scan all mod jars across NeoForge, Forge, Fabric, Quilt, and legacy Forge."""
    if not mods_dir:
        return []
    p = Path(mods_dir)
    if not p.is_dir():
        return []

    mods: list[dict[str, Any]] = []
    for jar_path in sorted(p.iterdir()):
        if not jar_path.is_file():
            continue
        name = jar_path.name
        disabled = name.endswith(".disabled")
        if not (name.endswith(".jar") or name.endswith(".jar.disabled")):
            continue
        info = _inspect_mod_jar(jar_path)
        info["file"] = name
        info["path"] = str(jar_path)
        info["size_bytes"] = jar_path.stat().st_size
        info["disabled"] = disabled
        mods.append(info)
    return mods


def _inspect_mod_jar(jar_path: Path) -> dict[str, Any]:
    info: dict[str, Any] = {
        "mod_id": jar_path.stem,
        "name": jar_path.stem,
        "version": "unknown",
        "loader": "unknown",
        "description": "",
        "namespaces": [],
        "provides_mcp": False,
        "lang_counts": {"items": 0, "blocks": 0, "entities": 0, "keys": 0, "effects": 0},
        "recipe_count": 0,
    }
    try:
        with zipfile.ZipFile(jar_path, "r") as zf:
            names = set(zf.namelist())

            # 1. NeoForge neoforge.mods.toml / Forge mods.toml
            for toml_path, loader_name in [
                ("META-INF/neoforge.mods.toml", "neoforge"),
                ("META-INF/mods.toml", "forge"),
            ]:
                if toml_path in names:
                    try:
                        parsed = tomllib.loads(zf.read(toml_path).decode("utf-8", errors="ignore"))
                        mod_entries = parsed.get("mods", [])
                        if mod_entries and isinstance(mod_entries[0], dict):
                            m0 = mod_entries[0]
                            info["mod_id"] = str(m0.get("modId", info["mod_id"]))
                            info["name"] = str(m0.get("displayName", info["mod_id"]))
                            info["version"] = str(m0.get("version", "unknown"))
                            info["description"] = str(m0.get("description", "")).strip()[:240]
                            info["loader"] = loader_name
                    except Exception:
                        pass
                    break

            # 2. Fabric fabric.mod.json
            if info["loader"] == "unknown" and "fabric.mod.json" in names:
                try:
                    parsed = json.loads(zf.read("fabric.mod.json").decode("utf-8", errors="ignore"))
                    info["mod_id"] = str(parsed.get("id", info["mod_id"]))
                    info["name"] = str(parsed.get("name", info["mod_id"]))
                    info["version"] = str(parsed.get("version", "unknown"))
                    info["description"] = str(parsed.get("description", "")).strip()[:240]
                    info["loader"] = "fabric"
                except Exception:
                    pass

            # 3. Quilt quilt.mod.json
            if info["loader"] == "unknown" and "quilt.mod.json" in names:
                try:
                    parsed = json.loads(zf.read("quilt.mod.json").decode("utf-8", errors="ignore"))
                    ql = parsed.get("quilt_loader", {})
                    meta = ql.get("metadata", {})
                    info["mod_id"] = str(ql.get("id", info["mod_id"]))
                    info["name"] = str(meta.get("name", info["mod_id"]))
                    info["version"] = str(ql.get("version", "unknown"))
                    info["description"] = str(meta.get("description", "")).strip()[:240]
                    info["loader"] = "quilt"
                except Exception:
                    pass

            # 4. Legacy mcmod.info
            if info["loader"] == "unknown" and "mcmod.info" in names:
                try:
                    parsed = json.loads(zf.read("mcmod.info").decode("utf-8", errors="ignore"))
                    entry = parsed[0] if isinstance(parsed, list) and parsed else (
                        parsed.get("modList", [{}])[0] if isinstance(parsed, dict) else {}
                    )
                    if isinstance(entry, dict):
                        info["mod_id"] = str(entry.get("modid", info["mod_id"]))
                        info["name"] = str(entry.get("name", info["mod_id"]))
                        info["version"] = str(entry.get("version", "unknown"))
                        info["description"] = str(entry.get("description", "")).strip()[:240]
                        info["loader"] = "forge-legacy"
                except Exception:
                    pass

            # Detect external MCP mods
            lower_id = info["mod_id"].lower()
            if "mcp" in lower_id or any("McpServer" in n for n in names):
                info["provides_mcp"] = True

            # Scan namespaces, lang files, recipes
            namespaces: set[str] = set()
            recipe_count = 0
            lang_files: list[str] = []
            for n in names:
                if n.startswith("assets/"):
                    parts = n.split("/")
                    if len(parts) >= 2 and parts[1]:
                        namespaces.add(parts[1])
                    if len(parts) == 4 and parts[2] == "lang" and parts[3] in ("en_us.json", "zh_cn.json"):
                        lang_files.append(n)
                elif n.startswith("data/"):
                    parts = n.split("/")
                    if len(parts) >= 2 and parts[1]:
                        namespaces.add(parts[1])
                    if len(parts) >= 4 and parts[2] in ("recipe", "recipes") and n.endswith(".json"):
                        recipe_count += 1
            info["namespaces"] = sorted(namespaces)
            info["recipe_count"] = recipe_count

            # Count items/blocks/entities/keybinds from lang files
            seen_keys: set[str] = set()
            for lf in lang_files:
                try:
                    lang_data = json.loads(zf.read(lf).decode("utf-8", errors="ignore"))
                    if isinstance(lang_data, dict):
                        seen_keys.update(lang_data.keys())
                except Exception:
                    pass
            info["lang_counts"] = {
                "items": sum(1 for k in seen_keys if k.startswith("item.")),
                "blocks": sum(1 for k in seen_keys if k.startswith("block.")),
                "entities": sum(1 for k in seen_keys if k.startswith("entity.")),
                "keys": sum(1 for k in seen_keys if k.startswith("key.")),
                "effects": sum(1 for k in seen_keys if k.startswith("effect.")),
            }
    except Exception as exc:
        info["scan_error"] = str(exc)
    return info


def extract_static_mod_catalog(mods_dir: str | None, category: str = "all", mod_id: str | None = None, query: str | None = None, limit: int = 150) -> dict[str, Any]:
    """Static cross-version mod registry extractor directly from mod JARs (items, blocks, entities, keys, recipes)."""
    if not mods_dir:
        return {"ok": True, "source": "static_jar_scanner", "entries": [], "totalMatched": 0}
    p = Path(mods_dir)
    if not p.is_dir():
        return {"ok": True, "source": "static_jar_scanner", "entries": [], "totalMatched": 0}

    cat = (category or "all").lower()
    prefix_map = {
        "item": "item.",
        "items": "item.",
        "block": "block.",
        "blocks": "block.",
        "entity": "entity.",
        "entity_type": "entity.",
        "entities": "entity.",
        "key": "key.",
        "keybindings": "key.",
        "effect": "effect.",
        "mob_effect": "effect.",
    }
    wanted_prefix = prefix_map.get(cat)
    mod_filter = (mod_id or "").strip().lower()
    q = (query or "").strip().lower()

    entries: list[dict[str, Any]] = []
    seen_ids: set[str] = set()

    for jar_path in sorted(p.glob("*.jar")):
        try:
            with zipfile.ZipFile(jar_path, "r") as zf:
                names = zf.namelist()
                if cat in ("recipe", "recipes"):
                    for n in names:
                        if n.startswith("data/") and ("/recipe/" in n or "/recipes/" in n) and n.endswith(".json"):
                            parts = n.split("/")
                            ns = parts[1]
                            if mod_filter and ns.lower() != mod_filter:
                                continue
                            rid = f"{ns}:{Path(n).stem}"
                            if q and q not in rid.lower():
                                continue
                            if rid in seen_ids:
                                continue
                            seen_ids.add(rid)
                            entries.append({"id": rid, "namespace": ns, "category": "recipe", "jar": jar_path.name})
                    continue

                for n in names:
                    if not (n.startswith("assets/") and "/lang/" in n and n.endswith(("zh_cn.json", "en_us.json"))):
                        continue
                    ns = n.split("/")[1]
                    if mod_filter and ns.lower() != mod_filter:
                        continue
                    try:
                        lang = json.loads(zf.read(n).decode("utf-8", errors="ignore"))
                    except Exception:
                        continue
                    if not isinstance(lang, dict):
                        continue
                    for k, label in lang.items():
                        if wanted_prefix and not k.startswith(wanted_prefix):
                            continue
                        if not wanted_prefix and not k.startswith(("item.", "block.", "entity.", "key.", "effect.")):
                            continue
                        hay = f"{k} {label}".lower()
                        if q and q not in hay:
                            continue
                        if k in seen_ids:
                            continue
                        seen_ids.add(k)
                        entries.append({
                            "id": k,
                            "displayName": str(label),
                            "namespace": ns,
                            "category": k.split(".")[0],
                            "jar": jar_path.name,
                        })
        except Exception:
            continue

    entries.sort(key=lambda x: x["id"])
    return {
        "ok": True,
        "source": "static_jar_scanner",
        "totalMatched": len(entries),
        "entries": entries[: max(1, min(500, limit))],
    }


def list_saves(saves_dir: str | None) -> list[dict[str, Any]]:
    if not saves_dir:
        return []
    p = Path(saves_dir)
    if not p.is_dir():
        return []
    worlds = []
    for sub in sorted(p.iterdir()):
        if sub.is_dir() and (sub / "level.dat").is_file():
            worlds.append({
                "folder": sub.name,
                "path": str(sub),
                "modified_ts": int(sub.stat().st_mtime),
            })
    worlds.sort(key=lambda x: x["modified_ts"], reverse=True)
    return worlds
