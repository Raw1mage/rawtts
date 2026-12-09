"""Canonical domain models for RawTTS Phase 1 (data-schema.json SSOT)."""

from __future__ import annotations

from datetime import UTC, datetime
from enum import StrEnum

from pydantic import BaseModel, Field


def utc_now() -> datetime:
    """Return timezone-aware UTC timestamp."""
    return datetime.now(UTC)


class LanguageTag(StrEnum):
    """Supported voice language tags."""

    ZH_TW = "zh-TW"
    EN_US = "en-US"
    ZH_TW_EN_MIX = "zh-TW-en-mix"


class VoiceStatus(StrEnum):
    """Voice profile lifecycle states."""

    DRAFT = "DRAFT"
    PREVIEW_READY = "PREVIEW_READY"
    TRAINING = "TRAINING"
    EVALUATING = "EVALUATING"
    PUBLISHED = "PUBLISHED"
    ARCHIVED = "ARCHIVED"


class InviteStatus(StrEnum):
    """Recording invite token states."""

    ACTIVE = "ACTIVE"
    SUBMITTED = "SUBMITTED"
    EXPIRED = "EXPIRED"
    REVOKED = "REVOKED"


class JobKind(StrEnum):
    """Synthesis / training job kinds."""

    SINGLE = "single"
    DECK_BATCH = "deck_batch"
    LORA_TRAIN = "lora_train"


class ProviderName(StrEnum):
    """Pluggable GPU satellite provider identifiers."""

    MOCK = "mock"
    HTTP_WORKER = "http-worker"
    DG_INFRA_BATCH = "dginfra-batch"
    VGPUMCP_SLOT = "vgpumcp-slot"


class JobStatus(StrEnum):
    """Job execution states aligned with outcome codomain."""

    QUEUED = "queued"
    RUNNING = "running"
    OK = "ok"
    FAILED = "failed"
    NOT_RUN = "not-run"
    EMPTY = "empty"
    INDETERMINATE = "indeterminate"


class AudioMetrics(BaseModel):
    """Measured acoustic metrics for a reference clip."""

    duration_sec: float = Field(ge=0.0)
    sample_rate: int = Field(ge=8000)
    snr_db: float
    lufs: float
    peak_dbfs: float


class VoiceProfile(BaseModel):
    """Multi-tenant voice profile with Phase 2 LoRA and Phase 3 singing slots."""

    voice_id: str = Field(pattern=r"^voice_[a-z0-9_-]{3,48}$")
    tenant_id: str = Field(min_length=1)
    display_name: str = Field(min_length=1, max_length=80)
    language_tags: list[LanguageTag] = Field(min_length=1)
    style_tags: list[str] = Field(default_factory=list)
    status: VoiceStatus = VoiceStatus.DRAFT
    release_version: int = Field(default=0, ge=0)
    ref_audio_key: str | None = None
    ref_transcript: str | None = None
    consent_audio_key: str | None = None
    consent_verified_at: datetime | None = None
    audio_metrics: AudioMetrics | None = None
    default_speed: float = Field(default=1.0, ge=0.5, le=2.0)
    pronunciation_dict: dict[str, str] = Field(default_factory=dict)
    phase2_lora_artifact_key: str | None = None
    phase2_training_job_id: str | None = None
    phase3_singing_artifact_key: str | None = None
    created_at: datetime = Field(default_factory=utc_now)
    updated_at: datetime = Field(default_factory=utc_now)


class VoiceSample(BaseModel):
    """Individual recorded prompt/style reference sample for a voice."""

    sample_id: str = Field(min_length=1)
    tenant_id: str = Field(min_length=1)
    voice_id: str = Field(pattern=r"^voice_[a-z0-9_-]{3,48}$")
    prompt_id: str = Field(min_length=1, max_length=64)
    style_tag: str = Field(min_length=1, max_length=64)
    title: str = Field(min_length=1, max_length=120)
    transcript: str = Field(min_length=1, max_length=4000)
    audio_key: str = Field(min_length=1)
    sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    duration_sec: float = Field(ge=0.0)
    sample_rate: int = Field(ge=8000)
    snr_db: float
    lufs: float
    peak_dbfs: float
    is_primary: bool = False
    created_at: datetime = Field(default_factory=utc_now)


class RecordingInvite(BaseModel):
    """Time-limited no-login recording invite record."""

    invite_id: str = Field(min_length=1)
    voice_id: str = Field(pattern=r"^voice_[a-z0-9_-]{3,48}$")
    token_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    consent_phrase: str = Field(min_length=1)
    consent_code: str = Field(pattern=r"^[0-9]{4,6}$")
    prompt_script: list[str] = Field(min_length=1)
    expires_at: datetime
    used_at: datetime | None = None
    status: InviteStatus = InviteStatus.ACTIVE


class SynthesisJobItem(BaseModel):
    """Single synthesized audio item within a job."""

    item_id: str = Field(min_length=1)
    audio_url: str = Field(min_length=1)
    srt_url: str | None = None
    duration_sec: float = Field(ge=0.0)
    sample_rate: int = Field(ge=8000)
    sha256: str = Field(pattern=r"^[a-f0-9]{64}$")


class SynthesisJob(BaseModel):
    """Synthesis or training job tracking monotonic progress_seq."""

    job_id: str = Field(min_length=1)
    tenant_id: str = Field(min_length=1)
    voice_id: str = Field(pattern=r"^voice_[a-z0-9_-]{3,48}$")
    kind: JobKind
    provider: ProviderName
    status: JobStatus = JobStatus.QUEUED
    progress_seq: int = Field(default=0, ge=0)
    completed_items: int = Field(default=0, ge=0)
    total_items: int = Field(default=0, ge=0)
    archive_url: str | None = None
    items: list[SynthesisJobItem] = Field(default_factory=list)
    error_code: str | None = None
    error_message: str | None = None
    created_at: datetime = Field(default_factory=utc_now)
    updated_at: datetime = Field(default_factory=utc_now)
