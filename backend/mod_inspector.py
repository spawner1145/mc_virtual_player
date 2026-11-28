"""Deep Mod JAR, Resource, Bytecode Search & Java Source Decompilation Engine (100% Python, all MC versions/loaders).

Allows external AI agents via MCP to:
1. Inspect any installed mod JAR's packages, classes, resources, recipes, lang files, and game configs.
2. Read internal JAR JSON/text resources (recipes, tooltips, guidebooks, skill/data definitions, configs).
3. Search classes by name OR JVM constant pool strings (e.g. finding which class handles a keybind/item/skill).
4. Locate local Java sources or decompile .class files into readable Java source via CFR (cached) with javap fallback.
5. Explain any mod feature/item/skill in a single call (lang + tooltips + recipes + data JSONs + decompiled logic classes).
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import shutil
import struct
import subprocess
import tempfile
import zipfile
from pathlib import Path
from typing import Any

import httpx

import mc_scanner
from config_store import DATA_DIR, config_store

TOOLS_DIR = DATA_DIR / "tools"
DECOMPILE_CACHE_DIR = DATA_DIR / "decompile_cache"
CFR_VERSION = "0.152"
CFR_JAR_PATH = TOOLS_DIR / f"cfr-{CFR_VERSION}.jar"
CFR_DOWNLOAD_URLS = [
    f"https://repo1.maven.org/maven2/org/benf/cfr/{CFR_VERSION}/cfr-{CFR_VERSION}.jar",
    f"https://github.com/leibnitz27/cfr/releases/download/{CFR_VERSION}/cfr-{CFR_VERSION}.jar",
]

_cfr_download_lock = asyncio.Lock()
_mod_scan_cache: dict[str, tuple[tuple[int, float], list[dict[str, Any]]]] = {}

# Category heuristics for highlighting important gameplay/logic classes
_CLASS_CATEGORY_PATTERNS: list[tuple[str, tuple[str, ...]]] = [
    ("items_weapons", ("item", "weapon", "sword", "tool", "armor", "gunbai", "wand")),
    ("blocks", ("block", "tile", "blockentity")),
    ("entities", ("entity", "mob", "boss", "projectile")),
    ("skills_abilities", ("skill", "ability", "jutsu", "magic", "spell", "power", "technique", "combo", "attack")),
    ("keybindings_input", ("key", "input", "hotkey", "control")),
    ("commands", ("command", "cmd")),
    ("network_packets", ("packet", "network", "payload", "message", "sync")),
    ("gui_screens", ("screen", "gui", "menu", "container", "hud", "overlay")),
    ("events_handlers", ("event", "handler", "listener", "hook", "tick")),
    ("mixins", ("mixin",)),
    ("registries_init", ("registry", "registries", "moditems", "modblocks", "modentities", "init")),
]


def resolve_mod_environment(bot_id: str | None = None, game_dir_override: str | None = None) -> dict[str, Any]:
    """Resolve mods_dir, config_dir, and local source dirs for a bot or global config."""
    cfg = config_store.get_all()
    raw_dir = (game_dir_override or "").strip()
    if not raw_dir and bot_id:
        b = config_store.get_bot(bot_id)
        if b and (b.get("mc_game_dir") or "").strip():
            raw_dir = str(b["mc_game_dir"]).strip()
    if not raw_dir:
        raw_dir = str(cfg.get("mc_game_dir", "")).strip()

    scan = mc_scanner.resolve_mc_paths(raw_dir)
    mods_dir = scan.get("mods_dir")
    version_dir = Path(scan["version_dir"]) if scan.get("version_dir") else None
    mc_root = Path(scan["mc_root"]) if scan.get("mc_root") else None

    config_dir: str | None = None
    for cand in [
        version_dir / "config" if version_dir else None,
        mc_root / "config" if mc_root else None,
    ]:
        if cand and cand.is_dir():
            config_dir = str(cand)
            break

    source_dirs = [str(Path(p).expanduser()) for p in (cfg.get("mod_source_dirs") or []) if str(p).strip()]
    return {
        "game_dir": raw_dir,
        "mods_dir": mods_dir,
        "config_dir": config_dir,
        "source_dirs": source_dirs,
        "scan": scan,
    }


def _find_java_and_javap() -> tuple[str, str | None]:
    cfg_java = str(config_store.get_all().get("java_path", "") or "").strip()
    java_exe = cfg_java if cfg_java and Path(cfg_java).is_file() else (shutil.which("java") or "java")

    javap_exe: str | None = None
    if java_exe and Path(java_exe).is_file():
        sibling = Path(java_exe).parent / ("javap.exe" if os.name == "nt" else "javap")
        if sibling.is_file():
            javap_exe = str(sibling)
    if not javap_exe:
        javap_exe = shutil.which("javap")
    return java_exe, javap_exe


def _list_mod_jars(mods_dir: str | None) -> list[dict[str, Any]]:
    if not mods_dir:
        return []
    p = Path(mods_dir)
    if not p.is_dir():
        return []
    jars = list(p.glob("*.jar"))
    sig = (len(jars), max((j.stat().st_mtime for j in jars), default=0.0))
    cached = _mod_scan_cache.get(mods_dir)
    if cached and cached[0] == sig:
        return cached[1]
    mods = mc_scanner.scan_mods_directory(mods_dir)
    _mod_scan_cache[mods_dir] = (sig, mods)
    return mods


def resolve_mod_jar(mod_id_or_jar: str, mods_dir: str | None) -> dict[str, Any] | None:
    """Resolve a modId, namespace, display name, or JAR filename to its metadata + JAR path."""
    if not mods_dir or not mod_id_or_jar:
        return None
    needle = mod_id_or_jar.strip().lower()
    mods = _list_mod_jars(mods_dir)

    # 1. Exact mod_id or jar filename match
    for m in mods:
        if m.get("mod_id", "").lower() == needle or m.get("jar", "").lower() == needle:
            return m
    # 2. Normalized underscore/hyphen match
    norm = needle.replace("-", "_")
    for m in mods:
        if m.get("mod_id", "").lower().replace("-", "_") == norm:
            return m
    # 3. Substring match on mod_id, name, or jar
    for m in mods:
        hay = f"{m.get('mod_id', '')} {m.get('name', '')} {m.get('jar', '')}".lower()
        if needle in hay or norm in hay.replace("-", "_"):
            return m
    # 4. Namespace check inside JAR assets/data
    for m in mods:
        try:
            with zipfile.ZipFile(m["path"], "r") as zf:
                for n in zf.namelist():
                    if n.startswith((f"assets/{needle}/", f"data/{needle}/")):
                        return m
        except Exception:
            continue
    return None


def extract_class_constant_pool_strings(raw: bytes) -> list[str]:
    """Fast pure-Python JVM .class constant pool parser (JVMS §4.4) returning UTF-8 strings."""
    if len(raw) < 10 or raw[:4] != b"\xca\xfe\xba\xbe":
        return []
    try:
        cp_count = struct.unpack(">H", raw[8:10])[0]
    except struct.error:
        return []

    pos = 10
    n = len(raw)
    utf8_entries: dict[int, str] = {}
    idx = 1
    while idx < cp_count and pos < n:
        tag = raw[pos]
        pos += 1
        if tag == 1:  # CONSTANT_Utf8
            if pos + 2 > n:
                break
            length = struct.unpack(">H", raw[pos:pos + 2])[0]
            pos += 2
            if pos + length > n:
                break
            try:
                utf8_entries[idx] = raw[pos:pos + length].decode("utf-8", errors="ignore")
            except Exception:
                pass
            pos += length
            idx += 1
        elif tag in (3, 4, 9, 10, 11, 12, 17, 18):  # 4-byte payload
            pos += 4
            idx += 1
        elif tag in (5, 6):  # Long, Double: 8-byte payload, consumes 2 pool slots
            pos += 8
            idx += 2
        elif tag in (7, 8, 16, 19, 20):  # 2-byte payload
            pos += 2
            idx += 1
        elif tag == 15:  # MethodHandle: 3-byte payload
            pos += 3
            idx += 1
        else:
            break
    return list(utf8_entries.values())


def _categorize_class(class_name: str) -> str | None:
    low = class_name.lower()
    for cat, needles in _CLASS_CATEGORY_PATTERNS:
        if any(k in low for k in needles):
            return cat
    return None


def _matching_config_files(config_dir: str | None, mod_id: str) -> list[dict[str, Any]]:
    if not config_dir or not Path(config_dir).is_dir():
        return []
    base = Path(config_dir)
    needle = mod_id.lower().replace("-", "_")
    tokens = [t for t in re.split(r"[-_]", needle) if len(t) >= 3]
    found: list[dict[str, Any]] = []
    for p in sorted(base.rglob("*")):
        if not p.is_file():
            continue
        rel = p.relative_to(base).as_posix()
        low = rel.lower().replace("-", "_")
        if needle in low or (tokens and any(t in low for t in tokens)):
            found.append({
                "path": f"config/{rel}",
                "size": p.stat().st_size,
            })
            if len(found) >= 30:
                break
    return found


def inspect_mod_jar(
    mod_id: str,
    bot_id: str | None = None,
    include_classes: bool = True,
    class_filter: str = "",
    limit: int = 120,
) -> dict[str, Any]:
    """Inspect a mod JAR's packages, key classes, resources, recipes, lang files, and matching game configs."""
    env = resolve_mod_environment(bot_id=bot_id)
    mod = resolve_mod_jar(mod_id, env["mods_dir"])
    if not mod:
        avail = [m.get("mod_id") for m in _list_mod_jars(env["mods_dir"])]
        return {"ok": False, "error": f"Mod not found: {mod_id}", "availableMods": avail}

    jar_path = Path(mod["path"])
    cfilter = (class_filter or "").strip().lower()
    lim = max(1, min(400, int(limit or 120)))

    top_classes: list[str] = []
    inner_class_count = 0
    package_counts: dict[str, int] = {}
    categorized: dict[str, list[str]] = {cat: [] for cat, _ in _CLASS_CATEGORY_PATTERNS}
    lang_files: list[str] = []
    recipe_files: list[str] = []
    guidebook_files: list[str] = []
    mixin_configs: list[str] = []
    data_jsons: list[str] = []
    namespaces: set[str] = set()

    with zipfile.ZipFile(jar_path, "r") as zf:
        for name in zf.namelist():
            if name.endswith("/"):
                continue
            if name.endswith(".class"):
                if "$" in name:
                    inner_class_count += 1
                    continue
                fqcn = name[:-6].replace("/", ".")
                pkg = fqcn.rsplit(".", 1)[0] if "." in fqcn else "(default)"
                package_counts[pkg] = package_counts.get(pkg, 0) + 1
                cat = _categorize_class(fqcn)
                if cat and len(categorized[cat]) < 25:
                    categorized[cat].append(fqcn)
                if not cfilter or cfilter in fqcn.lower():
                    top_classes.append(fqcn)
            else:
                parts = name.split("/")
                if len(parts) >= 2 and parts[0] in ("assets", "data"):
                    namespaces.add(parts[1])
                low = name.lower()
                if low.startswith("assets/") and "/lang/" in low and low.endswith(".json"):
                    lang_files.append(name)
                elif low.startswith("data/") and ("/recipe/" in low or "/recipes/" in low) and low.endswith(".json"):
                    recipe_files.append(name)
                elif ("patchouli" in low or "guide" in low or "book" in low) and low.endswith(".json"):
                    guidebook_files.append(name)
                elif "mixin" in low and low.endswith(".json"):
                    mixin_configs.append(name)
                elif low.startswith("data/") and low.endswith(".json"):
                    data_jsons.append(name)

    sorted_pkgs = sorted(package_counts.items(), key=lambda kv: (-kv[1], kv[0]))
    non_empty_cats = {k: v for k, v in categorized.items() if v}

    res: dict[str, Any] = {
        "ok": True,
        "mod": {
            "modId": mod.get("mod_id"),
            "name": mod.get("name"),
            "version": mod.get("version"),
            "loader": mod.get("loader"),
            "description": mod.get("description"),
            "jar": mod.get("jar"),
            "jarPath": str(jar_path),
            "sizeMb": round(jar_path.stat().st_size / (1024 * 1024), 2),
        },
        "namespaces": sorted(namespaces),
        "classStats": {
            "topLevelClasses": sum(package_counts.values()),
            "innerClasses": inner_class_count,
            "packageCount": len(package_counts),
            "topPackages": [{"package": p, "classes": c} for p, c in sorted_pkgs[:40]],
        },
        "classHighlights": non_empty_cats,
        "resources": {
            "langFiles": lang_files[:30],
            "recipeCount": len(recipe_files),
            "sampleRecipes": recipe_files[:30],
            "guidebookFiles": guidebook_files[:30],
            "mixinConfigs": mixin_configs[:15],
            "otherDataJsonCount": len(data_jsons),
            "sampleDataJsons": data_jsons[:40],
        },
        "configFiles": _matching_config_files(env["config_dir"], str(mod.get("mod_id", mod_id))),
        "hint": "Use `read_mod_resource` to inspect JSON/lang/config files, `search_mod_classes` to locate logic by keyword, or `decompile_mod_class` to read Java source code.",
    }
    if include_classes:
        res["classes"] = top_classes[:lim]
        res["classesMatched"] = len(top_classes)
        res["classesTruncated"] = len(top_classes) > lim
    return res


