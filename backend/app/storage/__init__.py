"""Storage abstraction layer (A3) for RawTTS."""

from app.storage.blob_store import BlobMetadata, BlobOutcome, BlobStore, LocalBlobStore, S3BlobStoreConfig
from app.storage.factory import StorageBundle, StorageConfig, create_storage_bundle
from app.storage.repository import (
    JobRepository,
    SQLiteJobRepository,
    SQLiteVoiceRepository,
    VoiceRepository,
)
from app.storage.singing_repo import SingingRepository, SQLiteSingingRepository

__all__ = [
    "BlobMetadata",
    "BlobOutcome",
    "BlobStore",
    "JobRepository",
    "LocalBlobStore",
    "S3BlobStoreConfig",
    "SingingRepository",
    "SQLiteJobRepository",
    "SQLiteSingingRepository",
    "SQLiteVoiceRepository",
    "StorageBundle",
    "StorageConfig",
    "VoiceRepository",
    "create_storage_bundle",
]
