"""Deterministic Dockerlab packaging and contract verifier (A51)."""

from __future__ import annotations

import re
import shutil
import subprocess
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any


@dataclass(frozen=True, slots=True)
class CheckResult:
    """Single contract check result."""

    name: str
    passed: bool
    detail: str


_SECRET_PATTERNS = (
    re.compile(r"(?:sk|ghp|gho|AIza|xoxb)-[A-Za-z0-9_-]{12,}"),
    re.compile(r"BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY"),
)


def _check_file_contains(
    path: Path,
    required_snippets: tuple[str, ...],
    label: str,
) -> list[CheckResult]:
    if not path.is_file():
        return [CheckResult(name=f"{label}:exists", passed=False, detail=f"missing {path}")]
    text = path.read_text(encoding="utf-8")
    results: list[CheckResult] = []
    for snippet in required_snippets:
        ok = snippet in text
        results.append(
            CheckResult(
                name=f"{label}:{snippet}",
                passed=ok,
                detail="ok" if ok else f"missing expected snippet {snippet!r} in {path.name}",
            )
        )
    for pat in _SECRET_PATTERNS:
        if pat.search(text):
            results.append(
                CheckResult(
                    name=f"{label}:no_hardcoded_secret",
                    passed=False,
                    detail=f"potential secret pattern matched in {path.name}",
                )
            )
            return results
    results.append(CheckResult(name=f"{label}:no_hardcoded_secret", passed=True, detail="clean"))
    return results


def _run_compose_config(compose_path: Path) -> CheckResult:
    docker_bin = shutil.which("docker")
    if not docker_bin:
        return CheckResult(
            name="compose:syntax",
            passed=True,
            detail="docker CLI not installed; skipped live compose config check",
        )
    proc = subprocess.run(
        [docker_bin, "compose", "-f", str(compose_path), "config"],
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode == 0:
        return CheckResult(name="compose:syntax", passed=True, detail="docker compose config ok")
    stderr = (proc.stderr or proc.stdout or "").strip()
    return CheckResult(
        name="compose:syntax",
        passed=False,
        detail=f"docker compose config failed (rc={proc.returncode}): {stderr[:300]}",
    )


def check_docker_stack(repo_root: Path | None = None) -> dict[str, Any]:
    """Validate Dockerfiles, nginx.conf, docker-compose.yml, and .env.example contracts."""
    root = (repo_root or Path(__file__).resolve().parent.parent).resolve()
    checks: list[CheckResult] = []

    checks.extend(
        _check_file_contains(
            root / "backend" / "Dockerfile",
            (
                "FROM python:3.12-slim",
                "USER rawtts",
                "EXPOSE 8000",
                "RAWTTS_DATA_DIR=/data",
                "HEALTHCHECK",
                "uvicorn",
                "app.main:app",
            ),
            "backend_dockerfile",
        )
    )
    checks.extend(
        _check_file_contains(
            root / "frontend" / "Dockerfile",
            (
                "FROM node:22-alpine",
                "NEXT_PUBLIC_BASE_PATH=/rawtts",
                "NEXT_PUBLIC_UXBR_ENABLED=true",
                "USER node",
                "EXPOSE 3000",
                "HEALTHCHECK",
                "server.js",
            ),
            "frontend_dockerfile",
        )
    )
    checks.extend(
        _check_file_contains(
            root / "deploy" / "nginx.conf",
            (
                "listen 8080;",
                "location ^~ /rawtts/api/events",
                "proxy_buffering off;",
                "location ^~ /rawtts/api/",
                "location ^~ /rawtts/v1/",
                "location ^~ /rawtts/blobs/",
                "location = /rawtts/mcp",
                "location ^~ /rawtts/mcp/",
                "location = /rawtts/health",
                "location = /rawtts/metrics",
                "location = /rawtts",
                "location ^~ /rawtts/",
            ),
            "nginx_conf",
        )
    )
    checks.extend(
        _check_file_contains(
            root / "deploy" / "docker-compose.yml",
            (
                "backend:",
                "frontend:",
                "gateway:",
                "gpu-worker:",
                "rawtts_data:/data",
                "${RAWTTS_PORT:-8115}:8080",
                "env_file:",
                "../.env",
                "condition: service_healthy",
                'profiles: ["gpu-worker"]',
            ),
            "docker_compose",
        )
    )
    checks.extend(
        _check_file_contains(
            root / ".env.example",
            (
                "RAWTTS_PORT=8115",
                "RAWTTS_API_TOKEN=",
                "RAWTTS_SIGNING_SECRET=change-me-in-production",
                "RAWTTS_BLOB_URL_PREFIX=/rawtts/blobs",
                "RAWTTS_PUBLIC_BASE_URL=",
                "RAWTTS_DB_BACKEND=sqlite",
                "RAWTTS_BLOB_BACKEND=local",
                "RAWTTS_DEFAULT_PROVIDER=mock",
                "NEXT_PUBLIC_BASE_PATH=/rawtts",
                "NEXT_PUBLIC_UXBR_ENABLED=true",
                "NEXT_PUBLIC_UXBR_ORIGIN=https://cms.thesmart.cc",
                "NEXT_PUBLIC_UXBR_PROJECT=6c7cccb888a0f24a85d8ff7eda46b62d9e7e6f88",
            ),
            "env_example",
        )
    )
    checks.extend(
        _check_file_contains(
            root / "backend" / ".dockerignore",
            (".venv", "__pycache__", ".pytest_cache", "tests"),
            "backend_dockerignore",
        )
    )
    checks.extend(
        _check_file_contains(
            root / "frontend" / ".dockerignore",
            ("node_modules", ".next", ".env*"),
            "frontend_dockerignore",
        )
    )

    checks.append(_run_compose_config(root / "deploy" / "docker-compose.yml"))

    failed = [c for c in checks if not c.passed]
    return {
        "ok": len(failed) == 0,
        "total": len(checks),
        "failed_count": len(failed),
        "checks": [asdict(c) for c in checks],
    }


if __name__ == "__main__":
    import json
    import sys

    summary = check_docker_stack()
    print(json.dumps(summary, indent=2))
    sys.exit(0 if summary["ok"] else 1)
