"""Zero-dependency Model Context Protocol (MCP) stdio server for landscape-cad-psd.

Speaks JSON-RPC 2.0 over stdin/stdout (supporting both newline-delimited JSON
used by modern MCP SDKs and Content-Length framed messages for strict LSP-style
clients), so Claude Code, Codex, Gemini/Antigravity, Cursor, Windsurf, Copilot,
Cline and LangGraph can invoke Photoshop colored-plan tools natively with typed
JSON Schemas and zero shell escaping bugs.
"""

from __future__ import annotations

import contextlib
import json
import sys
from pathlib import Path
from typing import Any

SCRIPTS_DIR = Path(__file__).resolve().parent
SKILL_ROOT = SCRIPTS_DIR.parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from landscape_cli import _dispatch_tool_call, export_schemas, validate_tool_arguments

SERVER_INFO = {
    "name": "landscape-cad-psd",
    "version": "2.1.0",
}
SUPPORTED_PROTOCOL_VERSIONS = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")
PROTOCOL_VERSION = SUPPORTED_PROTOCOL_VERSIONS[0]

RESOURCES = [
    {
        "uri": "landscape://skill/SKILL.md",
        "name": "Landscape CAD to PSD Skill Guide",
        "mimeType": "text/markdown",
        "path": SKILL_ROOT / "SKILL.md",
    },
    {
        "uri": "landscape://references/style-profiles.json",
        "name": "13 Landscape Plan Style Profiles",
        "mimeType": "application/json",
        "path": SKILL_ROOT / "references" / "style-profiles.json",
    },
    {
        "uri": "landscape://references/chinese-style-masterplan.md",
        "name": "Chinese Style Masterplan Workflow",
        "mimeType": "text/markdown",
        "path": SKILL_ROOT / "references" / "chinese-style-masterplan.md",
    },
    {
        "uri": "landscape://references/chinese-style-presets.json",
        "name": "Chinese Style Evidence Presets",
        "mimeType": "application/json",
        "path": SKILL_ROOT / "references" / "chinese-style-presets.json",
    },
    {
        "uri": "landscape://references/modern-chamfer-fillet-plan.md",
        "name": "Modern Straight-Line + Chamfer/Fillet Masterplan Spec",
        "mimeType": "text/markdown",
        "path": SKILL_ROOT / "references" / "modern-chamfer-fillet-plan.md",
    },
    {
        "uri": "landscape://references/aesthetic-strategies.json",
        "name": "Aesthetic Color Strategies & WCAG Rules",
        "mimeType": "application/json",
        "path": SKILL_ROOT / "references" / "aesthetic-strategies.json",
    },
    {
        "uri": "landscape://references/multi-ai-and-speed.md",
        "name": "Photoshop Speed & Multi-AI Architecture Guide",
        "mimeType": "text/markdown",
        "path": SKILL_ROOT / "references" / "multi-ai-and-speed.md",
    },
    {
        "uri": "landscape://adapters/manifest.json",
        "name": "Multi-AI Architecture Capability Manifest",
        "mimeType": "application/json",
        "path": SKILL_ROOT / "adapters" / "manifest.json",
    },
    {
        "uri": "landscape://adapters/README.md",
        "name": "Multi-AI Architecture Adapter Guide",
        "mimeType": "text/markdown",
        "path": SKILL_ROOT / "adapters" / "README.md",
    },
]

PROMPTS = [
    {
        "name": "render_colored_plan",
        "description": "Render an editable A3 300ppi landscape colored plan PSD in Photoshop with automatic environment discovery.",
        "arguments": [
            {"name": "style", "description": "Style ID or description (e.g. cloudwater-park, luminous-nightscape)", "required": False},
            {"name": "profile", "description": "Speed profile: fast, balanced, or strict", "required": False},
        ],
    },
    {
        "name": "batch_compare_styles",
        "description": "Pipelined batch render of multiple landscape styles for rapid visual comparison.",
        "arguments": [
            {"name": "styles", "description": "Comma-separated style IDs", "required": True},
            {"name": "profile", "description": "Speed profile (default fast)", "required": False},
        ],
    },
    {
        "name": "patch_board_region",
        "description": "Non-destructive localized edit (text block, region replace, white cutout) without full PSD rebuild.",
        "arguments": [
            {"name": "operation", "description": "Patch operation: cutout, patch-region, replace-region, or retype-box", "required": True},
        ],
    },
]


def _read_message(stream) -> tuple[dict[str, Any] | None, str]:
    """Read either a Content-Length framed message or a single JSON line."""
    while True:
        line = stream.readline()
        if not line:
            return None, "jsonl"
        stripped = line.strip()
        if not stripped:
            continue
        if stripped.startswith(b"{"):
            return json.loads(stripped.decode("utf-8")), "jsonl"
        if b":" in stripped:
            headers: dict[bytes, bytes] = {}
            current = stripped
            while True:
                if b":" in current:
                    k, v = current.split(b":", 1)
                    headers[k.strip().lower()] = v.strip()
                hdr = stream.readline()
                if not hdr or hdr in (b"\r\n", b"\n"):
                    break
                current = hdr.strip()
            if b"content-length" not in headers:
                continue
            length = int(headers[b"content-length"])
            body = stream.read(length)
            if not body:
                return None, "framed"
            return json.loads(body.decode("utf-8")), "framed"