def read_mod_resource(
    mod_id: str,
    resource_path: str,
    bot_id: str | None = None,
    query: str = "",
    max_chars: int = 16000,
) -> dict[str, Any]:
    """Read any text/JSON resource inside a mod JAR OR a file under game `config/` (prefix `config/`)."""
    env = resolve_mod_environment(bot_id=bot_id)
    rpath = (resource_path or "").strip().lstrip("/")
    if not rpath:
        return {"ok": False, "error": "resourcePath is required"}
    lim = max(500, min(60000, int(max_chars or 16000)))
    q = (query or "").strip().lower()

    # Case 1: Read from game config/ directory
    if rpath.startswith("config/"):
        if not env["config_dir"]:
            return {"ok": False, "error": "Minecraft config directory not found"}
        cfg_root = Path(env["config_dir"]).resolve()
        target = (cfg_root / rpath[len("config/"):]).resolve()
        if not str(target).startswith(str(cfg_root)) or not target.is_file():
            return {"ok": False, "error": f"Config file not found: {rpath}"}
        raw_text = target.read_text(encoding="utf-8", errors="replace")
        return _format_resource_output(str(target), raw_text, q, lim, source="game_config")

    # Case 2: Read from inside mod JAR
    mod = resolve_mod_jar(mod_id, env["mods_dir"])
    if not mod:
        return {"ok": False, "error": f"Mod not found: {mod_id}"}
    jar_path = Path(mod["path"])
    with zipfile.ZipFile(jar_path, "r") as zf:
        names = zf.namelist()
        resolved = rpath if rpath in names else None
        if not resolved:
            low = rpath.lower()
            matches = [n for n in names if low in n.lower() and not n.endswith("/")]
            if len(matches) == 1:
                resolved = matches[0]
            elif matches:
                return {
                    "ok": False,
                    "error": f"Resource '{rpath}' matched multiple files; please pick an exact path.",
                    "candidates": matches[:30],
                }
            else:
                return {"ok": False, "error": f"Resource not found in {jar_path.name}: {rpath}"}
        raw_bytes = zf.read(resolved)

    if len(raw_bytes) > 5 * 1024 * 1024:
        return {"ok": False, "error": f"Resource too large to read as text ({len(raw_bytes)} bytes): {resolved}"}
    raw_text = raw_bytes.decode("utf-8", errors="replace")
    return _format_resource_output(f"{jar_path.name}!/{resolved}", raw_text, q, lim, source="mod_jar")


