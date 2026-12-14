from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

SKILL = Path(__file__).resolve().parents[1]
SCRIPTS = SKILL / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import install_adapters
import landscape_cli
import mcp_server


def _walk_keys(node) -> set[str]:
    found: set[str] = set()
    if isinstance(node, dict):
        for k, v in node.items():
            found.add(k)
            found.update(_walk_keys(v))
    elif isinstance(node, list):
        for item in node:
            found.update(_walk_keys(item))
    return found


def _clean_env() -> dict[str, str]:
    env = os.environ.copy()
    for key in ("NODE_PATH", "PYTHONUTF8", "PYTHONIOENCODING", "LANDSCAPE_CAD_CACHE"):
        env.pop(key, None)
    return env


def _frame_mcp(payload: dict, *, prepend_content_type: bool = False) -> bytes:
    body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    header = b""
    if prepend_content_type:
        header += b"Content-Type: application/vscode-jsonrpc; charset=utf-8\r\n"
    header += f"Content-Length: {len(body)}\r\n\r\n".encode("ascii")
    return header + body


def _parse_framed_stream(raw: bytes) -> list[dict]:
    msgs: list[dict] = []
    idx = 0
    while idx < len(raw):
        sep = raw.find(b"\r\n\r\n", idx)
        if sep < 0:
            break
        hdr = raw[idx:sep].decode("ascii")
        m = re.search(r"Content-Length:\s*(\d+)", hdr, re.I)
        if not m:
            raise AssertionError(f"Missing Content-Length in header: {hdr!r}")
        length = int(m.group(1))
        body_start = sep + 4
        body_end = body_start + length
        msgs.append(json.loads(raw[body_start:body_end].decode("utf-8")))
        idx = body_end
    return msgs