def _write_message(stream, payload: dict[str, Any], framing: str) -> None:
    encoded = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    if framing == "framed":
        header = f"Content-Length: {len(encoded)}\r\n\r\n".encode("ascii")
        stream.write(header)
        stream.write(encoded)
    else:
        stream.write(encoded + b"\n")
    stream.flush()


def handle_request(message: dict[str, Any]) -> dict[str, Any] | None:
    method = message.get("method")
    req_id = message.get("id")
    params = message.get("params") or {}

    # Notifications carry no id and expect no response.
    if req_id is None:
        return None

    try:
        if method == "initialize":
            requested = params.get("protocolVersion")
            negotiated = requested if requested in SUPPORTED_PROTOCOL_VERSIONS else PROTOCOL_VERSION
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "protocolVersion": negotiated,
                    "capabilities": {"tools": {}, "resources": {}, "prompts": {}},
                    "serverInfo": SERVER_INFO,
                },
            }
        if method == "ping":
            return {"jsonrpc": "2.0", "id": req_id, "result": {}}
        if method == "tools/list":
            tools = export_schemas("mcp")["mcp"]
            return {"jsonrpc": "2.0", "id": req_id, "result": {"tools": tools}}
        if method == "tools/call":
            name = params.get("name")
            arguments = params.get("arguments") or {}
            if not isinstance(name, str) or not name:
                return {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "error": {"code": -32602, "message": "Invalid params: 'name' must be a non-empty string."},
                }
            try:
                validated_args = validate_tool_arguments(name, arguments)
            except (KeyError, ValueError) as exc:
                return {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "error": {"code": -32602, "message": str(exc)},
                }
            try:
                with contextlib.redirect_stdout(sys.stderr):
                    data = _dispatch_tool_call(name, validated_args)
                is_error = data.get("status") in ("error", "partial_error")
            except Exception as exc:
                data = {"status": "error", "error": str(exc)}
                is_error = True
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "content": [{"type": "text", "text": json.dumps(data, ensure_ascii=False)}],
                    "structuredContent": data,
                    "isError": is_error,
                },
            }
        if method == "resources/list":
            items = [
                {"uri": r["uri"], "name": r["name"], "mimeType": r["mimeType"]}
                for r in RESOURCES
                if r["path"].is_file()
            ]
            return {"jsonrpc": "2.0", "id": req_id, "result": {"resources": items}}
        if method == "resources/read":
            uri = params.get("uri")
            target = next((r for r in RESOURCES if r["uri"] == uri), None)
            if target is None or not target["path"].is_file():
                return {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "error": {"code": -32002, "message": f"Resource not found: {uri}"},
                }
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "contents": [
                        {
                            "uri": target["uri"],
                            "mimeType": target["mimeType"],
                            "text": target["path"].read_text("utf-8"),
                        }
                    ]
                },
            }
        if method == "prompts/list":
            return {"jsonrpc": "2.0", "id": req_id, "result": {"prompts": PROMPTS}}
        if method == "prompts/get":
            pname = params.get("name")
            pargs = params.get("arguments") or {}
            if pname == "render_colored_plan":
                style = pargs.get("style") or "cloudwater-park"
                profile = pargs.get("profile") or "balanced"
                text = (
                    f"Call landscape_doctor first, then call landscape_render_board with style='{style}' "
                    f"and profile='{profile}'. Inspect the generated *-ai-preview.jpg and report total_seconds, "
                    "max_boundary_px, aesthetic_score and output paths."
                )
            elif pname == "batch_compare_styles":
                styles = pargs.get("styles") or "watercolor-depth,cloudwater-park,luminous-nightscape"
                profile = pargs.get("profile") or "fast"
                text = (
                    f"Call landscape_render_batch with styles='{styles}' and profile='{profile}'. "
                    "Compare the generated *-ai-preview.jpg thumbnails and report per-board average latency."
                )
            elif pname == "patch_board_region":
                op = pargs.get("operation") or "retype-box"
                text = (
                    f"Call landscape_patch_board with structured operation='{op}' (valid operations: cutout, "
                    "patch-region, replace-region, retype-box) on a copy of the target board PNG and verify zero out-of-box pixel drift."
                )
            else:
                return {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "error": {"code": -32602, "message": f"Unknown prompt: {pname}"},
                }
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "description": next(p["description"] for p in PROMPTS if p["name"] == pname),
                    "messages": [{"role": "user", "content": {"type": "text", "text": text}}],
                },
            }
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "error": {"code": -32601, "message": f"Method not found: {method}"},
        }
    except Exception as exc:
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "error": {"code": -32603, "message": str(exc)},
        }


def main() -> int:
    stdin = sys.stdin.buffer
    stdout = sys.stdout.buffer
    while True:
        try:
            msg, framing = _read_message(stdin)
        except json.JSONDecodeError as exc:
            _write_message(
                stdout,
                {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": f"Parse error: {exc}"}},
                "jsonl",
            )
            continue
        if msg is None:
            break
        reply = handle_request(msg)
        if reply is not None:
            _write_message(stdout, reply, framing)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