def _format_resource_output(path_label: str, raw_text: str, query: str, max_chars: int, source: str) -> dict[str, Any]:
    # If JSON and query provided, filter matching key/values for compact output
    if query:
        try:
            parsed = json.loads(raw_text)
            if isinstance(parsed, dict):
                filtered = {
                    k: v for k, v in parsed.items()
                    if query in str(k).lower() or query in json.dumps(v, ensure_ascii=False).lower()
                }
                rendered = json.dumps(filtered, indent=2, ensure_ascii=False)
                truncated = len(rendered) > max_chars
                return {
                    "ok": True,
                    "source": source,
                    "path": path_label,
                    "filteredKeys": len(filtered),
                    "totalKeys": len(parsed),
                    "truncated": truncated,
                    "content": rendered[:max_chars],
                }
        except Exception:
            pass
        # Line-based text filter
        lines = [f"L{i+1}: {line}" for i, line in enumerate(raw_text.splitlines()) if query in line.lower()]
        rendered = "\n".join(lines)
        truncated = len(rendered) > max_chars
        return {
            "ok": True,
            "source": source,
            "path": path_label,
            "matchedLines": len(lines),
            "truncated": truncated,
            "content": rendered[:max_chars],
        }

    # Pretty-print small JSON if minified
    rendered = raw_text
    if len(raw_text) < 250_000:
        try:
            parsed = json.loads(raw_text)
            rendered = json.dumps(parsed, indent=2, ensure_ascii=False)
        except Exception:
            pass
    truncated = len(rendered) > max_chars
    return {
        "ok": True,
        "source": source,
        "path": path_label,
        "totalChars": len(rendered),
        "truncated": truncated,
        "content": rendered[:max_chars],
    }


