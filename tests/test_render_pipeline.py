import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stdout
from pathlib import Path
from threading import Barrier
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))

import ezdxf
import landscape_cli
import mcp_server
from cache_io import cache_lock
from dxf_verify_cache import build_or_load_dxf_verify_cache
from prepare_print_board import project_coverage, proof_compression


class RenderPipelineTests(unittest.TestCase):
    def test_proof_compression_depends_on_disk_and_number_of_proofs(self):
        job = dict(size=[6000,3375], before='before.png', crown_shadow_proof={'file':'off.png'})
        with patch('prepare_print_board.shutil.disk_usage') as usage:
            usage.return_value.free = 2**30 + 4 * 6000 * 3375 * 4
            self.assertEqual(proof_compression(job, '.'), 0)
            job['overlay_proof'] = {'file':'overlay-off.png'}
            self.assertEqual(proof_compression(job, '.'), 1)
            usage.return_value.free = 0
            self.assertEqual(proof_compression(job, '.'), 1)

    def batch(self, root, *options):
        return landscape_cli.build_parser().parse_args([
            "render-batch", "--source-job", "job", "--brief", "brief", "--dxf", "source",
            "--work-root", str(root / "work"), "--delivery-root", str(root / "delivery"),
            "--cad-cache", str(root / "cache"), "--styles", "pale_editorial,waterfront_ecological",
            *options,
        ])

    def test_two_lanes_start_with_empty_cache_and_preserve_order(self):
        barrier = Barrier(2)

        def render(params):
            barrier.wait(timeout=4)
            return {"status": "ok", "style": params["style"], "workers": params["workers"]}

        with tempfile.TemporaryDirectory() as tmp, patch.object(landscape_cli, "_execute_render_single", render):
            result = landscape_cli.cmd_render_batch(self.batch(Path(tmp), "--workers", "2"))
        self.assertEqual(result["status"], "ok", result)
        self.assertEqual([row["style"] for row in result["results"]], ["pale_editorial", "waterfront_ecological"])
        self.assertEqual([row["workers"] for row in result["results"]], [1, 1])

    def test_single_worker_and_colliding_outputs(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(landscape_cli, "_execute_render_single",
                return_value={"status": "ok"}) as render:
            result = landscape_cli.cmd_render_batch(self.batch(Path(tmp), "--workers", "1"))
            self.assertEqual((result["pipeline_concurrency"], result["workers_per_board"]), (1, 1))
            render.reset_mock()
            for styles in ("pale_editorial,pale_editorial", "A,a", "one/two,one_two"):
                with self.assertRaisesRegex(ValueError, "share an output directory"):
                    landscape_cli.cmd_render_batch(self.batch(Path(tmp), "--styles", styles))
            render.assert_not_called()

    def test_independent_render_cannot_share_active_delivery(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            first = {"work":root/"first","delivery":root/"output"}
            second = dict(first, work=root/"second")
            def competing_call(_):
                with self.assertRaisesRegex(ValueError, "owns this output directory"):
                    landscape_cli._execute_render_single(second)
            with patch.object(landscape_cli, "_render_stages", side_effect=competing_call) as render:
                landscape_cli._execute_render_single(first)
                self.assertEqual(render.call_count, 1)
            with patch.object(landscape_cli, "_render_stages", return_value="retried"):
                self.assertEqual(landscape_cli._execute_render_single(second), "retried")

    def test_partial_failures_reach_shell(self):
        with tempfile.TemporaryDirectory() as tmp:
            argv = ["render-batch", "--source-job", "job", "--brief", "brief", "--dxf", "dxf",
                    "--styles", "first,second", "--workers", "1", "--work-root", tmp, "--delivery-root", tmp,
                    "--cad-cache", tmp]
            output = io.StringIO()
            with patch.object(landscape_cli, "_execute_render_single", side_effect=[{"status":"ok"}, ValueError("failed")]), \
                 redirect_stdout(output):
                self.assertEqual(landscape_cli.main(argv), 1)
            result = json.loads(output.getvalue())
            self.assertEqual((result["succeeded"], result["failed"]), (1, 1))
            request = {"jsonrpc":"2.0", "id":7, "method":"tools/call",
                       "params":{"name":"landscape_render_batch","arguments":{
                           "source_job":"job","brief":"brief","dxf":"dxf","styles":"first,second",
                           "work_root":tmp,"delivery_root":tmp}}}
            with patch.object(mcp_server, "_dispatch_tool_call", return_value=result):
                reply = mcp_server.handle_request(request)["result"]
            self.assertTrue(reply["isError"])
            self.assertEqual(reply["structuredContent"]["results"], result["results"])

    def test_process_death_releases_cache_lock(self):
        with tempfile.TemporaryDirectory() as tmp:
            lock = Path(tmp) / "cache.lock"
            code = ("import os, sys\nfrom pathlib import Path\nfrom cache_io import cache_lock\n"
                    "with cache_lock(Path(sys.argv[1])): os._exit(23)")
            child = subprocess.run([sys.executable, "-c", code, str(lock)], cwd=SCRIPTS, timeout=8)
            self.assertEqual(child.returncode, 23)
            with cache_lock(lock, timeout_s=1), self.assertRaises(TimeoutError):
                with cache_lock(lock, timeout_s=0.1):
                    self.fail("Two owners acquired the same entry")

    @unittest.skipUnless(os.name == "nt", "Windows launchers")
    def test_launchers_skip_unusable_venv_and_propagate_exit(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            scripts = root / "skill" / "scripts"
            scripts.mkdir(parents=True)
            shim = root / ".venv" / "Scripts" / "python.exe"
            shim.parent.mkdir(parents=True)
            shutil.copyfile(Path(os.environ["SystemRoot"]) / "System32" / "where.exe", shim)
            source = "import json, sys; print(json.dumps(sys.argv[1:])); sys.exit(7)"
            (scripts / "landscape_cli.py").write_text(source, encoding="utf-8")
            for name in ("run_skill.ps1", "run_skill.cmd"):
                shutil.copyfile(SCRIPTS / name, scripts / name)
            for command in ([str(scripts / "run_skill.cmd")],
                            [str(landscape_cli.discover_powershell()), "-NoProfile", "-File", str(scripts / "run_skill.ps1")]):
                result = subprocess.run([*command, "--config", "中文 项目.json"], capture_output=True,
                                        encoding="utf-8", errors="replace", timeout=15)
                self.assertEqual(result.returncode, 7, result.stderr)
                self.assertEqual(json.loads(result.stdout), ["--config", "中文 项目.json"])

    def test_dxf_extracted_once_and_corrupt_entry_rebuilt(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "source.dxf"
            doc = ezdxf.new()
            ring = doc.modelspace().add_lwpolyline([(0,0),(0,1),(1,1)], close=True)
            doc.saveas(source)
            registration = {"geometry": [{"handle": ring.dxf.handle}]}
            def extract():
                return build_or_load_dxf_verify_cache(source, "sample", registration, root)[0]
            with patch("dxf_verify_cache.ezdxf.readfile", wraps=ezdxf.readfile) as parse:
                with ThreadPoolExecutor(max_workers=4) as pool:
                    readers = [future.result() for future in [pool.submit(extract) for _ in range(4)]]
                self.assertEqual(parse.call_count, 1)
                self.assertEqual(sum(result.cache_hit for result in readers), 3)
                readers[0].cache_file.write_text("{", encoding="utf-8")
                rebuilt = extract()
                self.assertEqual(parse.call_count, 2)
                self.assertEqual(rebuilt.data, readers[0].data)

    def test_coverage_evidence_follows_each_board_and_geometry(self):
        cfg = {"dpi": 300, "scale": 1000, "map_frame": [0,0,100,100]}
        geom = {"site": [{"loops":[[(0,0),(100,0),(100,100),(0,100)]]}]}
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            first, second = root / "first", root / "second"
            first.mkdir()
            second.mkdir()
            report, hit = project_coverage(cfg, geom, first, 200, [], {}, root/"cache")
            self.assertFalse(hit)
            original = Path(report["review_image"]).read_bytes()
            Path(report["review_image"]).unlink()
            cached, hit = project_coverage(cfg, geom, second, 200, [], {}, root/"cache")
            self.assertTrue(hit)
            self.assertEqual(Path(cached["review_image"]).parent, second)
            self.assertEqual(Path(cached["review_image"]).read_bytes(), original)
            geom["fields"] = geom["site"]
            changed, hit = project_coverage(cfg, geom, second, 200, [], {}, root/"cache")
            self.assertFalse(hit)
            self.assertGreater(changed["effective_coverage_ratio"], cached["effective_coverage_ratio"])
