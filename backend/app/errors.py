"""Typed outcome codomain and error catalogue for RawTTS (errors.md SSOT)."""

from __future__ import annotations

from enum import StrEnum
from typing import Any


class OutcomeClass(StrEnum):
    """Canonical outcome codomain classes across all RawTTS modules."""

    OK = "ok"
    FAILED = "failed"
    NOT_RUN = "not-run"
    EMPTY = "empty"
    INDETERMINATE = "indeterminate"


class ErrorCode(StrEnum):
    """Typed error codes mapped to HTTP/MCP surfaces."""

    AUTH_UNAUTHORIZED = "AUTH_UNAUTHORIZED"
    INVITE_NOT_FOUND = "INVITE_NOT_FOUND"
    INVITE_EXPIRED = "INVITE_EXPIRED"
    AUDIO_FORMAT_UNSUPPORTED = "AUDIO_FORMAT_UNSUPPORTED"
    AUDIO_TOO_SHORT = "AUDIO_TOO_SHORT"
    AUDIO_CLIPPED = "AUDIO_CLIPPED"
    AUDIO_LOW_SNR = "AUDIO_LOW_SNR"
    CONSENT_MISSING = "CONSENT_MISSING"
    VOICE_NOT_PUBLISHED = "VOICE_NOT_PUBLISHED"
    BLOB_SIGNATURE_INVALID = "BLOB_SIGNATURE_INVALID"
    PROVIDER_UNAVAILABLE = "PROVIDER_UNAVAILABLE"
    PROVIDER_BACKEND_UNSUPPORTED = "PROVIDER_BACKEND_UNSUPPORTED"
    PROVIDER_TIMEOUT_INDETERMINATE = "PROVIDER_TIMEOUT_INDETERMINATE"
    QUOTA_EXCEEDED = "QUOTA_EXCEEDED"
    # Storage & repository operational errors
    VOICE_NOT_FOUND = "VOICE_NOT_FOUND"
    VOICE_ALREADY_EXISTS = "VOICE_ALREADY_EXISTS"
    JOB_NOT_FOUND = "JOB_NOT_FOUND"
    STORAGE_BACKEND_UNSUPPORTED = "STORAGE_BACKEND_UNSUPPORTED"
    STORAGE_IO_ERROR = "STORAGE_IO_ERROR"


_DEFAULT_HTTP_STATUS: dict[ErrorCode, int] = {
    ErrorCode.AUTH_UNAUTHORIZED: 401,
    ErrorCode.INVITE_NOT_FOUND: 404,
    ErrorCode.INVITE_EXPIRED: 410,
    ErrorCode.AUDIO_FORMAT_UNSUPPORTED: 422,
    ErrorCode.AUDIO_TOO_SHORT: 422,
    ErrorCode.AUDIO_CLIPPED: 422,
    ErrorCode.AUDIO_LOW_SNR: 422,
    ErrorCode.CONSENT_MISSING: 409,
    ErrorCode.VOICE_NOT_PUBLISHED: 409,
    ErrorCode.BLOB_SIGNATURE_INVALID: 403,
    ErrorCode.PROVIDER_UNAVAILABLE: 503,
    ErrorCode.PROVIDER_BACKEND_UNSUPPORTED: 501,
    ErrorCode.PROVIDER_TIMEOUT_INDETERMINATE: 504,
    ErrorCode.QUOTA_EXCEEDED: 429,
    ErrorCode.VOICE_NOT_FOUND: 404,
    ErrorCode.VOICE_ALREADY_EXISTS: 409,
    ErrorCode.JOB_NOT_FOUND: 404,
    ErrorCode.STORAGE_BACKEND_UNSUPPORTED: 501,
    ErrorCode.STORAGE_IO_ERROR: 500,
}


class RawTTSError(Exception):
    """Base typed domain error carrying error_code, outcome, and HTTP status."""

    def __init__(
        self,
        code: ErrorCode,
        message: str,
        *,
        http_status: int | None = None,
        outcome: OutcomeClass = OutcomeClass.FAILED,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.http_status = http_status if http_status is not None else _DEFAULT_HTTP_STATUS[code]
        self.outcome = outcome
        self.details = details or {}

    def to_dict(self) -> dict[str, Any]:
        """Serialize error into a structured envelope."""
        payload: dict[str, Any] = {
            "outcome": self.outcome.value,
            "error_code": self.code.value,
            "error_message": self.message,
        }
        if self.details:
            payload["details"] = self.details
        return payload