def search_mod_classes(
    query: str,
    mod_id: str = "",
    bot_id: str | None = None,
    search_content: bool = True,
    include_inner: bool = False,
    limit: int = 40,
) -> dict[str, Any]:
    """Search mod .class files by class name AND JVM constant pool strings/symbols."""
    q_raw = (query or "").strip()
    if not q_raw:
        return {"ok": False, "error": "query is required"}
    env = resolve_mod_environment(bot_id=bot_id)
    lim = max(1, min(120, int(limit or 40)))

    if mod_id:
        mod = resolve_mod_jar(mod_id, env["mods_dir"])
        if not mod:
            return {"ok": False, "error": f"Mod not found: {mod_id}"}
        target_mods = [mod]
    else:
        target_mods = _list_mod_jars(env["mods_dir"])

    tokens = [t.lower() for t in re.split(r"[\s,|]+", q_raw) if t.strip()]
    primary = q_raw.lower()
    hits: list[dict[str, Any]] = []
    scanned_classes = 0

    for m in target_mods:
        jar_path = Path(m["path"])
        try:
            with zipfile.ZipFile(jar_path, "r") as zf:
                for entry in zf.namelist():
                    if not entry.endswith(".class"):
                        continue
                    if not include_inner and "$" in entry:
                        continue
                    scanned_classes += 1
                    fqcn = entry[:-6].replace("/", ".")
                    fqcn_low = fqcn.lower()
                    simple_low = fqcn.rsplit(".", 1)[-1].lower()

                    score = 0
                    matched_via: list[str] = []
                    matched_constants: list[str] = []

                    if primary == simple_low or primary == fqcn_low:
                        score += 100
                        matched_via.append("exact_name")
                    elif primary in simple_low:
                        score += 70
                        matched_via.append("simple_name")
                    elif primary in fqcn_low:
                        score += 45
                        matched_via.append("class_name")
                    elif len(tokens) > 1 and all(t in fqcn_low for t in tokens):
                        score += 55
                        matched_via.append("all_tokens_name")

                    if search_content and score < 100:
                        try:
                            raw = zf.read(entry)
                            # Fast byte pre-check before parsing constant pool
                            raw_low = raw.lower()
                            if any(t.encode("utf-8") in raw_low for t in tokens):
                                consts = extract_class_constant_pool_strings(raw)
                                for s in consts:
                                    sl = s.lower()
                                    if primary in sl or (len(tokens) > 1 and all(t in sl for t in tokens)):
                                        if len(s) <= 220 and s not in matched_constants:
                                            matched_constants.append(s)
                                        if len(matched_constants) >= 8:
                                            break
                                if matched_constants:
                                    score += 30 + min(25, len(matched_constants) * 5)
                                    matched_via.append("constant_pool")
                        except Exception:
                            pass

                    if score > 0:
                        # Slight boost for gameplay logic classes over pure client renderers/models
                        if any(k in simple_low for k in ("render", "model", "layer", "geo")):
                            score -= 10
                        elif any(k in simple_low for k in ("item", "skill", "ability", "key", "event", "handler", "entity", "command", "packet")):
                            score += 8
                        hits.append({
                            "score": score,
                            "modId": m.get("mod_id"),
                            "jar": m.get("jar"),
                            "className": fqcn,
                            "category": _categorize_class(fqcn),
                            "matchedVia": matched_via,
                            "matchedStrings": matched_constants,
                        })
        except Exception:
            continue

    hits.sort(key=lambda h: (-h["score"], h["className"]))
    return {
        "ok": True,
        "query": q_raw,
        "modsSearched": len(target_mods),
        "classesScanned": scanned_classes,
        "totalMatches": len(hits),
        "matches": hits[:lim],
    }


