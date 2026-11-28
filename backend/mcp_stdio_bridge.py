"""Universal MCP Stdio-to-HTTP Bridge for Claude Desktop / Cursor / Cline / Pi / any stdio MCP client.

Usage:
  python backend/mcp_stdio_bridge.py --bot bot-1
  python backend/mcp_stdio_bridge.py --fleet
  python backend/mcp_stdio_bridge.py --url http://127.0.0.1:3800/api/bots/bot-1/mcp
"""
from __future__ import annotations

import argparse
import json
import sys
import urllib.error
import urllib.request


def post_json(url: str, payload: dict) -> dict | None:
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=data,
        headers={"Content-Type": "application/json", "Accept": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=45) as resp:
            if resp.status == 202:
                return None
            raw = resp.read().decode("utf-8", errors="replace").strip()
            return json.loads(raw) if raw else None
    except urllib.error.URLError as exc:
        if "id" in payload:
            return {
                "jsonrpc": "2.0",
                "id": payload["id"],
                "error": {
                    "code": -32000,
                    "message": f"Cannot reach MC Virtual Player server at {url}: {exc}. Make sure `python backend/app.py` is running.",
                },
            }
        return None
    except Exception as exc:
        if "id" in payload:
            return {
                "jsonrpc": "2.0",
                "id": payload["id"],
                "error": {"code": -32603, "message": str(exc)},
            }
        return None


def main() -> None:
    parser = argparse.ArgumentParser(description="MC Virtual Player MCP Stdio Bridge")
    parser.add_argument("--bot", default="", help="Target bot id (e.g. bot-1)")
    parser.add_argument("--fleet", action="store_true", help="Connect to Fleet Orchestrator MCP (/mcp)")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=3800)
    parser.add_argument("--url", default="", help="Explicit MCP HTTP URL override")
    args = parser.parse_args()

    if args.url:
        target_url = args.url
    elif args.fleet or not args.bot:
        target_url = f"http://{args.host}:{args.port}/mcp"
    else:
        target_url = f"http://{args.host}:{args.port}/api/bots/{args.bot}/mcp"

    for line in sys.stdin:
        text = line.strip()
        if not text:
            continue
        try:
            req = json.loads(text)
        except Exception:
            continue
        resp = post_json(target_url, req)
        if resp is not None:
            sys.stdout.write(json.dumps(resp, ensure_ascii=False) + "\n")
            sys.stdout.flush()


if __name__ == "__main__":
    main()
