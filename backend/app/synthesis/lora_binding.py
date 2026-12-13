"""LoRA checkpoint binding, anti-path-traversal, and anti-SSRF lora_url resolution (A42)."""

from __future__ import annotations

import ipaddress
import os
import re
from dataclasses import dataclass
from urllib.parse import urlparse

from app.errors import ErrorCode, OutcomeClass, RawTTSError
from app.storage.blob_store import BlobStore
from app.storage.training_repo import TrainingRepository

CHECKPOINT_ID_PATTERN = re.compile(r"^ckpt_[a-z0-9]{8,32}$")
_BLOCKED_METADATA_HOSTS = frozenset(
    {
        "169.254.169.254",
        "metadata.google.internal",
        "metadata.goog",
        "metadata",
        "0.0.0.0",
    }
)


@dataclass(frozen=True, slots=True)
class ResolvedLoraBinding:
    """Validated LoRA checkpoint metadata injected into synthesis quality_params."""

    checkpoint_id: str
    engine: str
    lora_url: str
    lora_sha256: str
    base_model_id: str


def validate_checkpoint_id(checkpoint_id: str) -> str:
    """Enforce strict ^ckpt_[a-z0-9]{8,32}$ format to block path traversal."""
    clean = checkpoint_id.strip()
    if (
        not clean
        or ".." in clean
        or "/" in clean
        or "\\" in clean
        or not CHECKPOINT_ID_PATTERN.match(clean)
    ):
        raise RawTTSError(
            ErrorCode.LORA_URL_SECURITY_VIOLATION,
            f"Invalid checkpoint_id format (must match ^ckpt_[a-z0-9]{{8,32}}$): {checkpoint_id!r}",
            http_status=422,
            outcome=OutcomeClass.FAILED,
        )
    return clean


def _parse_allowlisted_hosts(extra_hosts: set[str] | None = None) -> set[str]:
    hosts: set[str] = set()
    raw = os.environ.get("RAWTTS_LORA_URL_ALLOWLIST", "").strip()
    if raw:
        for item in raw.split(","):
            h = item.strip().lower()
            if h:
                hosts.add(h)
    public_base = os.environ.get("RAWTTS_PUBLIC_BASE_URL", "").strip()
    if public_base:
        parsed = urlparse(public_base)
        if parsed.hostname:
            hosts.add(parsed.hostname.lower())
    if extra_hosts:
        hosts.update(h.strip().lower() for h in extra_hosts if h.strip())
    return hosts


def validate_lora_url(
    url: str,
    *,
    allowed_hosts: set[str] | None = None,
) -> str:
    """Enforce anti-SSRF scheme, metadata-IP, and host allowlist guardrails on lora_url."""
    clean = url.strip()
    if not clean:
        raise RawTTSError(
            ErrorCode.LORA_URL_SECURITY_VIOLATION,
            "lora_url must not be empty",
            http_status=422,
            outcome=OutcomeClass.FAILED,
        )
    # Relative signed BlobStore paths (e.g. /blobs/... or /rawtts/blobs/...) are same-origin safe.
    if clean.startswith("/") and not clean.startswith("//"):
        if ".." in clean or "\\" in clean:
            raise RawTTSError(
                ErrorCode.LORA_URL_SECURITY_VIOLATION,
                f"Relative lora_url contains forbidden traversal tokens: {clean!r}",
                http_status=422,
                outcome=OutcomeClass.FAILED,
            )
        return clean

    parsed = urlparse(clean)
    if parsed.scheme.lower() not in ("http", "https"):
        raise RawTTSError(
            ErrorCode.LORA_URL_SECURITY_VIOLATION,
            f"Unsupported lora_url scheme '{parsed.scheme}'; only http/https allowed",
            http_status=422,
            outcome=OutcomeClass.FAILED,
        )
    if parsed.username or parsed.password or not parsed.hostname:
        raise RawTTSError(
            ErrorCode.LORA_URL_SECURITY_VIOLATION,
            f"Malformed lora_url authority: {clean!r}",
            http_status=422,
            outcome=OutcomeClass.FAILED,
        )

    host = parsed.hostname.lower()
    if host in _BLOCKED_METADATA_HOSTS:
        raise RawTTSError(
            ErrorCode.LORA_URL_SECURITY_VIOLATION,
            f"Blocked metadata/unspecified host in lora_url: {host}",
            http_status=422,
            outcome=OutcomeClass.FAILED,
        )

    try:
        ip_obj = ipaddress.ip_address(host)
        if ip_obj.is_link_local or ip_obj.is_unspecified or ip_obj.is_multicast:
            raise RawTTSError(
                ErrorCode.LORA_URL_SECURITY_VIOLATION,
                f"Blocked link-local/multicast IP in lora_url: {host}",
                http_status=422,
                outcome=OutcomeClass.FAILED,
            )
    except ValueError:
        pass

    allowlist = _parse_allowlisted_hosts(allowed_hosts)
    if allowlist and host not in allowlist:
        raise RawTTSError(
            ErrorCode.LORA_URL_SECURITY_VIOLATION,
            f"lora_url host '{host}' is not in allowlist ({', '.join(sorted(allowlist))})",
            http_status=422,
            outcome=OutcomeClass.FAILED,
        )
    return clean


