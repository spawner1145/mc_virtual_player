# MC Virtual Player

A **Python-first, multi-open, cross-version Minecraft Virtual Player** control center & **MCP (Model Context Protocol)** gateway for external AI Agents, Human-AI Co-Pilot play, and Reinforcement Learning / Sub-Agent orchestration.

## Highlights

- **Multi-Open Isolation**: Launch multiple independent Minecraft clients simultaneously from the same game directory with isolated per-bot `gameDir` (`instances/<botId>/`), per-bot saves, offline UUIDs or real Microsoft accounts, Win32 window tiling, and non-mouse-grab background operation.
- **Cross-Version & Loader-Agnostic (Python-First)**:
  - Supports **Vanilla, NeoForge, Forge, Fabric, Quilt, PCL2, HMCL** directory structures and `inheritsFrom`.
  - **3 Pluggable Drivers** per bot:
    1. `universal_agent` — Tiny 12 KB zero-dependency JVM `-javaagent` + Groovy 4.0 `execute_code` + runtime reflection (works across MC versions & loaders without any mod).
    2. `neoforge_mod` — Optional NeoForge 1.21.1 Mixin accelerator for background input, mouse-grab suppression, human-AI input blending, custom skin rendering, offline LAN hosting, and full registry/command/KeyMapping introspection.
    3. `python_only` — Zero-injection pure-Python Win32 window/input/screenshot + static mod JAR scanner + log tailer.
- **Three Runtime Modes**:
  - **🤝 Human Co-Pilot (`human_copilot`)**: Play together with AI simultaneously (`assist_merge` or `yield_on_human`).
  - **😴 Lazy MCP Standby (`lazy_mcp`)**: Pure passive MCP mode — zero unsolicited AI/LLM calls, no cursor hijacking, responds on demand to external Agent commands and returns to quiet standby (`enter_standby`).
  - **🔄 Self-Iteration (`self_iterate`)**: Autonomous MCP loop (Observe → Plan → Act → Verify → Reflect) with persistent Skill Library (Groovy/Python) and Episodic Memory.
- **100% Full-Control MCP & Sub-Agent / RL Delegation Proxy**:
  - Standard MCP JSON-RPC 2.0 (**Streamable HTTP**, **SSE**, and **Stdio Bridge** `backend/mcp_stdio_bridge.py`) with one-click copy configs for Cursor, Claude Desktop, Claude Code CLI, Windsurf, Cline, and Cherry Studio.
  - **Fleet MCP (`/mcp`, 28 tools)** + **Per-Bot MCP (`/api/bots/<id>/mcp`, 50+ tools)** let a Master Agent control every aspect of the launcher and in-game bots.
  - **Sub-Agent / RL Delegation (`delegate_control`)**: Hand off a bot to an external RL HTTP policy server (`http_policy`), inline Python worker (`python_worker`), or scoped sub-agent MCP proxy (`mcp_token`) with allowlist/denylist enforcement, live reward/log monitoring, and instant Supervisor revocation (`revoke_delegation`).
- **Official Microsoft Login, Custom Skins & Offline LAN**:
  - Sign in with official Microsoft/Xbox/Minecraft Java accounts (with automatic token refresh) or use offline accounts for unlimited multi-open.
  - Upload per-bot custom PNG skins or fetch by Mojang username (`classic` / `slim`), rendered automatically across clients + CustomSkinLoader API.
  - One-click `open_lan(onlineMode=false)` for effortless local multi-bot LAN testing.

## Quick Start

### 1. Install Python Dependencies (Python 3.11+)
```bash
pip install -r requirements.txt
```

### 2. (Optional) Build Universal JVM Agent & NeoForge 1.21.1 Mod
```bash
# Universal loader-agnostic JVM Agent (requires JDK 17+)
python agent/build.py

# Optional NeoForge 1.21.1 accelerator mod (requires JDK 21 + Gradle)
cd mod && gradle build
```

### 3. Launch Control Center & MCP Server
Double-click `start.bat` or run:
```bash
python backend/app.py
```
Open **http://127.0.0.1:3800** in your browser.

## Project Structure

```
mc_virtual_player/
├── backend/                  # 100% Python core (FastAPI, Launcher, Win32, Scanner, MCP, Auth, Skins, RL Delegation)
├── web/                      # Zero-build Frontend Control UI
├── agent/                    # Tiny loader-agnostic JVM Agent (-javaagent + Groovy 4.0)
├── mod/                      # Optional NeoForge 1.21.1 Mixin accelerator mod
├── requirements.txt
├── start.bat
└── README.md
```

## Security Notice

Runtime credentials (`data/accounts.json`), API keys (`data/config.json`), and isolated game instances (`instances/`) are excluded via `.gitignore`. Never commit `data/` or `instances/`.