def _find_local_source_file(class_name: str, mod_jar: Path | None, source_dirs: list[str]) -> tuple[str, str] | None:
    """Check user-configured source directories or sibling *-sources.jar for exact original Java source."""
    outer_class = class_name.split("$", 1)[0]
    rel_java = outer_class.replace(".", "/") + ".java"

    # 1. Check sibling *-sources.jar next to mod jar
    if mod_jar and mod_jar.is_file():
        stem = mod_jar.stem
        for cand in [
            mod_jar.with_name(f"{stem}-sources.jar"),
            mod_jar.with_name(f"{stem}-dev-sources.jar"),
        ]:
            if cand.is_file():
                try:
                    with zipfile.ZipFile(cand, "r") as zf:
                        if rel_java in zf.namelist():
                            return (f"{cand.name}!/{rel_java}", zf.read(rel_java).decode("utf-8", errors="replace"))
                except Exception:
                    pass
        # Also check if sources were bundled inside the mod JAR itself
        try:
            with zipfile.ZipFile(mod_jar, "r") as zf:
                for prefix in ("", "src/main/java/", "sources/"):
                    cand_entry = prefix + rel_java
                    if cand_entry in zf.namelist():
                        return (f"{mod_jar.name}!/{cand_entry}", zf.read(cand_entry).decode("utf-8", errors="replace"))
        except Exception:
            pass

    # 2. Check configured local source directories
    for sdir in source_dirs:
        root = Path(sdir)
        if not root.is_dir():
            continue
        for sub in (
            root / rel_java,
            root / "src" / "main" / "java" / rel_java,
            root / "common" / "src" / "main" / "java" / rel_java,
            root / "neoforge" / "src" / "main" / "java" / rel_java,
            root / "fabric" / "src" / "main" / "java" / rel_java,
            root / "forge" / "src" / "main" / "java" / rel_java,
        ):
            if sub.is_file():
                return (str(sub), sub.read_text(encoding="utf-8", errors="replace"))
    return None


async def _ensure_cfr_jar() -> Path | None:
    """Ensure CFR Java decompiler JAR is available locally (downloads once to data/tools/)."""
    if CFR_JAR_PATH.is_file() and CFR_JAR_PATH.stat().st_size > 500_000:
        return CFR_JAR_PATH
    async with _cfr_download_lock:
        if CFR_JAR_PATH.is_file() and CFR_JAR_PATH.stat().st_size > 500_000:
            return CFR_JAR_PATH
        TOOLS_DIR.mkdir(parents=True, exist_ok=True)
        tmp_path = CFR_JAR_PATH.with_suffix(".jar.tmp")
        async with httpx.AsyncClient(timeout=httpx.Timeout(25.0, connect=6.0), follow_redirects=True) as client:
            for url in CFR_DOWNLOAD_URLS:
                try:
                    r = await client.get(url)
                    if r.status_code == 200 and len(r.content) > 500_000 and r.content[:2] == b"PK":
                        tmp_path.write_bytes(r.content)
                        tmp_path.replace(CFR_JAR_PATH)
                        return CFR_JAR_PATH
                except Exception:
                    continue
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)
    return None


def _filter_java_methods(source: str, method_filter: str) -> str:
    """Filter decompiled Java source to package/class header + matching methods."""
    needle = method_filter.strip().lower()
    if not needle:
        return source
    lines = source.splitlines()
    out: list[str] = []
    # Keep header (package, imports, class declaration)
    class_decl_idx = 0
    for i, line in enumerate(lines):
        if re.search(r"\b(class|interface|enum|record)\s+\w+", line):
            class_decl_idx = i
            break
    header = lines[: min(len(lines), class_decl_idx + 2)]
    out.extend(header)
    out.append(f"    // === Filtered by methodFilter='{method_filter}' ===")

    i = class_decl_idx + 1
    matched_blocks = 0
    while i < len(lines):
        line = lines[i]
        if needle in line.lower():
            # Capture enclosing block if it opens a brace
            start = max(class_decl_idx + 1, i - 2)
            brace_depth = 0
            saw_brace = False
            end = i
            for j in range(i, min(len(lines), i + 250)):
                brace_depth += lines[j].count("{") - lines[j].count("}")
                if "{" in lines[j]:
                    saw_brace = True
                end = j
                if saw_brace and brace_depth <= 0:
                    break
                if not saw_brace and (";" in lines[j] or j - i >= 6):
                    break
            out.append(f"\n// --- Lines {start+1}-{end+1} ---")
            out.extend(lines[start : end + 1])
            matched_blocks += 1
            i = end + 1
        else:
            i += 1
    if matched_blocks == 0:
        return f"// No lines/methods matched filter '{method_filter}'. Showing full class header:\n" + "\n".join(lines[:120])
    return "\n".join(out)