async def resolve_synthesis_checkpoint(
    *,
    training_repo: TrainingRepository | None,
    blob_store: BlobStore,
    tenant_id: str,
    voice_id: str,
    checkpoint_id: str | None,
    requested_engine: str | None = None,
    url_ttl_seconds: int = 900,
    allowed_hosts: set[str] | None = None,
) -> ResolvedLoraBinding | None:
    """Resolve optional checkpoint_id ('active' or ckpt_*) into a validated LoRA binding."""
    if checkpoint_id is None or not checkpoint_id.strip():
        return None
    if training_repo is None:
        raise RawTTSError(
            ErrorCode.CHECKPOINT_NOT_FOUND,
            "Checkpoint registry is not configured for this application",
            outcome=OutcomeClass.NOT_RUN,
        )

    raw_id = checkpoint_id.strip()
    if raw_id.lower() == "active":
        checkpoints = await training_repo.list_checkpoints(tenant_id, voice_id)
        ckpt = next((c for c in checkpoints if c.is_active), None)
        if ckpt is None:
            raise RawTTSError(
                ErrorCode.CHECKPOINT_NOT_FOUND,
                f"Voice {voice_id} has no active LoRA checkpoint",
                outcome=OutcomeClass.NOT_RUN,
            )
    else:
        valid_id = validate_checkpoint_id(raw_id)
        ckpt = await training_repo.get_checkpoint(tenant_id, voice_id, valid_id)
        if ckpt is None:
            raise RawTTSError(
                ErrorCode.CHECKPOINT_NOT_FOUND,
                f"Checkpoint not found for voice {voice_id}: {valid_id}",
                outcome=OutcomeClass.NOT_RUN,
            )

    clean_req_engine = (requested_engine or "").strip().lower()
    if clean_req_engine and clean_req_engine != "auto" and clean_req_engine != ckpt.engine:
        raise RawTTSError(
            ErrorCode.CHECKPOINT_ENGINE_MISMATCH,
            f"Checkpoint {ckpt.checkpoint_id} targets engine '{ckpt.engine}', "
            f"incompatible with requested engine '{clean_req_engine}' (never silently dropped)",
            http_status=422,
            outcome=OutcomeClass.FAILED,
        )

    signed_url = blob_store.sign_url(ckpt.artifact_key, ttl_seconds=url_ttl_seconds)
    public_base = os.environ.get("RAWTTS_PUBLIC_BASE_URL", "").strip().rstrip("/")
    if public_base and signed_url.startswith("/"):
        signed_url = f"{public_base}{signed_url}"
    validated_url = validate_lora_url(signed_url, allowed_hosts=allowed_hosts)
    return ResolvedLoraBinding(
        checkpoint_id=ckpt.checkpoint_id,
        engine=ckpt.engine,
        lora_url=validated_url,
        lora_sha256=ckpt.artifact_sha256,
        base_model_id=ckpt.base_model_id,
    )
