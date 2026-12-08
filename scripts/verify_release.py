"""Top-level release verification facade for RawTTS Phase 1 (A5)."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from deploy.build_check import check_docker_stack  # noqa: E402


def _check_frontend_contract(repo_root: Path) -> dict[str, Any]:
    next_cfg = repo_root / "frontend" / "next.config.mjs"
    standalone_server = repo_root / "frontend" / ".next" / "standalone" / "server.js"
    if not next_cfg.is_file():
        return {"ok": False, "detail": f"missing {next_cfg}"}

    cfg_text = next_cfg.read_text(encoding="utf-8")
    has_standalone = 'output: "standalone"' in cfg_text or "output: 'standalone'" in cfg_text
    has_base_path = "NEXT_PUBLIC_BASE_PATH" in cfg_text and "basePath" in cfg_text
    if not (has_standalone and has_base_path):
        return {
            "ok": False,
            "detail": "frontend/next.config.mjs missing standalone output or NEXT_PUBLIC_BASE_PATH basePath",
        }

    return {
        "ok": True,
        "standalone_built": standalone_server.is_file(),
        "detail": "frontend next.config.mjs standalone + basePath contract verified",
    }


def _run_pytest_suite(repo_root: Path) -> dict[str, Any]:
    cache_home = Path(os.environ.get("XDG_CACHE_HOME") or (Path.home() / ".cache"))
    tmpdir = cache_home / "scratch" / "rawtts-verify"
    tmpdir.mkdir(parents=True, exist_ok=True)

    venv_pytest = repo_root / "backend" / ".venv" / "bin" / "pytest"
    cmd = [str(venv_pytest), "backend/tests/", "-v"]
    env = os.environ.copy()
    env["TMPDIR"] = str(tmpdir)

    proc = subprocess.run(
        cmd,
        cwd=str(repo_root),
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    tail_lines = [line for line in proc.stdout.splitlines() if line.strip()][-5:]
    return {
        "ok": proc.returncode == 0,
        "returncode": proc.returncode,
        "tmpdir": str(tmpdir),
        "summary_tail": tail_lines,
        "stderr": proc.stderr.strip()[:400] if proc.stderr else "",
    }


def main() -> int:
    """Run Dockerlab stack checks, frontend contract check, and full backend pytest suite."""
    docker_result = check_docker_stack(REPO_ROOT)
    frontend_result = _check_frontend_contract(REPO_ROOT)
    pytest_result = _run_pytest_suite(REPO_ROOT)

    overall_ok = bool(
        docker_result.get("ok") and frontend_result.get("ok") and pytest_result.get("ok")
    )
    report = {
        "ok": overall_ok,
        "docker_stack": {
            "ok": docker_result["ok"],
            "total": docker_result["total"],
            "failed_count": docker_result["failed_count"],
        },
        "frontend_contract": frontend_result,
        "pytest_suite": pytest_result,
    }
    print(json.dumps(report, indent=2, ensure_ascii=False))
    return 0 if overall_ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