def _locate_class_in_mods(class_name: str, mod_id: str, mods_dir: str | None) -> tuple[dict[str, Any] | None, str | None]:
    """Find which mod JAR contains class_name (supports FQCN or simple class name)."""
    norm = class_name.strip().removesuffix(".class").replace("/", ".")
    entry_exact = norm.replace(".", "/") + ".class"

    if mod_id:
        mod = resolve_mod_jar(mod_id, mods_dir)
        candidates = [mod] if mod else []
    else:
        candidates = _list_mod_jars(mods_dir)

    # Pass 1: exact FQCN match
    for m in candidates:
        try:
            with zipfile.ZipFile(m["path"], "r") as zf:
                if entry_exact in zf.namelist():
                    return m, entry_exact
        except Exception:
            continue

    # Pass 2: simple name / suffix match
    low_target = norm.lower()
    for m in candidates:
        try:
            with zipfile.ZipFile(m["path"], "r") as zf:
                for n in zf.namelist():
                    if not n.endswith(".class") or "$" in n:
                        continue
                    fqcn = n[:-6].replace("/", ".")
                    if fqcn.lower().endswith("." + low_target) or fqcn.lower() == low_target:
                        return m, n
        except Exception:
            continue
    return None, None


def _run_cfr_sync(cfr_jar: Path, java_exe: str, mod_jar: Path, class_entry: str) -> tuple[bool, str]:
    """Extract target class + inner classes to a temp folder and run CFR decompiler."""
    base_prefix = class_entry[:-6]  # e.g. com/foo/MyItem
    with tempfile.TemporaryDirectory(prefix="mcvp_cfr_") as tmp:
        tmp_dir = Path(tmp)
        extracted_main: Path | None = None
        with zipfile.ZipFile(mod_jar, "r") as zf:
            for name in zf.namelist():
                if name == class_entry or (name.startswith(base_prefix + "$") and name.endswith(".class")):
                    out_file = tmp_dir / name
                    out_file.parent.mkdir(parents=True, exist_ok=True)
                    out_file.write_bytes(zf.read(name))
                    if name == class_entry:
                        extracted_main = out_file
        if not extracted_main or not extracted_main.is_file():
            return False, f"Failed to extract {class_entry}"

        cmd = [
            java_exe,
            "-Xmx512m",
            "-jar",
            str(cfr_jar),
            str(extracted_main),
            "--extraclasspath",
            str(mod_jar),
            "--silent",
            "true",
            "--comments",
            "false",
            "--sugarboxing",
            "true",
        ]
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=30,
        )
        out = (proc.stdout or "").strip()
        if proc.returncode == 0 and out and ("class " in out or "interface " in out or "enum " in out or "record " in out):
            return True, out
        err = (proc.stderr or out or f"CFR exit code {proc.returncode}").strip()
        return False, err


def _run_javap_sync(javap_exe: str, mod_jar: Path, fqcn: str) -> tuple[bool, str]:
    """Run JDK javap bytecode disassembler as offline fallback."""
    cmd = [javap_exe, "-c", "-p", "-constants", "-cp", str(mod_jar), fqcn]
    proc = subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=20,
    )
    out = (proc.stdout or "").strip()
    if proc.returncode == 0 and out:
        return True, out
    return False, (proc.stderr or out or f"javap exit code {proc.returncode}").strip()


