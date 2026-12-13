"""Inspect and install landscape-cad-psd skill links across local AI architectures.

Supports Codex, Claude Code, Gemini CLI, Antigravity, GitHub Copilot, Cursor,
Windsurf, OpenCode, OpenClaw, Cline, Roo Code, Trae, CC-Switch, Hermes and SClaw
using Windows directory junctions (or symlinks on POSIX) pointing to the single
canonical skill folder so updates stay automatically synced.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

SCRIPTS_DIR = Path(__file__).resolve().parent
SKILL_ROOT = SCRIPTS_DIR.parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from _io_utils import configure_utf8_stdio
from landscape_cli import export_schemas
from runtime_env import discover_python

SKILL_NAME = "landscape-cad-psd"


def target_registry(home: Path | None = None) -> dict[str, dict[str, Any]]:
    root = home or Path.home()
    windsurf_base = (root / ".windsurf") if (root / ".windsurf").is_dir() else (root / ".codeium" / "windsurf")
    opencode_base = (root / ".config" / "opencode") if (root / ".config" / "opencode").is_dir() else (root / ".opencode")
    return {
        "codex": {
            "base": root / ".codex",
            "skill_dir": root / ".codex" / "skills" / SKILL_NAME,
            "mcp_hint": str(root / ".codex" / "config.toml"),
        },
        "claude": {
            "base": root / ".claude",
            "skill_dir": root / ".claude" / "skills" / SKILL_NAME,
            "mcp_hint": str(root / ".claude.json"),
        },
        "gemini": {
            "base": root / ".gemini",
            "skill_dir": root / ".gemini" / "skills" / SKILL_NAME,
            "mcp_hint": str(root / ".gemini" / "settings.json"),
        },
        "antigravity": {
            "base": root / ".gemini" / "antigravity",
            "skill_dir": root / ".gemini" / "antigravity" / "skills" / SKILL_NAME,
            "mcp_hint": str(root / ".gemini" / "antigravity" / "mcp_config.json"),
        },
        "cursor": {
            "base": root / ".cursor",
            "skill_dir": root / ".cursor" / "skills" / SKILL_NAME,
            "mcp_hint": str(root / ".cursor" / "mcp.json"),
        },
        "copilot": {
            "base": root / ".copilot",
            "skill_dir": root / ".copilot" / "skills" / SKILL_NAME,
            "mcp_hint": str(root / ".copilot" / "mcp-config.json"),
        },
        "windsurf": {
            "base": windsurf_base,
            "skill_dir": windsurf_base / "skills" / SKILL_NAME,
            "mcp_hint": str(windsurf_base / "mcp_config.json"),
        },
        "opencode": {
            "base": opencode_base,
            "skill_dir": opencode_base / "skills" / SKILL_NAME,
            "mcp_hint": str(opencode_base / "opencode.json"),
        },
        "openclaw": {
            "base": root / ".openclaw",
            "skill_dir": root / ".openclaw" / "skills" / SKILL_NAME,
            "mcp_hint": str(root / ".openclaw" / "mcp.json"),
        },
        "cline": {
            "base": root / ".cline",
            "skill_dir": root / ".cline" / "skills" / SKILL_NAME,
            "mcp_hint": str(root / ".cline" / "mcp_settings.json"),
        },
        "roo": {
            "base": root / ".roo",
            "skill_dir": root / ".roo" / "skills" / SKILL_NAME,
            "mcp_hint": str(root / ".roo" / "mcp.json"),
        },
        "trae": {
            "base": root / ".trae",
            "skill_dir": root / ".trae" / "skills" / SKILL_NAME,
            "mcp_hint": str(root / ".trae" / "mcp.json"),
        },
        "cc-switch": {
            "base": root / ".cc-switch",
            "skill_dir": root / ".cc-switch" / "skills" / SKILL_NAME,
            "mcp_hint": str(root / ".cc-switch" / "settings.json"),
        },
        "hermes": {
            "base": root / ".hermes",
            "skill_dir": root / ".hermes" / "skills" / SKILL_NAME,
            "mcp_hint": str(root / ".hermes" / "config.yaml"),
        },
        "sclaw": {
            "base": root / ".sclaw",
            "skill_dir": root / ".sclaw" / "skills" / SKILL_NAME,
            "mcp_hint": str(root / ".sclaw" / "mcp.json"),
        },
        "agents": {
            "base": root / ".agents",
            "skill_dir": root / ".agents" / "skills" / SKILL_NAME,
            "mcp_hint": str(root / ".agents" / "mcp.json"),
        },
    }


def _same_path(a: Path, b: Path) -> bool:
    try:
        return os.path.normcase(str(a.resolve())) == os.path.normcase(str(b.resolve()))
    except OSError:
        return False


def inspect_targets(home: Path | None = None) -> dict[str, Any]:
    reg = target_registry(home)
    rows: dict[str, Any] = {}
    for name, info in reg.items():
        base: Path = info["base"]
        dest: Path = info["skill_dir"]
        exists = dest.exists() or dest.is_symlink()
        linked_to_source = exists and _same_path(dest, SKILL_ROOT)
        rows[name] = {
            "platform_detected": base.is_dir(),
            "skill_path": str(dest),
            "exists": exists,
            "linked_to_canonical": linked_to_source,
            "mcp_config_hint": info["mcp_hint"],
        }
    return {
        "canonical_skill_root": str(SKILL_ROOT),
        "mcp_server_command": [str(discover_python()), str(SCRIPTS_DIR / "mcp_server.py")],
        "targets": rows,
    }


def _create_link(link_path: Path, target_dir: Path) -> None:
    link_path.parent.mkdir(parents=True, exist_ok=True)
    if os.name == "nt":
        # Junction works on Windows without administrator elevation.
        proc = subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(link_path), str(target_dir)],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
        if proc.returncode != 0:
            raise RuntimeError(f"mklink /J failed: {(proc.stderr or proc.stdout).strip()}")
    else:
        os.symlink(str(target_dir), str(link_path), target_is_directory=True)


def install_targets(selected: list[str], *, apply: bool, home: Path | None = None) -> dict[str, Any]:
    reg = target_registry(home)
    if selected == ["all-detected"] or "all-detected" in selected:
        expanded = [name for name, info in reg.items() if info["base"].is_dir()]
        for item in selected:
            if item != "all-detected" and item not in expanded:
                expanded.append(item)
        selected = expanded
    actions: list[dict[str, Any]] = []
    for name in selected:
        if name not in reg:
            raise ValueError(f"Unknown target '{name}'. Valid targets: {', '.join(reg)}")
        dest: Path = reg[name]["skill_dir"]
        exists = dest.exists() or dest.is_symlink()
        if exists and _same_path(dest, SKILL_ROOT):
            actions.append({"target": name, "path": str(dest), "action": "already_linked"})
            continue
        if exists:
            actions.append({"target": name, "path": str(dest), "action": "skipped_existing_different_path"})
            continue
        if apply:
            _create_link(dest, SKILL_ROOT)
            actions.append({"target": name, "path": str(dest), "action": "linked"})
        else:
            actions.append({"target": name, "path": str(dest), "action": "would_link"})
    return {"canonical_skill_root": str(SKILL_ROOT), "applied": apply, "actions": actions}


def verify_links(home: Path | None = None) -> dict[str, Any]:
    """Verify every linked architecture resolves to the exact canonical SKILL.md."""
    canonical_md = SKILL_ROOT / "SKILL.md"
    canonical_sha = hashlib.sha256(canonical_md.read_bytes()).hexdigest()
    reg = target_registry(home)
    checked: dict[str, Any] = {}
    all_ok = True
    for name, info in reg.items():
        dest: Path = info["skill_dir"]
        if not (dest.exists() or dest.is_symlink()):
            continue
        md_path = dest / "SKILL.md"
        ok = _same_path(dest, SKILL_ROOT) and md_path.is_file() and hashlib.sha256(md_path.read_bytes()).hexdigest() == canonical_sha
        checked[name] = {"skill_path": str(dest), "canonical_match": ok}
        if not ok:
            all_ok = False
    return {
        "canonical_skill_md_sha256": canonical_sha,
        "linked_count": len(checked),
        "all_verified": all_ok,
        "verified_targets": checked,
    }


def sync_adapter_schemas() -> Path:
    out_path = SKILL_ROOT / "adapters" / "tool-schemas.json"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(export_schemas("all"), ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return out_path


def _posix_str(path: Path) -> str:
    return str(path.resolve()).replace("\\", "/")


def render_mcp_configs(
    *,
    python_path: Path | None = None,
    skill_root: Path | None = None,
) -> dict[str, Any]:
    py = _posix_str(python_path or discover_python())
    root = (skill_root or SKILL_ROOT).resolve()
    mcp_script = _posix_str(root / "scripts" / "mcp_server.py")
    standard = {
        "mcpServers": {
            SKILL_NAME: {
                "command": py,
                "args": [mcp_script],
                "env": {"PYTHONUTF8": "1"},
            }
        }
    }
    vscode = {
        "servers": {
            SKILL_NAME: {
                "type": "stdio",
                "command": py,
                "args": [mcp_script],
                "env": {"PYTHONUTF8": "1"},
            }
        }
    }
    codex_toml = (
        "# Merge into ~/.codex/config.toml to expose landscape-cad-psd over native MCP stdio\n"
        f"[mcp_servers.{SKILL_NAME}]\n"
        f'command = {json.dumps(py, ensure_ascii=False)}\n'
        f'args = [{json.dumps(mcp_script, ensure_ascii=False)}]\n'
        "\n"
        f"[mcp_servers.{SKILL_NAME}.env]\n"
        'PYTHONUTF8 = "1"\n'
    )
    return {
        "python": py,
        "mcp_script": mcp_script,
        "standard": standard,
        "vscode": vscode,
        "codex": codex_toml,
    }


def sync_adapter_configs() -> dict[str, str]:
    rendered = render_mcp_configs()
    adapters_dir = SKILL_ROOT / "adapters"
    std_path = adapters_dir / "mcp-config.json"
    vscode_path = adapters_dir / "vscode" / "mcp.json"
    codex_path = adapters_dir / "codex" / "mcp-config.toml"
    for p in (std_path, vscode_path, codex_path):
        p.parent.mkdir(parents=True, exist_ok=True)
    std_path.write_text(json.dumps(rendered["standard"], ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    vscode_path.write_text(json.dumps(rendered["vscode"], ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    codex_path.write_text(rendered["codex"], encoding="utf-8")
    return {
        "standard": str(std_path),
        "vscode": str(vscode_path),
        "codex": str(codex_path),
    }


def _render_rule_text(template_path: Path, skill_root: Path) -> str:
    text = template_path.read_text("utf-8")
    resolved_root = _posix_str(skill_root)
    return text.replace("{{SKILL_ROOT}}", resolved_root)


def install_project_adapters(project_dir: Path, *, apply: bool) -> dict[str, Any]:
    """Install workspace-scoped AI discovery files without overwriting existing project files."""
    project_root = project_dir.resolve()
    rendered = render_mcp_configs()
    actions: list[dict[str, Any]] = []

    skill_link = project_root / ".agents" / "skills" / SKILL_NAME
    exists = skill_link.exists() or skill_link.is_symlink()
    if exists and _same_path(skill_link, SKILL_ROOT):
        actions.append({"item": ".agents/skills", "path": str(skill_link), "action": "already_linked"})
    elif exists:
        actions.append({"item": ".agents/skills", "path": str(skill_link), "action": "skipped_existing_different_path"})
    elif apply:
        _create_link(skill_link, SKILL_ROOT)
        actions.append({"item": ".agents/skills", "path": str(skill_link), "action": "linked"})
    else:
        actions.append({"item": ".agents/skills", "path": str(skill_link), "action": "would_link"})

    file_specs = [
        ("cursor_rule", project_root / ".cursor" / "rules" / f"{SKILL_NAME}.mdc", _render_rule_text(SKILL_ROOT / "adapters" / "cursor" / f"{SKILL_NAME}.mdc", SKILL_ROOT)),
        ("windsurf_rule", project_root / ".windsurf" / "rules" / f"{SKILL_NAME}.md", _render_rule_text(SKILL_ROOT / "adapters" / "windsurf" / f"{SKILL_NAME}.md", SKILL_ROOT)),
        ("copilot_instructions", project_root / ".github" / "copilot-instructions.md", _render_rule_text(SKILL_ROOT / "adapters" / "copilot" / "copilot-instructions.md", SKILL_ROOT)),
        ("project_mcp_json", project_root / ".mcp.json", json.dumps(rendered["standard"], ensure_ascii=False, indent=2) + "\n"),
        ("vscode_mcp_json", project_root / ".vscode" / "mcp.json", json.dumps(rendered["vscode"], ensure_ascii=False, indent=2) + "\n"),
    ]
    for label, dest, content in file_specs:
        if dest.exists():
            actions.append({"item": label, "path": str(dest), "action": "skipped_existing"})
            continue
        if apply:
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text(content, encoding="utf-8")
            actions.append({"item": label, "path": str(dest), "action": "written"})
        else:
            actions.append({"item": label, "path": str(dest), "action": "would_write"})
    return {"project_dir": str(project_root), "applied": apply, "actions": actions}


def main(argv: list[str] | None = None) -> int:
    configure_utf8_stdio()
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--check", action="store_true", help="Inspect detected local AI architectures and link status.")
    p.add_argument("--targets", help="Comma-separated targets or 'all-detected' (codex,claude,gemini,antigravity,cursor,copilot,windsurf,opencode,openclaw,cline,roo,trae,cc-switch,hermes,sclaw,agents)")
    p.add_argument("--dry-run", action="store_true", help="Show planned links without creating them.")
    p.add_argument("--apply", action="store_true", help="Create directory junctions/symlinks for selected targets.")
    p.add_argument("--verify", action="store_true", help="Verify all linked targets match canonical SKILL.md SHA-256.")
    p.add_argument("--sync-schemas", action="store_true", help="Regenerate adapters/tool-schemas.json from canonical tools.")
    p.add_argument("--sync-configs", action="store_true", help="Regenerate adapters MCP config files using this host's resolved paths.")
    p.add_argument("--print-mcp-config", choices=("standard", "vscode", "codex", "all"), help="Print resolved MCP configuration for this host.")
    p.add_argument("--project-dir", type=Path, help="Install workspace-scoped adapters (.agents/skills, Cursor/Windsurf/Copilot rules, .mcp.json, .vscode/mcp.json) into a project folder.")
    p.add_argument("--home", type=Path, help="Override user home directory (useful for testing).")
    args = p.parse_args(argv)

    result: dict[str, Any] = {}
    if args.sync_schemas:
        result["schemas_written"] = str(sync_adapter_schemas())
    if args.sync_configs:
        result["configs_written"] = sync_adapter_configs()
    if args.print_mcp_config:
        rendered = render_mcp_configs()
        result["mcp_config"] = rendered if args.print_mcp_config == "all" else rendered[args.print_mcp_config]
    if args.targets:
        chosen = [t.strip().lower() for t in args.targets.split(",") if t.strip()]
        result["install"] = install_targets(chosen, apply=bool(args.apply and not args.dry_run), home=args.home)
    if args.project_dir:
        result["project_install"] = install_project_adapters(args.project_dir, apply=bool(args.apply and not args.dry_run))
    if args.verify:
        result["verification"] = verify_links(home=args.home)
    if args.check or (not args.targets and not args.sync_schemas and not args.sync_configs and not args.print_mcp_config and not args.project_dir and not args.verify):
        result["inspection"] = inspect_targets(home=args.home)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
