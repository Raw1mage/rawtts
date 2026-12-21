"""Top-level release verification facade for RawTTS Phase 1 (A5)."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from deploy.build_check import check_docker_stack  # noqa: E402


def _scratch_tmpdir() -> Path:
    cache_home = Path(os.environ.get("XDG_CACHE_HOME") or (Path.home() / ".cache"))
    tmpdir = cache_home / "scratch" / "rawtts-verify"
    tmpdir.mkdir(parents=True, exist_ok=True)
    return tmpdir


def _run_frontend_tests(repo_root: Path) -> dict[str, Any]:
    bun_bin = shutil.which("bun")
    if not bun_bin:
        return {
            "ok": False,
            "returncode": -1,
            "tests_ran": 0,
            "detail": "bun binary not found on PATH",
        }

    test_rel = "frontend/tests/meeting-live-slides.test.ts"
    test_path = repo_root / test_rel
    if not test_path.is_file():
        return {
            "ok": False,
            "returncode": -1,
            "tests_ran": 0,
            "detail": f"missing {test_path}",
        }

    tmpdir = _scratch_tmpdir()
    env = os.environ.copy()
    env["TMPDIR"] = str(tmpdir)

    proc = subprocess.run(
        [bun_bin, "test", test_rel],
        cwd=str(repo_root),
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    combined = f"{proc.stdout}\n{proc.stderr}"
    ran_match = re.search(r"Ran\s+(\d+)\s+tests?", combined)
    tests_ran = int(ran_match.group(1)) if ran_match else 0
    ok = proc.returncode == 0 and tests_ran > 0
    tail_lines = [line for line in combined.splitlines() if line.strip()][-6:]
    return {
        "ok": ok,
        "returncode": proc.returncode,
        "tests_ran": tests_ran,
        "tmpdir": str(tmpdir),
        "summary_tail": tail_lines,
    }


def _check_frontend_contract(repo_root: Path) -> dict[str, Any]:
    next_cfg = repo_root / "frontend" / "next.config.mjs"
    frontend_dir = repo_root / "frontend"
    next_dir = frontend_dir / ".next"
    standalone_server = next_dir / "standalone" / "server.js"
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

    builder_bin = shutil.which("npm") or shutil.which("bun")
    if not builder_bin:
        return {
            "ok": False,
            "standalone_built": False,
            "detail": "neither npm nor bun found on PATH for frontend production build",
        }

    if next_dir.exists():
        shutil.rmtree(next_dir)

    tmpdir = _scratch_tmpdir()
    env = os.environ.copy()
    env["NEXT_PUBLIC_BASE_PATH"] = "/rawtts"
    env["TMPDIR"] = str(tmpdir)

    proc = subprocess.run(
        [builder_bin, "run", "build"],
        cwd=str(frontend_dir),
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    built = standalone_server.is_file()
    ok = proc.returncode == 0 and built
    tail_lines = [line for line in proc.stdout.splitlines() if line.strip()][-6:]
    return {
        "ok": ok,
        "returncode": proc.returncode,
        "builder": Path(builder_bin).name,
        "standalone_built": built,
        "tmpdir": str(tmpdir),
        "summary_tail": tail_lines,
        "stderr": proc.stderr.strip()[:400] if proc.stderr else "",
        "detail": (
            "frontend next.config.mjs contract + fresh production build verified"
            if ok
            else "frontend production build failed or standalone server.js missing"
        ),
    }


def _run_pytest_suite(repo_root: Path) -> dict[str, Any]:
    tmpdir = _scratch_tmpdir()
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
    """Run Dockerlab stack, frontend tests, frontend build contract, and backend pytest gate."""
    docker_result = check_docker_stack(REPO_ROOT)
    frontend_tests_result = _run_frontend_tests(REPO_ROOT)
    frontend_result = _check_frontend_contract(REPO_ROOT)
    pytest_result = _run_pytest_suite(REPO_ROOT)

    overall_ok = bool(
        docker_result.get("ok")
        and frontend_tests_result.get("ok")
        and frontend_result.get("ok")
        and pytest_result.get("ok")
    )
    report = {
        "ok": overall_ok,
        "docker_stack": {
            "ok": docker_result["ok"],
            "total": docker_result["total"],
            "failed_count": docker_result["failed_count"],
        },
        "frontend_tests": frontend_tests_result,
        "frontend_contract": frontend_result,
        "pytest_suite": pytest_result,
    }
    print(json.dumps(report, indent=2, ensure_ascii=False))
    return 0 if overall_ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
