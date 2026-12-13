"""BlobStore protocol, LocalBlobStore (HMAC-SHA256 signed URLs), and S3 config hook (A32)."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol, runtime_checkable

from app.errors import ErrorCode, OutcomeClass, RawTTSError


@dataclass(frozen=True, slots=True)
class BlobMetadata:
    """Metadata returned for stored audio, SRT, or archive blobs."""

    key: str
    sha256: str
    size_bytes: int
    content_type: str


@dataclass(frozen=True, slots=True)
class BlobOutcome:
    """Typed outcome envelope for BlobStore list/read operations."""

    outcome: OutcomeClass
    items: list[BlobMetadata]


@dataclass(frozen=True, slots=True)
class S3BlobStoreConfig:
    """Configuration hook for S3 / Cloudflare R2 / ModaOne S3 blob backends."""

    endpoint_url: str
    bucket: str
    region: str = "auto"
    access_key_id: str | None = None
    secret_access_key: str | None = None
    prefix: str = "rawtts/"


@runtime_checkable
class BlobStore(Protocol):
    """Abstract object storage interface for audio clips, SRTs, and ZIP archives."""

    async def put_blob(
        self,
        key: str,
        data: bytes,
        *,
        content_type: str = "application/octet-stream",
        expected_sha256: str | None = None,
    ) -> BlobMetadata: ...

    async def get_blob(self, key: str) -> tuple[bytes, BlobMetadata]: ...

    async def head_blob(self, key: str) -> BlobMetadata | None: ...

    async def delete_blob(self, key: str) -> bool: ...

    async def list_prefix(self, prefix: str = "") -> BlobOutcome: ...

    def sign_url(self, key: str, ttl_seconds: int = 900) -> str: ...

    def verify_token(self, token: str) -> str: ...


class LocalBlobStore:
    """Local filesystem BlobStore with atomic writes, SHA-256 checks, and HMAC URLs."""

    def __init__(
        self,
        root_dir: str | Path,
        signing_secret: str,
        *,
        url_prefix: str = "/blobs",
        public_base_url: str = "",
    ) -> None:
        if not signing_secret or not signing_secret.strip():
            raise ValueError("signing_secret must be a non-empty string")
        self._root_dir = Path(root_dir).resolve()
        self._objects_dir = (self._root_dir / "objects").resolve()
        self._meta_dir = (self._root_dir / "meta").resolve()
        self._staging_dir = (self._root_dir / ".staging").resolve()
        self._objects_dir.mkdir(parents=True, exist_ok=True)
        self._meta_dir.mkdir(parents=True, exist_ok=True)
        self._staging_dir.mkdir(parents=True, exist_ok=True)
        self._secret = signing_secret.encode("utf-8")
        clean_prefix = url_prefix.strip().rstrip("/") or "/blobs"
        self._url_prefix = clean_prefix if clean_prefix.startswith("/") else f"/{clean_prefix}"
        self._public_base_url = public_base_url.strip().rstrip("/")

    @property
    def root_dir(self) -> Path:
        """Return resolved root directory."""
        return self._root_dir

    def _validate_key(self, key: str) -> str:
        """Normalize and validate a relative blob key, rejecting traversal attempts."""
        if not key or "\x00" in key or "\\" in key or key.startswith("/"):
            raise RawTTSError(
                ErrorCode.BLOB_SIGNATURE_INVALID,
                "Invalid blob key format",
                outcome=OutcomeClass.FAILED,
            )
        parts = [p for p in key.split("/") if p]
        if not parts or any(p in (".", "..") for p in parts):
            raise RawTTSError(
                ErrorCode.BLOB_SIGNATURE_INVALID,
                "Path traversal detected in blob key",
                outcome=OutcomeClass.FAILED,
            )
        return "/".join(parts)

    def _resolve_object_path(self, key: str) -> tuple[str, Path, Path]:
        """Resolve canonical object and metadata paths contained within root_dir."""
        clean_key = self._validate_key(key)
        obj_path = (self._objects_dir / clean_key).resolve()
        meta_path = (self._meta_dir / f"{clean_key}.json").resolve()
        if not obj_path.is_relative_to(self._objects_dir) or not meta_path.is_relative_to(
            self._meta_dir
        ):
            raise RawTTSError(
                ErrorCode.BLOB_SIGNATURE_INVALID,
                "Path traversal outside blob root rejected",
                outcome=OutcomeClass.FAILED,
            )
        return clean_key, obj_path, meta_path

    def _atomic_write_bytes(self, target: Path, payload: bytes) -> None:
        """Write bytes atomically via staging file on the same filesystem."""
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = self._staging_dir / f".tmp.{secrets.token_hex(12)}"
        try:
            with open(tmp_path, "wb") as handle:
                handle.write(payload)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp_path, target)
        except OSError as exc:
            if tmp_path.exists():
                tmp_path.unlink(missing_ok=True)
            raise RawTTSError(
                ErrorCode.STORAGE_IO_ERROR,
                f"Failed to persist blob atomically: {exc}",
            ) from exc

    async def put_blob(
        self,
        key: str,
        data: bytes,
        *,
        content_type: str = "application/octet-stream",
        expected_sha256: str | None = None,
    ) -> BlobMetadata:
        """Persist blob atomically and verify SHA-256 if expected_sha256 is provided."""
        clean_key, obj_path, meta_path = self._resolve_object_path(key)
        digest = hashlib.sha256(data).hexdigest()
        if expected_sha256 is not None and not hmac.compare_digest(
            digest.lower(), expected_sha256.lower()
        ):
            raise RawTTSError(
                ErrorCode.STORAGE_IO_ERROR,
                "SHA-256 checksum mismatch on blob write",
                details={"expected": expected_sha256, "actual": digest},
            )
        meta = BlobMetadata(
            key=clean_key,
            sha256=digest,
            size_bytes=len(data),
            content_type=content_type,
        )
        self._atomic_write_bytes(obj_path, data)
        meta_bytes = json.dumps(
            {
                "key": meta.key,
                "sha256": meta.sha256,
                "size_bytes": meta.size_bytes,
                "content_type": meta.content_type,
            },
            separators=(",", ":"),
        ).encode("utf-8")
        self._atomic_write_bytes(meta_path, meta_bytes)
        return meta

    async def head_blob(self, key: str) -> BlobMetadata | None:
        """Return metadata for a stored blob if present."""
        clean_key, obj_path, meta_path = self._resolve_object_path(key)
        if not obj_path.is_file():
            return None
        if meta_path.is_file():
            raw = json.loads(meta_path.read_text(encoding="utf-8"))
            return BlobMetadata(
                key=clean_key,
                sha256=raw["sha256"],
                size_bytes=int(raw["size_bytes"]),
                content_type=raw.get("content_type", "application/octet-stream"),
            )
        stat = obj_path.stat()
        digest = hashlib.sha256(obj_path.read_bytes()).hexdigest()
        return BlobMetadata(
            key=clean_key,
            sha256=digest,
            size_bytes=stat.st_size,
            content_type="application/octet-stream",
        )

    async def get_blob(self, key: str) -> tuple[bytes, BlobMetadata]:
        """Read blob bytes and verify SHA-256 integrity against stored metadata."""
        clean_key, obj_path, meta_path = self._resolve_object_path(key)
        if not obj_path.is_file():
            raise RawTTSError(
                ErrorCode.STORAGE_IO_ERROR,
                f"Blob not found: {clean_key}",
                http_status=404,
            )
        try:
            data = obj_path.read_bytes()
        except OSError as exc:
            raise RawTTSError(
                ErrorCode.STORAGE_IO_ERROR,
                f"Failed to read blob {clean_key}: {exc}",
            ) from exc

        actual_digest = hashlib.sha256(data).hexdigest()
        content_type = "application/octet-stream"
        if meta_path.is_file():
            raw = json.loads(meta_path.read_text(encoding="utf-8"))
            expected_digest = raw.get("sha256", "")
            content_type = raw.get("content_type", content_type)
            if expected_digest and not hmac.compare_digest(actual_digest, expected_digest):
                raise RawTTSError(
                    ErrorCode.STORAGE_IO_ERROR,
                    f"Blob checksum mismatch on read for {clean_key}",
                    details={"expected": expected_digest, "actual": actual_digest},
                )
        return data, BlobMetadata(
            key=clean_key,
            sha256=actual_digest,
            size_bytes=len(data),
            content_type=content_type,
        )

    async def delete_blob(self, key: str) -> bool:
        """Delete a blob and its metadata sidecar if present."""
        _, obj_path, meta_path = self._resolve_object_path(key)
        existed = obj_path.is_file()
        obj_path.unlink(missing_ok=True)
        meta_path.unlink(missing_ok=True)
        return existed

    async def list_prefix(self, prefix: str = "") -> BlobOutcome:
        """List stored blobs matching prefix, returning empty outcome if 0 found."""
        clean_prefix = self._validate_key(prefix) if prefix else ""
        items: list[BlobMetadata] = []
        for path in sorted(self._objects_dir.rglob("*")):
            if not path.is_file():
                continue
            rel = path.relative_to(self._objects_dir).as_posix()
            if clean_prefix and not rel.startswith(clean_prefix):
                continue
            meta = await self.head_blob(rel)
            if meta is not None:
                items.append(meta)
        outcome = OutcomeClass.OK if items else OutcomeClass.EMPTY
        return BlobOutcome(outcome=outcome, items=items)

    def sign_url(self, key: str, ttl_seconds: int = 900) -> str:
        """Mint an HMAC-SHA256 expiring download URL for a validated blob key."""
        if ttl_seconds <= 0:
            raise ValueError("ttl_seconds must be positive")
        clean_key, _, _ = self._resolve_object_path(key)
        exp = int(time.time()) + ttl_seconds
        payload = json.dumps({"k": clean_key, "e": exp}, separators=(",", ":")).encode("utf-8")
        payload_b64 = base64.urlsafe_b64encode(payload).decode("ascii").rstrip("=")
        sig = hmac.new(self._secret, payload_b64.encode("ascii"), hashlib.sha256).hexdigest()
        path = f"{self._url_prefix}/{payload_b64}.{sig}"
        if self._public_base_url:
            return f"{self._public_base_url}{path}"
        return path

    def verify_token(self, token: str) -> str:
        """Verify HMAC signature, expiry, and path containment; return canonical key."""
        if not token or "." not in token:
            raise RawTTSError(
                ErrorCode.BLOB_SIGNATURE_INVALID,
                "Malformed blob download token",
            )
        parts = token.split(".")
        if len(parts) != 2 or not parts[0] or not parts[1]:
            raise RawTTSError(
                ErrorCode.BLOB_SIGNATURE_INVALID,
                "Malformed blob download token",
            )
        payload_b64, sig_hex = parts
        expected_sig = hmac.new(
            self._secret, payload_b64.encode("ascii"), hashlib.sha256
        ).hexdigest()
        if not hmac.compare_digest(expected_sig, sig_hex):
            raise RawTTSError(
                ErrorCode.BLOB_SIGNATURE_INVALID,
                "Invalid blob download signature",
            )
        padded = payload_b64 + "=" * (-len(payload_b64) % 4)
        try:
            decoded = base64.urlsafe_b64decode(padded.encode("ascii"))
            data = json.loads(decoded.decode("utf-8"))
        except Exception as exc:
            raise RawTTSError(
                ErrorCode.BLOB_SIGNATURE_INVALID,
                "Corrupt blob token payload",
            ) from exc

        key = data.get("k")
        exp = data.get("e")
        if not isinstance(key, str) or not isinstance(exp, int):
            raise RawTTSError(
                ErrorCode.BLOB_SIGNATURE_INVALID,
                "Invalid blob token claims",
            )
        if time.time() > exp:
            raise RawTTSError(
                ErrorCode.BLOB_SIGNATURE_INVALID,
                "Blob download signature expired",
            )
        clean_key, _, _ = self._resolve_object_path(key)
        return clean_key
