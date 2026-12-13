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
    """Synthesis / corpus / training / singing job kinds."""

    SINGLE = "single"
    DECK_BATCH = "deck_batch"
    CORPUS_PREP = "corpus_prep"
    LORA_TRAIN = "lora_train"
    SINGING_COVER = "SINGING_COVER"
    SONG_GENERATE = "SONG_GENERATE"


class SampleReviewStatus(StrEnum):
    """Curation review status for voice samples and long-audio slices."""

    AUTO_APPROVED = "auto_approved"
    NEEDS_REVIEW = "needs_review"
    APPROVED = "approved"
    REJECTED = "rejected"


class CorpusSnapshotStatus(StrEnum):
    """Lifecycle status for immutable corpus snapshots."""

    READY = "READY"
    ARCHIVED = "ARCHIVED"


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
    transcript: str = Field(default="", max_length=4000)
    audio_key: str = Field(min_length=1)
    sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    duration_sec: float = Field(ge=0.0)
    sample_rate: int = Field(ge=8000)
    snr_db: float
    lufs: float
    peak_dbfs: float
    is_primary: bool = False
    source_import_id: str | None = None
    review_status: SampleReviewStatus = SampleReviewStatus.APPROVED
    asr_confidence: float | None = Field(default=None, ge=0.0, le=1.0)
    start_ms: int | None = Field(default=None, ge=0)
    end_ms: int | None = Field(default=None, ge=0)
    speaker_label: str | None = Field(default=None, max_length=64)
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


class LongAudioImport(BaseModel):
    """Long-audio (5-60 min) upload and corpus preparation tracking record."""

    import_id: str = Field(pattern=r"^imp_[a-z0-9]{8,32}$")
    tenant_id: str = Field(min_length=1)
    voice_id: str = Field(pattern=r"^voice_[a-z0-9_-]{3,48}$")
    job_id: str = Field(min_length=1)
    filename: str = Field(min_length=1, max_length=255)
    mime_type: str = Field(min_length=1)
    raw_blob_key: str = Field(min_length=1)
    master_wav_key: str | None = None
    duration_sec: float | None = Field(default=None, ge=0.0, le=3600.0)
    total_clips: int = Field(default=0, ge=0)
    approved_clips: int = Field(default=0, ge=0)
    rejected_clips: int = Field(default=0, ge=0)
    status: JobStatus = JobStatus.QUEUED
    corpus_type: str = Field(default="speech", pattern=r"^(speech|singing)$")
    error_code: str | None = None
    error_message: str | None = None
    created_at: datetime = Field(default_factory=utc_now)
    updated_at: datetime = Field(default_factory=utc_now)


class CorpusSnapshotExporters(BaseModel):
    """Engine-specific manifest blob keys generated from a frozen corpus snapshot."""

    voxcpm_train_jsonl: str = Field(min_length=1)
    voxcpm_val_jsonl: str | None = None
    cosyvoice_kaldi_prefix: str = Field(min_length=1)
    gptsovits_list: str = Field(min_length=1)


class CorpusSnapshot(BaseModel):
    """Immutable versioned rawtts-corpus-v1 training snapshot."""

    snapshot_id: str = Field(pattern=r"^snap_[a-z0-9]{8,32}$")
    tenant_id: str = Field(min_length=1)
    voice_id: str = Field(pattern=r"^voice_[a-z0-9_-]{3,48}$")
    schema_version: str = Field(default="rawtts-corpus-v1")
    clip_count: int = Field(ge=1)
    total_duration_sec: float = Field(gt=0.0)
    manifest_blob_key: str = Field(min_length=1)
    manifest_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    exporters: CorpusSnapshotExporters
    status: CorpusSnapshotStatus = CorpusSnapshotStatus.READY
    corpus_type: str = Field(default="speech", pattern=r"^(speech|singing)$")
    created_at: datetime = Field(default_factory=utc_now)


class VoiceCheckpointMetrics(BaseModel):
    """Training convergence and VRAM metrics for a VoiceCheckpoint."""

    final_loss: float | None = None
    val_loss: float | None = None
    steps: int = Field(ge=1)
    lora_r: int = Field(default=32, ge=4)
    lora_alpha: int = Field(default=32, ge=4)
    train_duration_sec: float = Field(default=0.0, ge=0.0)
    vram_peak_mb: int | None = Field(default=None, ge=0)


class VoiceCheckpoint(BaseModel):
    """Versioned LoRA adapter checkpoint registered in BlobStore and DB."""

    checkpoint_id: str = Field(pattern=r"^ckpt_[a-z0-9]{8,32}$")
    tenant_id: str = Field(min_length=1)
    voice_id: str = Field(pattern=r"^voice_[a-z0-9_-]{3,48}$")
    job_id: str = Field(min_length=1)
    snapshot_id: str = Field(pattern=r"^snap_[a-z0-9]{8,32}$")
    engine: str = Field(pattern=r"^(voxcpm2|voxcpm1\.5|rvc-v2)$")
    base_model_id: str = Field(min_length=1)
    artifact_key: str = Field(min_length=1)
    artifact_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    artifact_size_bytes: int = Field(ge=1)
    metrics: VoiceCheckpointMetrics
    is_active: bool = False
    created_at: datetime = Field(default_factory=utc_now)


class SingingJob(BaseModel):
    """Phase 3A/3B custom-voice singing cover or original song generation job."""

    singing_job_id: str = Field(pattern=r"^sjob_[a-z0-9]{8,32}$")
    job_id: str = Field(min_length=1)
    tenant_id: str = Field(min_length=1)
    voice_id: str = Field(pattern=r"^voice_[a-z0-9_-]{3,48}$")
    kind: JobKind
    mode: str = Field(pattern=r"^(cover|voice_cloned|base_only)$")
    provider: ProviderName
    engine_chain: list[str] = Field(default_factory=list)
    stage: str = Field(
        default="queued",
        pattern=r"^(queued|composing|separating|aligning|converting|mixing|settled)$",
    )
    status: JobStatus = JobStatus.QUEUED
    progress_seq: int = Field(default=0, ge=0)
    pitch_shift_applied: int | None = Field(default=None, ge=-12, le=12)
    lyrics: str | None = None
    style_prompt: str | None = None
    params_json: dict[str, object] = Field(default_factory=dict)
    error_code: str | None = None
    error_message: str | None = None
    created_at: datetime = Field(default_factory=utc_now)
    updated_at: datetime = Field(default_factory=utc_now)


class SingingArtifact(BaseModel):
    """Immutable audio stem or mastered mix persisted in BlobStore for a SingingJob."""

    artifact_id: str = Field(pattern=r"^sart_[a-z0-9]{8,32}$")
    singing_job_id: str = Field(pattern=r"^sjob_[a-z0-9]{8,32}$")
    tenant_id: str = Field(min_length=1)
    role: str = Field(
        pattern=r"^(source_song|base_song|raw_vocals|instrumental|converted_vocals|mix)$"
    )
    blob_key: str = Field(min_length=1)
    sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    size_bytes: int = Field(ge=1)
    sample_rate: int = Field(ge=8000)
    channels: int = Field(ge=1, le=2)
    duration_sec: float = Field(ge=0.0)
    lufs_integrated: float | None = None
    created_at: datetime = Field(default_factory=utc_now)