async def decompile_mod_class(
    class_name: str,
    mod_id: str = "",
    bot_id: str | None = None,
    method_filter: str = "",
    prefer_source: bool = True,
    use_javap: bool = False,
    max_chars: int = 24000,
) -> dict[str, Any]:
    """Locate original Java source or decompile a mod .class file into readable Java code."""
    if not class_name or not class_name.strip():
        return {"ok": False, "error": "className is required"}

    env = resolve_mod_environment(bot_id=bot_id)
    mod, class_entry = _locate_class_in_mods(class_name, mod_id, env["mods_dir"])
    if not mod or not class_entry:
        return {
            "ok": False,
            "error": f"Class '{class_name}' not found" + (f" in mod '{mod_id}'" if mod_id else " in installed mods"),
            "hint": "Call `search_mod_classes` first to find the exact fully qualified class name.",
        }

    jar_path = Path(mod["path"])
    fqcn = class_entry[:-6].replace("/", ".")
    lim = max(1000, min(80000, int(max_chars or 24000)))

    # 1. Local / bundled Java source first
    if prefer_source and not use_javap:
        local_src = _find_local_source_file(fqcn, jar_path, env["source_dirs"])
        if local_src:
            src_origin, code = local_src
            if method_filter:
                code = _filter_java_methods(code, method_filter)
            return {
                "ok": True,
                "modId": mod.get("mod_id"),
                "jar": mod.get("jar"),
                "className": fqcn,
                "backend": "local_java_source",
                "origin": src_origin,
                "cached": False,
                "totalChars": len(code),
                "truncated": len(code) > lim,
                "source": code[:lim],
            }

    # 2. Check decompile cache
    jar_stat = jar_path.stat()
    jar_sig = hashlib.md5(f"{jar_path.name}:{jar_stat.st_size}:{int(jar_stat.st_mtime)}".encode()).hexdigest()[:12]
    cache_ext = ".javap.txt" if use_javap else ".java"
    cache_file = DECOMPILE_CACHE_DIR / jar_sig / (class_entry[:-6] + cache_ext)
    if cache_file.is_file():
        code = cache_file.read_text(encoding="utf-8", errors="replace")
        if method_filter:
            code = _filter_java_methods(code, method_filter)
        return {
            "ok": True,
            "modId": mod.get("mod_id"),
            "jar": mod.get("jar"),
            "className": fqcn,
            "backend": "javap_bytecode" if use_javap else "cfr_decompiler",
            "cached": True,
            "totalChars": len(code),
            "truncated": len(code) > lim,
            "source": code[:lim],
        }

    java_exe, javap_exe = _find_java_and_javap()
    backend_used = ""
    code = ""
    errors: list[str] = []

    # 3. CFR Decompiler -> clean readable Java source
    if not use_javap:
        cfr_jar = await _ensure_cfr_jar()
        if cfr_jar:
            ok, out = await asyncio.to_thread(_run_cfr_sync, cfr_jar, java_exe, jar_path, class_entry)
            if ok:
                backend_used = "cfr_decompiler"
                code = out
            else:
                errors.append(f"CFR: {out[:300]}")
        else:
            errors.append("CFR jar unavailable (offline or download failed)")

    # 4. Offline JDK javap fallback
    if not code and javap_exe:
        ok, out = await asyncio.to_thread(_run_javap_sync, javap_exe, jar_path, fqcn)
        if ok:
            backend_used = "javap_bytecode"
            code = out
        else:
            errors.append(f"javap: {out[:300]}")

    if not code:
        return {
            "ok": False,
            "modId": mod.get("mod_id"),
            "className": fqcn,
            "error": "Failed to decompile class: " + "; ".join(errors or ["no decompiler/javap found"]),
        }

    # Persist to decompile cache
    try:
        cache_file.parent.mkdir(parents=True, exist_ok=True)
        cache_file.write_text(code, encoding="utf-8")
    except Exception:
        pass

    final_code = _filter_java_methods(code, method_filter) if method_filter else code
    return {
        "ok": True,
        "modId": mod.get("mod_id"),
        "jar": mod.get("jar"),
        "className": fqcn,
        "backend": backend_used,
        "cached": False,
        "totalChars": len(final_code),
        "truncated": len(final_code) > lim,
        "source": final_code[:lim],
        "notes": errors if errors else None,
    }


