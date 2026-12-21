"""Storage abstraction layer (A3) for RawTTS."""

from app.storage.blob_store import BlobMetadata, BlobOutcome, BlobStore, LocalBlobStore, S3BlobStoreConfig
from app.storage.factory import StorageBundle, StorageConfig, create_storage_bundle
from app.storage.repository import (
    JobRepository,
    SQLiteJobRepository,
    SQLiteVoiceRepository,
    VoiceRepository,
)
from app.storage.meeting_repo import MeetingRepository, SQLiteMeetingRepository
from app.storage.singing_repo import SingingRepository, SQLiteSingingRepository

__all__ = [
    "BlobMetadata",
    "BlobOutcome",
    "BlobStore",
    "JobRepository",
    "LocalBlobStore",
    "MeetingRepository",
    "S3BlobStoreConfig",
    "SingingRepository",
    "SQLiteJobRepository",
    "SQLiteMeetingRepository",
    "SQLiteSingingRepository",
    "SQLiteVoiceRepository",
    "StorageBundle",
    "StorageConfig",
    "VoiceRepository",
    "create_storage_bundle",
]