class MultiAiAdaptersTest(unittest.TestCase):
    def test_tool_schemas_synced_and_vendor_compliant(self):
        disk = json.loads((SKILL / "adapters" / "tool-schemas.json").read_text("utf-8"))
        live = landscape_cli.export_schemas("all")
        self.assertEqual(disk, live, "adapters/tool-schemas.json is out of sync with landscape_cli.py")

        canonical = landscape_cli.get_canonical_tools()
        canonical_names = [t["name"] for t in canonical]
        self.assertEqual(len(canonical_names), 13)
        self.assertIn("landscape_replicate_plan", canonical_names)

        manifest = json.loads((SKILL / "adapters" / "manifest.json").read_text("utf-8"))
        self.assertEqual(manifest.get("tools"), canonical_names)
        self.assertEqual(manifest.get("schema_version"), live.get("schema_version"))

        # MCP
        self.assertEqual([t["name"] for t in live["mcp"]], canonical_names)
        for t in live["mcp"]:
            self.assertEqual(t["inputSchema"].get("additionalProperties"), False)

        # OpenAI Chat & Responses
        self.assertEqual([t["function"]["name"] for t in live["openai"]], canonical_names)
        self.assertEqual([t["name"] for t in live["openai_responses"]], canonical_names)

        # OpenAI Strict
        self.assertEqual([t["name"] for t in live["openai_strict"]], canonical_names)
        for t in live["openai_strict"]:
            self.assertTrue(t["strict"])
            params = t["parameters"]
            self.assertEqual(params.get("additionalProperties"), False)
            self.assertEqual(set(params.get("required") or []), set((params.get("properties") or {}).keys()))
            forbidden = _walk_keys(params) & {"default", "minimum", "maximum"}
            self.assertEqual(forbidden, set(), f"OpenAI strict schema for {t['name']} contains {forbidden}")

        # Anthropic
        self.assertEqual([t["name"] for t in live["anthropic"]], canonical_names)
        for t in live["anthropic"]:
            self.assertIn("input_schema", t)

        # Gemini
        decls = live["gemini"][0]["functionDeclarations"]
        self.assertEqual([t["name"] for t in decls], canonical_names)
        gemini_keys = _walk_keys(decls)
        self.assertNotIn("additionalProperties", gemini_keys)
        self.assertNotIn("default", gemini_keys)
        list_styles_decl = next(d for d in decls if d["name"] == "landscape_list_styles")
        self.assertNotIn("parameters", list_styles_decl, "Zero-arg Gemini function must omit empty parameters")

    def test_styles_and_select_style_sdk_and_aliases(self):
        styles_res = landscape_cli.call_tool("landscape_list_styles")
        self.assertEqual(styles_res["count"], 13)
        self.assertEqual(len(styles_res["color_strategies"]), 5)
        for row in styles_res["styles"]:
            self.assertTrue(row["summary"].strip(), f"Missing summary for {row['id']}")
            self.assertEqual(len(row["source_cases_by_scale"]), 4)
            self.assertRegex(row["id"], r"^[a-z]+(?:-[a-z]+)+$")
            self.assertRegex(row["name"], r"^[一-龥]{4}$")
            self.assertTrue((SKILL / row["preview_image"]).is_file())
        self.assertTrue((SKILL / styles_res["preview_gallery"]).is_file())

        # Shorthand aliases (A / low) + OpenAI strict explicit nulls
        sel = landscape_cli.call_tool(
            "landscape_select_style",
            {
                "query": "图1第1列",
                "color_strategy": "A",
                "text_density": "low",
                "image": None,
                "recipe_out": None,
                "compact": True,
            },
        )
        self.assertEqual(sel["status"], "ok")
        self.assertEqual(sel["selected_style"], "watercolor-depth")
        self.assertEqual(sel["color_strategy"], "accent_driven")

        # Canonical enum names + scale/case
        sel2 = landscape_cli.call_tool(
            "landscape_select_style",
            {
                "query": "暗底夜景",
                "color_strategy": "theme_driven",
                "text_density": "normal",
                "scale": "1:500",
                "compact": False,
            },
        )
        recipe = sel2["replication_recipe"]
        self.assertEqual(recipe["base_profile_id"], "luminous-nightscape")
        self.assertEqual(recipe["asset_selection"]["id"], "native/night")
        self.assertEqual(recipe["aesthetic_system"]["decision_axes"]["color_strategy"], "theme_driven")

    def test_custom_preset_reaches_board_colors_shadow_and_linework(self):
        from prepare_print_board import apply_style_recipe, bind_board_case

        path = SKILL / "templates/custom-style-preset.json"
        data = landscape_cli.call_tool("landscape_validate_preset", {"file": str(path)})
        self.assertEqual(data["preset"]["base_style"], "muted-green-ivory")
        raw = json.loads(path.read_text("utf-8"))
        raw["palette"]["warm_paving"] = "#C3AA88"
        brief = dict(scale=500, solid="FFFFFF", sites="BBBBBB", planting="888888",
                     line_styles={"path": ["FFFFFF", 2]}, training={"surfaces": []})
        board, summary = apply_style_recipe(brief, raw)
        bind_board_case(board, None, summary)
        self.assertEqual(summary["preset_id"], "campus-sage")
        self.assertEqual(board["training"]["asset_case"], "three")
        self.assertEqual(board["paint"]["colors"]["water"], "7298A1")
        self.assertEqual(board["paint"]["colors"]["sand"], "C3AA88")
        self.assertEqual(board["training"]["shadow_preset"]["cast_alpha"], 82)
        self.assertEqual(board["line_styles"]["path"], ["FFFFFF", 1.8])
        self.assertEqual(brief["line_styles"]["path"], ["FFFFFF", 2])
        with self.assertRaisesRegex(ValueError, "base_style"):
            apply_style_recipe(brief, dict(raw, base_style="unknown-preset"))
        with self.assertRaisesRegex(ValueError, "kind"):
            apply_style_recipe(brief, dict(raw, kind="incorrect"))

    def test_validation_rules(self):
        with self.assertRaises(KeyError):
            landscape_cli.validate_tool_arguments("nonexistent_tool", {})
        with self.assertRaises(ValueError):
            landscape_cli.validate_tool_arguments("landscape_doctor", {"bogus_param": 1})
        with self.assertRaises(ValueError):
            landscape_cli.validate_tool_arguments("landscape_verify_board", {"work": "only_work"})
        with self.assertRaises(ValueError):
            landscape_cli.validate_tool_arguments("landscape_verify_board", {"work": "w", "dxf": "d", "verify_level": "invalid"})

        # Batch styles accepts list of strings cleanly
        norm = landscape_cli.validate_tool_arguments(
            "landscape_render_batch",
            {
                "source_job": "a",
                "dxf": "b",
                "brief": "c",
                "work_root": "d",
                "delivery_root": "e",
                "styles": ["watercolor-depth", "luminous-nightscape"],
            },
        )
        self.assertEqual(norm["styles"], "watercolor-depth,luminous-nightscape")

    def test_cli_json_flag_and_input_json_chinese_paths(self):
        py = str(landscape_cli.discover_python())
        cli = str(SCRIPTS / "landscape_cli.py")
        for argv in ([py, cli, "doctor", "--no-ps", "--json"], [py, cli, "--json", "doctor", "--no-ps"]):
            proc = subprocess.run(argv, capture_output=True, text=True, encoding="utf-8", env=_clean_env(), check=False)
            self.assertEqual(proc.returncode, 0, proc.stderr or proc.stdout)
            payload = json.loads(proc.stdout)
            self.assertTrue(payload["toolchain_ready"])
            self.assertTrue(payload["ready"])

        with tempfile.TemporaryDirectory() as tmp:
            recipe_path = Path(tmp) / "中文目录" / "配色配方.json"
            req = {
                "tool": "landscape_select_style",
                "arguments": {
                    "query": "图4-3",
                    "color_strategy": "B",
                    "recipe_out": str(recipe_path),
                    "compact": True,
                },
            }
            proc = subprocess.run(
                [py, cli, "--input-json", "-"],
                input=json.dumps(req, ensure_ascii=False),
                capture_output=True,
                text=True,
                encoding="utf-8",
                env=_clean_env(),
                check=False,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr or proc.stdout)
            res = json.loads(proc.stdout)
            self.assertEqual(res["selected_style"], "round-canopy-minimal")
            self.assertTrue(recipe_path.is_file())

    def test_structured_and_legacy_patch_board(self):
        from PIL import Image, ImageDraw

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            board = root / "测试图板.png"
            im = Image.new("RGBA", (240, 160), (242, 239, 232, 255))
            draw = ImageDraw.Draw(im)
            draw.rectangle((40, 30, 180, 110), fill=(70, 115, 85, 255))
            im.save(board)

            # 1. structured patch-region
            patched = root / "patched.png"
            r1 = landscape_cli.call_tool(
                "landscape_patch_board",
                {"operation": "patch-region", "base": str(board), "output": str(patched), "box": [40, 30, 180, 110]},
            )
            self.assertTrue(patched.is_file(), r1)

            # 2. structured retype-box
            retyped = root / "retyped.png"
            r2 = landscape_cli.call_tool(
                "landscape_patch_board",
                {
                    "operation": "retype-box",
                    "base": str(patched),
                    "output": str(retyped),
                    "box": [20, 20, 220, 140],
                    "fields": "比例:1:500,图幅:A3",
                    "grid": "1x2",
                },
            )
            self.assertTrue(retyped.is_file(), r2)

            # 3. structured cutout
            stamp_src = root / "stamp_src.png"
            st = Image.new("RGBA", (80, 80), (255, 255, 255, 255))
            ImageDraw.Draw(st).ellipse((18, 18, 62, 62), fill=(58, 128, 72, 255))
            st.save(stamp_src)
            stamp_out = root / "stamp_rgba.png"
            r3 = landscape_cli.call_tool(
                "landscape_patch_board",
                {"operation": "cutout", "input": str(stamp_src), "output": str(stamp_out), "mode": "auto"},
            )
            self.assertTrue(stamp_out.is_file(), r3)

            # 4. structured replace-region
            replaced = root / "replaced.png"
            r4 = landscape_cli.call_tool(
                "landscape_patch_board",
                {
                    "operation": "replace-region",
                    "base": str(patched),
                    "replacement": str(stamp_out),
                    "output": str(replaced),
                    "box": [60, 40, 150, 120],
                    "fit": "contain",
                    "shadow": True,
                },
            )
            self.assertTrue(replaced.is_file(), r4)

            # 5. legacy CLI patch with leading --
            legacy_out = root / "legacy.png"
            py = str(landscape_cli.discover_python())
            proc = subprocess.run(
                [
                    py,
                    str(SCRIPTS / "landscape_cli.py"),
                    "patch",
                    "--",
                    "patch-region",
                    "--base",
                    str(board),
                    "--out",
                    str(legacy_out),
                    "--box",
                    "40",
                    "30",
                    "180",
                    "110",
                ],
                capture_output=True,
                text=True,
                encoding="utf-8",
                env=_clean_env(),
                check=False,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr or proc.stdout)
            self.assertTrue(legacy_out.is_file())

    def test_mcp_server_jsonl_and_content_length(self):
        py = str(landscape_cli.discover_python())
        server = str(SCRIPTS / "mcp_server.py")

        # 1. JSONL framing
        jsonl_requests = [
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-03-26"}},
            {"jsonrpc": "2.0", "method": "notifications/initialized", "params": {}},
            {"jsonrpc": "2.0", "id": 2, "method": "ping", "params": {}},
            {"jsonrpc": "2.0", "id": 3, "method": "tools/list", "params": {}},
            {"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "landscape_doctor", "arguments": {"no_ps": True}}},
            {"jsonrpc": "2.0", "id": 5, "method": "tools/call", "params": {"name": "landscape_list_styles", "arguments": {}}},
            {"jsonrpc": "2.0", "id": 6, "method": "tools/call", "params": {"name": "landscape_select_style", "arguments": {"query": "图1第1列", "color_strategy": "A"}}},
            {"jsonrpc": "2.0", "id": 7, "method": "tools/call", "params": {"name": "unknown_tool", "arguments": {}}},
            {"jsonrpc": "2.0", "id": 8, "method": "tools/call", "params": {"name": "landscape_verify_board", "arguments": {"work": "missing_dxf"}}},
            {"jsonrpc": "2.0", "id": 9, "method": "resources/list", "params": {}},
            {"jsonrpc": "2.0", "id": 10, "method": "resources/read", "params": {"uri": "landscape://adapters/manifest.json"}},
            {"jsonrpc": "2.0", "id": 11, "method": "resources/read", "params": {"uri": "landscape://does/not/exist"}},
            {"jsonrpc": "2.0", "id": 12, "method": "prompts/list", "params": {}},
            {"jsonrpc": "2.0", "id": 13, "method": "prompts/get", "params": {"name": "patch_board_region", "arguments": {"operation": "retype-box"}}},
        ]
        stdin_jsonl = "".join(json.dumps(m, ensure_ascii=False) + "\n" for m in jsonl_requests).encode("utf-8")
        proc = subprocess.run([py, server], input=stdin_jsonl, capture_output=True, env=_clean_env(), check=False)
        self.assertEqual(proc.returncode, 0, proc.stderr.decode("utf-8", "replace"))
        replies = [json.loads(line) for line in proc.stdout.decode("utf-8").splitlines() if line.strip()]
        by_id = {r["id"]: r for r in replies}
        self.assertEqual(len(replies), 13)  # notification produced no response
        self.assertEqual(by_id[1]["result"]["protocolVersion"], "2025-03-26")
        self.assertEqual(by_id[2]["result"], {})
        self.assertEqual(len(by_id[3]["result"]["tools"]), 13)
        self.assertFalse(by_id[4]["result"]["isError"])
        self.assertTrue(by_id[4]["result"]["structuredContent"]["toolchain_ready"])
        self.assertEqual(by_id[5]["result"]["structuredContent"]["count"], 13)
        self.assertEqual(by_id[6]["result"]["structuredContent"]["selected_style"], "watercolor-depth")
        self.assertEqual(by_id[7]["error"]["code"], -32602)
        self.assertEqual(by_id[8]["error"]["code"], -32602)
        self.assertGreaterEqual(len(by_id[9]["result"]["resources"]), 5)
        self.assertIn("landscape-cad-psd", by_id[10]["result"]["contents"][0]["text"])
        self.assertEqual(by_id[11]["error"]["code"], -32002)
        self.assertEqual(len(by_id[12]["result"]["prompts"]), 3)
        self.assertIn("retype-box", by_id[13]["result"]["messages"][0]["content"]["text"])
        self.assertNotIn("cutout-white", by_id[13]["result"]["messages"][0]["content"]["text"])

        # 2. Content-Length framing (including Content-Type before Content-Length)
        framed_in = (
            _frame_mcp({"jsonrpc": "2.0", "id": 101, "method": "initialize", "params": {"protocolVersion": "2024-11-05"}}, prepend_content_type=True)
            + _frame_mcp({"jsonrpc": "2.0", "id": 102, "method": "tools/call", "params": {"name": "landscape_list_styles", "arguments": {}}})
        )
        proc2 = subprocess.run([py, server], input=framed_in, capture_output=True, env=_clean_env(), check=False)
        self.assertEqual(proc2.returncode, 0, proc2.stderr.decode("utf-8", "replace"))
        framed_replies = _parse_framed_stream(proc2.stdout)
        self.assertEqual(len(framed_replies), 2)
        self.assertEqual(framed_replies[0]["result"]["protocolVersion"], "2024-11-05")
        self.assertEqual(framed_replies[1]["result"]["structuredContent"]["count"], 13)

        # 3. In-process stdout pollution guard
        def noisy_dispatch(name, args):
            print("NOISY LIBRARY STDOUT THAT MUST NOT CORRUPT JSON-RPC")
            return {"status": "ok", "tool": name}

        with mock.patch.object(mcp_server, "_dispatch_tool_call", side_effect=noisy_dispatch):
            reply = mcp_server.handle_request(
                {"jsonrpc": "2.0", "id": 201, "method": "tools/call", "params": {"name": "landscape_list_styles", "arguments": {}}}
            )
        self.assertFalse(reply["result"]["isError"])
        self.assertEqual(reply["result"]["structuredContent"]["status"], "ok")

    def test_shell_launchers_zero_env(self):
        if os.name != "nt":
            self.skipTest("Windows launcher verification")
        ps1 = str(SCRIPTS / "run_skill.ps1")
        cmd = str(SCRIPTS / "run_skill.cmd")
        env = _clean_env()

        # Test with discovered pwsh / powershell
        pwsh = landscape_cli.discover_powershell()
        self.assertIsNotNone(pwsh)
        shells = [str(pwsh)]
        win_ps = Path(r"C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe")
        if win_ps.is_file() and str(win_ps).lower() != str(pwsh).lower():
            shells.append(str(win_ps))
        for shell in shells:
            proc = subprocess.run(
                [shell, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", ps1, "styles"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                env=env,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, f"{shell}: {proc.stderr or proc.stdout}")
            data = json.loads(proc.stdout)
            self.assertEqual(data["count"], 13)
            self.assertEqual(data["styles"][0]["name"], "水彩虚实")

        proc_cmd = subprocess.run(
            [cmd, "doctor", "--no-ps"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            env=env,
            check=False,
        )
        self.assertEqual(proc_cmd.returncode, 0, proc_cmd.stderr or proc_cmd.stdout)
        self.assertTrue(json.loads(proc_cmd.stdout)["ready"])

    def test_install_adapters_isolated_home_and_project_dir(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake_home = Path(tmp) / "home"
            for d in (".codex", ".claude", ".gemini", ".cursor", ".agents"):
                (fake_home / d).mkdir(parents=True, exist_ok=True)
            res = install_adapters.install_targets(["all-detected"], apply=True, home=fake_home)
            linked_targets = {a["target"] for a in res["actions"] if a["action"] == "linked"}
            self.assertTrue({"codex", "claude", "gemini", "cursor", "agents"}.issubset(linked_targets))
            ver = install_adapters.verify_links(home=fake_home)
            self.assertTrue(ver["all_verified"])
            self.assertGreaterEqual(ver["linked_count"], 5)

            proj = Path(tmp) / "project"
            proj.mkdir()
            dry = install_adapters.install_project_adapters(proj, apply=False)
            self.assertFalse((proj / ".mcp.json").exists())
            self.assertTrue(any(a["action"] == "would_write" for a in dry["actions"]))

            applied = install_adapters.install_project_adapters(proj, apply=True)
            self.assertTrue((proj / ".agents" / "skills" / "landscape-cad-psd" / "SKILL.md").is_file())
            self.assertTrue((proj / ".cursor" / "rules" / "landscape-cad-psd.mdc").is_file())
            self.assertTrue((proj / ".windsurf" / "rules" / "landscape-cad-psd.md").is_file())
            self.assertTrue((proj / ".github" / "copilot-instructions.md").is_file())
            self.assertTrue((proj / ".mcp.json").is_file())
            self.assertTrue((proj / ".vscode" / "mcp.json").is_file())
            self.assertIn("servers", json.loads((proj / ".vscode" / "mcp.json").read_text("utf-8")))
            self.assertIn("mcpServers", json.loads((proj / ".mcp.json").read_text("utf-8")))
            self.assertTrue(any(a["action"] == "written" for a in applied["actions"]))

            # Second run must never overwrite existing files
            rerun = install_adapters.install_project_adapters(proj, apply=True)
            for act in rerun["actions"]:
                self.assertIn(act["action"], ("already_linked", "skipped_existing"))

        # Rules must not leak single-project globs
        cursor_rule = (SKILL / "adapters" / "cursor" / "landscape-cad-psd.mdc").read_text("utf-8")
        windsurf_rule = (SKILL / "adapters" / "windsurf" / "landscape-cad-psd.md").read_text("utf-8")
        self.assertNotIn("xincheng-print.json", cursor_rule)
        self.assertNotIn("xincheng-print.json", windsurf_rule)

    def test_multi_ai_markdown_links_valid(self):
        for rel in ("SKILL.md", "references/multi-ai-and-speed.md", "adapters/README.md"):
            file = SKILL / rel
            body = file.read_text("utf-8")
            links = [
                link.strip("<>").split("#", 1)[0]
                for link in re.findall(r"\]\((<[^>]+>|[^)]+)\)", body)
                if not link.startswith(("https://", "http://", "landscape://"))
            ]
            missing = [item for item in links if not (file.parent / item).is_file()]
            self.assertEqual(missing, [], f"Broken local links in {rel}: {missing}")


if __name__ == "__main__":
    unittest.main(verbosity=2)