async def explain_mod_feature(
    query: str,
    mod_id: str = "",
    bot_id: str | None = None,
    decompile_top_classes: bool = True,
    decompile_limit: int = 2,
    max_source_chars: int = 10000,
) -> dict[str, Any]:
    """One-call Mod Usage Dossier: resolves localized names/tooltips + recipes + data JSONs + keybinds + decompiled logic classes."""
    q_raw = (query or "").strip()
    if not q_raw:
        return {"ok": False, "error": "query is required (e.g. item ID, Chinese/English name, skill or keybind keyword)"}

    env = resolve_mod_environment(bot_id=bot_id)
    if mod_id:
        mod = resolve_mod_jar(mod_id, env["mods_dir"])
        if not mod:
            return {"ok": False, "error": f"Mod not found: {mod_id}"}
        target_mods = [mod]
    else:
        target_mods = _list_mod_jars(env["mods_dir"])

    q_low = q_raw.lower()
    # If user passed "ns:path", also track bare path token
    bare_token = q_low.split(":", 1)[1] if ":" in q_low else q_low

    lang_matches: list[dict[str, str]] = []
    keybind_lang_matches: list[dict[str, str]] = []
    discovered_ids: list[str] = []
    matched_mod_ids: list[str] = []
    recipes: list[dict[str, Any]] = []
    data_files: list[dict[str, Any]] = []

    # Step 1: Scan lang files first so Chinese/English display names resolve to canonical internal IDs!
    for m in target_mods:
        jar_path = Path(m["path"])
        try:
            with zipfile.ZipFile(jar_path, "r") as zf:
                names = zf.namelist()
                lang_entries = [n for n in names if n.startswith("assets/") and "/lang/" in n and n.endswith(("zh_cn.json", "en_us.json"))]
                mod_hit = False
                for lf in lang_entries:
                    try:
                        data = json.loads(zf.read(lf).decode("utf-8", errors="replace"))
                        if not isinstance(data, dict):
                            continue
                    except Exception:
                        continue
                    for k, v in data.items():
                        ks = str(k)
                        vs = str(v)
                        if q_low in ks.lower() or bare_token in ks.lower() or q_low in vs.lower():
                            mod_hit = True
                            rec = {"modId": m.get("mod_id", ""), "lang": Path(lf).name, "key": ks, "text": vs}
                            if ks.startswith("key."):
                                if len(keybind_lang_matches) < 25:
                                    keybind_lang_matches.append(rec)
                            elif len(lang_matches) < 40:
                                lang_matches.append(rec)
                            # Extract canonical identifier tail (e.g. item.es_uchiha_madara.gunbai -> gunbai)
                            parts = ks.split(".")
                            if len(parts) >= 3:
                                cand_id = parts[2].lower()
                                if len(cand_id) >= 3 and cand_id not in discovered_ids:
                                    discovered_ids.append(cand_id)
                if mod_hit and m.get("mod_id") not in matched_mod_ids:
                    matched_mod_ids.append(str(m.get("mod_id")))
        except Exception:
            continue

    # Expand search tokens with discovered canonical IDs
    search_tokens = [bare_token] + [d for d in discovered_ids[:4] if d != bare_token]

    # Step 1b: Re-collect sibling lang keys/tooltips/hints/demos using discovered canonical IDs (e.g. item.mod.gunbai.hint)
    if discovered_ids:
        seen_lang = {(x["lang"], x["key"]) for x in lang_matches}
        seen_keys = {(x["lang"], x["key"]) for x in keybind_lang_matches}
        for m in [m for m in target_mods if m.get("mod_id") in matched_mod_ids]:
            try:
                with zipfile.ZipFile(Path(m["path"]), "r") as zf:
                    for lf in zf.namelist():
                        if not (lf.startswith("assets/") and "/lang/" in lf and lf.endswith(("zh_cn.json", "en_us.json"))):
                            continue
                        try:
                            data = json.loads(zf.read(lf).decode("utf-8", errors="replace"))
                            if not isinstance(data, dict):
                                continue
                        except Exception:
                            continue
                        lname = Path(lf).name
                        for k, v in data.items():
                            ks = str(k)
                            kl = ks.lower()
                            if not any(tok in kl for tok in discovered_ids[:3]):
                                continue
                            rec = {"modId": m.get("mod_id", ""), "lang": lname, "key": ks, "text": str(v)}
                            if ks.startswith("key."):
                                if (lname, ks) not in seen_keys and len(keybind_lang_matches) < 25:
                                    seen_keys.add((lname, ks))
                                    keybind_lang_matches.append(rec)
                            elif (lname, ks) not in seen_lang and len(lang_matches) < 50:
                                seen_lang.add((lname, ks))
                                lang_matches.append(rec)
            except Exception:
                continue

    # Step 2: Gather matching recipes & data JSONs (advancements, skills, tags, patchouli)
    search_mods = [m for m in target_mods if not matched_mod_ids or m.get("mod_id") in matched_mod_ids]
    for m in search_mods:
        jar_path = Path(m["path"])
        try:
            with zipfile.ZipFile(jar_path, "r") as zf:
                for n in zf.namelist():
                    if not n.endswith(".json") or not n.startswith("data/"):
                        continue
                    nl = n.lower()
                    if not any(tok in nl for tok in search_tokens):
                        continue
                    is_recipe = "/recipe/" in nl or "/recipes/" in nl
                    if is_recipe and len(recipes) >= 6:
                        continue
                    if not is_recipe and len(data_files) >= 6:
                        continue
                    try:
                        txt = zf.read(n).decode("utf-8", errors="replace")
                        parsed = json.loads(txt)
                    except Exception:
                        parsed = txt[:2000]
                    entry_obj = {"modId": m.get("mod_id"), "path": n, "content": parsed}
                    if is_recipe:
                        recipes.append(entry_obj)
                    else:
                        data_files.append(entry_obj)
        except Exception:
            continue

    # Step 3: Find matching Java classes using canonical tokens (or original query)
    class_search_mod = mod_id or (matched_mod_ids[0] if len(matched_mod_ids) == 1 else "")
    all_class_hits: dict[str, dict[str, Any]] = {}
    for tok in search_tokens[:3]:
        if len(tok) < 2:
            continue
        sr = search_mod_classes(tok, mod_id=class_search_mod, bot_id=bot_id, search_content=True, limit=20)
        for h in sr.get("matches", []):
            cname = h["className"]
            if cname not in all_class_hits or h["score"] > all_class_hits[cname]["score"]:
                all_class_hits[cname] = h

    ranked_classes = sorted(all_class_hits.values(), key=lambda h: (-h["score"], h["className"]))

    # Step 4: Optionally decompile top logic classes
    decompiled: list[dict[str, Any]] = []
    if decompile_top_classes and ranked_classes:
        dec_lim = max(0, min(4, int(decompile_limit or 2)))
        per_class_chars = max(2000, int((max_source_chars or 10000) / max(1, dec_lim)))
        for h in ranked_classes[:dec_lim]:
            dec = await decompile_mod_class(
                class_name=h["className"],
                mod_id=h.get("modId", ""),
                bot_id=bot_id,
                max_chars=per_class_chars,
            )
            decompiled.append({
                "modId": h.get("modId"),
                "className": h["className"],
                "backend": dec.get("backend"),
                "ok": dec.get("ok"),
                "truncated": dec.get("truncated"),
                "source": dec.get("source") if dec.get("ok") else dec.get("error"),
            })

    return {
        "ok": True,
        "query": q_raw,
        "resolvedKeywords": search_tokens,
        "matchedMods": matched_mod_ids or ([mod_id] if mod_id else []),
        "translationsAndTooltips": lang_matches,
        "relatedKeybindings": keybind_lang_matches,
        "recipes": recipes,
        "dataDefinitions": data_files,
        "relatedClasses": ranked_classes[:15],
        "decompiledSources": decompiled,
    }
