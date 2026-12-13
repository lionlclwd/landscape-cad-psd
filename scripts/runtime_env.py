"""Auto-discover Python, Node, ag-psd, ICC, cache and Photoshop runtime paths.

This removes environment-specific boilerplate (NODE_PATH, .venv paths, shared
CAD cache flags) so any AI model or agent architecture can invoke the skill
reliably with minimal arguments.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

SCRIPTS_DIR = Path(__file__).resolve().parent
SKILL_ROOT = SCRIPTS_DIR.parent
PROJECT_ROOT = SKILL_ROOT.parent


def _is_usable_python(candidate: Path) -> bool:
    if not candidate.is_file():
        return False
    if candidate.absolute() == Path(sys.executable).absolute():
        return sys.version_info >= (3, 11)
    try:
        probe = subprocess.run(
            [str(candidate), "-E", "-c", "import sys; sys.exit(sys.version_info < (3, 11))"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            timeout=3,
            check=False,
        )
        return probe.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def discover_python(preferred: str | None = None) -> Path:
    if preferred:
        p = Path(preferred)
        if _is_usable_python(p):
            return p.absolute()
        found = shutil.which(preferred)
        if found:
            found_path = Path(found)
            if _is_usable_python(found_path):
                return found_path.absolute()
    candidates = [
        SKILL_ROOT / ".venv" / "Scripts" / "python.exe",
        SKILL_ROOT / ".venv" / "bin" / "python",
        PROJECT_ROOT / ".venv" / "Scripts" / "python.exe",
        PROJECT_ROOT / ".venv" / "bin" / "python",
        Path(sys.executable),
    ]
    for candidate in candidates:
        if _is_usable_python(candidate):
            return candidate.absolute()
    raise RuntimeError("No usable Python 3.11+ interpreter found; repair the project .venv or install Python.")


def discover_node(preferred: str | None = None) -> Path | None:
    if preferred:
        p = Path(preferred)
        if p.is_file():
            return p.resolve()
    found = shutil.which(preferred or "node")
    return Path(found).resolve() if found else None


def discover_node_modules(preferred: str | None = None) -> Path | None:
    candidates: list[Path] = []
    if preferred:
        candidates.append(Path(preferred))
    env_node_path = os.environ.get("NODE_PATH", "")
    for part in env_node_path.split(os.pathsep):
        if part.strip():
            candidates.append(Path(part.strip()))
    candidates.extend([
        SKILL_ROOT / "node_modules",
        PROJECT_ROOT / "node_modules",
        Path.cwd() / "node_modules",
    ])
    cursor = SKILL_ROOT
    for _ in range(5):
        parent = cursor.parent
        if parent == cursor:
            break
        candidates.append(parent / "node_modules")
        cursor = parent
    seen: set[str] = set()
    for directory in candidates:
        key = str(directory).lower()
        if key in seen:
            continue
        seen.add(key)
        if (directory / "ag-psd").is_dir():
            return directory.resolve()
    return None


def discover_icc(preferred: str | None = None) -> Path | None:
    if preferred:
        p = Path(preferred)
        if p.is_file():
            return p.resolve()
    windir = Path(os.environ.get("WINDIR", r"C:\Windows"))
    candidates = [
        windir / "System32" / "spool" / "drivers" / "color" / "sRGB Color Space Profile.icm",
        Path("/System/Library/ColorSync/Profiles/sRGB Profile.icc"),
        Path("/usr/share/color/icc/colord/sRGB.icc"),
    ]
    for candidate in candidates:
        if candidate.is_file():
            return candidate.resolve()
    return None


def discover_powershell() -> Path | None:
    for name in ("pwsh", "powershell"):
        found = shutil.which(name)
        if found:
            return Path(found).resolve()
    return None


def default_cache_dir() -> Path:
    env_cache = os.environ.get("LANDSCAPE_CAD_CACHE", "").strip()
    if env_cache:
        return Path(env_cache).resolve()
    shared = SKILL_ROOT / ".cache" / "landscape-cad-psd"
    return shared.resolve()


def recommended_workers(requested: int | None = None) -> int:
    cpus = os.cpu_count() or 4
    if requested is not None and requested > 0:
        return max(1, min(16, int(requested)))
    return max(2, min(12, cpus // 2 if cpus >= 8 else cpus))


def build_subprocess_env(extra: dict[str, str] | None = None) -> dict[str, str]:
    env = os.environ.copy()
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    env.setdefault("OPENBLAS_NUM_THREADS", "1")
    node_modules = discover_node_modules()
    if node_modules:
        current = env.get("NODE_PATH", "")
        parts = [p for p in current.split(os.pathsep) if p]
        nm_str = str(node_modules)
        if nm_str.lower() not in {p.lower() for p in parts}:
            parts.insert(0, nm_str)
        env["NODE_PATH"] = os.pathsep.join(parts)
    if extra:
        env.update(extra)
    return env


def probe_photoshop(*, warm: bool = False, timeout_s: int = 20) -> dict[str, Any]:
    """Check Windows Photoshop COM status without hanging on cold starts unless warm=True."""
    if os.name != "nt":
        return {"available": False, "running": False, "platform": sys.platform, "reason": "non-windows"}
    pwsh = discover_powershell()
    if not pwsh:
        return {"available": False, "running": False, "reason": "powershell-not-found"}
    warm_literal = "$true" if warm else "$false"
    ps_script = (
        f"$warm = {warm_literal};"
        "$proc = Get-Process Photoshop -ErrorAction SilentlyContinue | Select-Object -First 1;"
        "$com = $null;"
        "$ver = $null;"
        "$fileVer = $null;"
        "if ($proc) { try { $fileVer = $proc.MainModule.FileVersionInfo.ProductVersion } catch {} }"
        "$warmed = $false;"
        "$comBusy = $false;"
        "$err = $null;"
        "if ($proc -or $warm) {"
        "  try {"
        "    $com = New-Object -ComObject Photoshop.Application;"
        "    $ver = $com.Version;"
        "    if ([string]::IsNullOrEmpty($ver)) { $ver = $com.DoJavaScript('app.version') }"
        "    $warmed = $true;"
        "  } catch {"
        "    $msg = $_.Exception.Message;"
        "    if ($msg -match '0x8001010A|0x80010001|RPC_E_SERVERCALL_RETRYLATER|RPC_E_CALL_REJECTED') {"
        "      $comBusy = $true;"
        "      $err = 'Photoshop COM is busy (0x8001010A). Dismiss any open modal dialog (such as Color Picker or Save dialog) in Photoshop and retry.';"
        "    } else { $err = $msg }"
        "  }"
        "  finally { if ($null -ne $com) { [Runtime.InteropServices.Marshal]::ReleaseComObject($com) | Out-Null } }"
        "}"
        "$progId = [bool](Get-ItemProperty 'HKLM:\\SOFTWARE\\Classes\\Photoshop.Application' -ErrorAction SilentlyContinue);"
        "@{running=[bool]$proc; pid=if($proc){$proc.Id}else{$null}; com_registered=$progId; com_busy=$comBusy; warmed=$warmed; version=if($ver){$ver}else{$fileVer}; error=$err} | ConvertTo-Json -Compress"
    )
    try:
        proc = subprocess.run(
            [str(pwsh), "-NoProfile", "-Command", ps_script],
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=timeout_s,
            check=False,
        )
        raw = (proc.stdout or "").strip()
        data = json.loads(raw) if raw.startswith("{") else {"raw": raw, "stderr": proc.stderr.strip()}
        data["available"] = bool(data.get("warmed") or
                                 (not warm and not data.get("running") and data.get("com_registered") and not data.get("error")))
        return data
    except Exception as exc:
        return {"available": False, "running": False, "error": str(exc)}


def environment_report(*, check_photoshop: bool = True, warm_photoshop: bool = False) -> dict[str, Any]:
    py = discover_python()
    node = discover_node()
    node_modules = discover_node_modules()
    icc = discover_icc()
    pwsh = discover_powershell()
    cache = default_cache_dir()
    ps = probe_photoshop(warm=warm_photoshop) if check_photoshop else {"skipped": True}
    modules = ("PIL", "numpy", "ezdxf", "shapely", "psd_tools")
    import_check = (
        "import importlib, json, sys\nmissing = []\nfor name in sys.argv[1:]:\n"
        " try: importlib.import_module(name)\n except Exception: missing.append(name)\nprint(json.dumps(missing))"
    )
    try:
        probe = subprocess.run([str(py), "-c", import_check, *modules], capture_output=True,
                               encoding="utf-8", errors="replace", check=True, timeout=20)
        missing = json.loads(probe.stdout)
    except (OSError, ValueError, subprocess.SubprocessError):
        missing = list(modules)
    pngjs_ready = bool(node_modules and (node_modules / "pngjs").is_dir())
    toolchain_ready = bool(not missing and node and node_modules and pngjs_ready and icc and pwsh)
    ready = bool(toolchain_ready and (not check_photoshop or ps.get("available")))
    return {
        "ready": ready,
        "toolchain_ready": toolchain_ready,
        "skill_root": str(SKILL_ROOT),
        "project_root": str(PROJECT_ROOT),
        "python": str(py),
        "missing_python_modules": missing,
        "node": str(node) if node else None,
        "node_modules": str(node_modules) if node_modules else None,
        "ag_psd_ready": bool(node_modules and (node_modules / "ag-psd").is_dir()),
        "pngjs_ready": pngjs_ready,
        "icc_profile": str(icc) if icc else None,
        "powershell": str(pwsh) if pwsh else None,
        "default_cache_dir": str(cache),
        "cpu_count": os.cpu_count() or 4,
        "recommended_workers": recommended_workers(),
        "photoshop": ps,
    }
