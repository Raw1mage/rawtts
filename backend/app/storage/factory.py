"""Config-driven storage bundle factory (A3 facade)."""

from __future__ import annotations

import os
import secrets
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from app.errors import ErrorCode, OutcomeClass, RawTTSError
from app.storage.blob_store import BlobStore, LocalBlobStore, S3BlobStoreConfig
from app.storage.repository import (
    JobRepository,
    SQLiteConnectionManager,
    SQLiteJobRepository,
    SQLiteVoiceRepository,
    VoiceRepository,
)
from app.storage.meeting_repo import MeetingRepository, SQLiteMeetingRepository
from app.storage.singing_repo import SingingRepository, SQLiteSingingRepository
from app.storage.training_repo import SQLiteTrainingRepository, TrainingRepository


@dataclass(frozen=True, slots=True)
class PostgresConfig:
    """Configuration hook for future PostgreSQL repository backend."""

    dsn: str
    pool_min_size: int = 1
    pool_max_size: int = 10


@dataclass(frozen=True, slots=True)
class StorageConfig:
    """Environment-driven storage configuration with SQLite + LocalFS defaults."""

    data_dir: Path
    db_backend: str = "sqlite"
    sqlite_path: Path | None = None
    postgres: PostgresConfig | None = None
    blob_backend: str = "local"
    signing_secret: str = ""
    blob_url_prefix: str = "/blobs"
    public_base_url: str = ""
    s3: S3BlobStoreConfig | None = None

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> StorageConfig:
        """Load storage configuration from environment variables without hardcoded secrets."""
        source = env if env is not None else os.environ
        data_dir = Path(source.get("RAWTTS_DATA_DIR", "data"))
        db_url = source.get("RAWTTS_DB_URL", "").strip()
        explicit_db = source.get("RAWTTS_DB_BACKEND", "").strip().lower()

        if explicit_db:
            db_backend = explicit_db
        elif db_url.startswith(("postgres://", "postgresql://")):
            db_backend = "postgres"
        else:
            db_backend = "sqlite"

        postgres_cfg: PostgresConfig | None = None
        if db_backend == "postgres" or db_url.startswith(("postgres://", "postgresql://")):
            postgres_cfg = PostgresConfig(dsn=db_url)

        sqlite_path = Path(
            source.get("RAWTTS_SQLITE_PATH", str(data_dir / "rawtts.sqlite"))
        )
        if db_url.startswith("sqlite:///"):
            sqlite_path = Path(db_url.removeprefix("sqlite:///"))

        blob_backend = source.get("RAWTTS_BLOB_BACKEND", "local").strip().lower() or "local"
        s3_endpoint = source.get("RAWTTS_S3_ENDPOINT", "").strip()
        s3_bucket = source.get("RAWTTS_S3_BUCKET", "").strip()
        s3_cfg: S3BlobStoreConfig | None = None
        if blob_backend == "s3" or (s3_endpoint and s3_bucket):
            s3_cfg = S3BlobStoreConfig(
                endpoint_url=s3_endpoint,
                bucket=s3_bucket,
                region=source.get("RAWTTS_S3_REGION", "auto").strip() or "auto",
                access_key_id=source.get("RAWTTS_S3_ACCESS_KEY_ID"),
                secret_access_key=source.get("RAWTTS_S3_SECRET_ACCESS_KEY"),
                prefix=source.get("RAWTTS_S3_PREFIX", "rawtts/").strip() or "rawtts/",
            )

        signing_secret = (
            source.get("RAWTTS_SIGNING_SECRET") or source.get("RAWTTS_BLOB_SECRET") or ""
        ).strip()
        if not signing_secret:
            signing_secret = secrets.token_hex(32)

        blob_url_prefix = source.get("RAWTTS_BLOB_URL_PREFIX", "/blobs").strip() or "/blobs"
        public_base_url = source.get("RAWTTS_PUBLIC_BASE_URL", "").strip().rstrip("/")

        return cls(
            data_dir=data_dir,
            db_backend=db_backend,
            sqlite_path=sqlite_path,
            postgres=postgres_cfg,
            blob_backend=blob_backend,
            signing_secret=signing_secret,
            blob_url_prefix=blob_url_prefix,
            public_base_url=public_base_url,
            s3=s3_cfg,
        )


@dataclass(frozen=True, slots=True)
class StorageBundle:
    """Initialized repository and blob store bundle."""

    config: StorageConfig
    voice_repo: VoiceRepository
    job_repo: JobRepository
    blob_store: BlobStore
    training_repo: TrainingRepository
    singing_repo: SingingRepository
    meeting_repo: MeetingRepository


def create_storage_bundle(config: StorageConfig | None = None) -> StorageBundle:
    """Construct storage repositories and blob store from config, failing loud on unsupported backends."""
    cfg = config if config is not None else StorageConfig.from_env()

    if cfg.db_backend == "postgres":
        raise RawTTSError(
            ErrorCode.STORAGE_BACKEND_UNSUPPORTED,
            "PostgreSQL repository backend is a Phase 1 config hook and is not implemented yet; "
            "set RAWTTS_DB_BACKEND=sqlite",
            outcome=OutcomeClass.FAILED,
        )
    if cfg.db_backend != "sqlite":
        raise RawTTSError(
            ErrorCode.STORAGE_BACKEND_UNSUPPORTED,
            f"Unsupported database backend: {cfg.db_backend}",
            outcome=OutcomeClass.FAILED,
        )

    if cfg.blob_backend == "s3":
        if cfg.s3 is None or not cfg.s3.endpoint_url or not cfg.s3.bucket:
            raise RawTTSError(
                ErrorCode.STORAGE_BACKEND_UNSUPPORTED,
                "S3/R2/ModaOne S3 blob backend requires endpoint_url and bucket configuration",
                outcome=OutcomeClass.FAILED,
            )
        raise RawTTSError(
            ErrorCode.STORAGE_BACKEND_UNSUPPORTED,
            "S3/R2/ModaOne S3 blob backend is a Phase 1 config hook and is not implemented yet; "
            "set RAWTTS_BLOB_BACKEND=local",
            outcome=OutcomeClass.FAILED,
        )
    if cfg.blob_backend != "local":
        raise RawTTSError(
            ErrorCode.STORAGE_BACKEND_UNSUPPORTED,
            f"Unsupported blob backend: {cfg.blob_backend}",
            outcome=OutcomeClass.FAILED,
        )

    sqlite_path = cfg.sqlite_path or (cfg.data_dir / "rawtts.sqlite")
    db_manager = SQLiteConnectionManager(sqlite_path)
    voice_repo = SQLiteVoiceRepository(db_manager)
    job_repo = SQLiteJobRepository(db_manager)
    training_repo = SQLiteTrainingRepository(db_manager)
    singing_repo = SQLiteSingingRepository(db_manager)
    meeting_repo = SQLiteMeetingRepository(db_manager)
    blob_store = LocalBlobStore(
        root_dir=cfg.data_dir / "blobs",
        signing_secret=cfg.signing_secret,
        url_prefix=cfg.blob_url_prefix,
        public_base_url=cfg.public_base_url,
    )

    return StorageBundle(
        config=cfg,
        voice_repo=voice_repo,
        job_repo=job_repo,
        blob_store=blob_store,
        training_repo=training_repo,
        singing_repo=singing_repo,
        meeting_repo=meeting_repo,
    )
