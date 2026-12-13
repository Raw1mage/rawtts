"""CheckpointRegistryService for immutable LoRA checkpoint storage & activation (A4)."""

from __future__ import annotations

import hashlib
import json

from app.errors import ErrorCode, OutcomeClass, RawTTSError
from app.models import VoiceCheckpoint, VoiceProfile, utc_now
from app.storage.blob_store import BlobStore
from app.storage.repository import VoiceRepository
from app.storage.training_repo import TrainingRepository
from app.training.providers.router import TrainingArtifact


class CheckpointRegistryService:
    """Validates artifact SHA-256, persists to BlobStore, and manages active LoRA pointer (A4)."""

    def __init__(
        self,
        voice_repo: VoiceRepository,
        training_repo: TrainingRepository,
        blob_store: BlobStore,
    ) -> None:
        self._voices = voice_repo
        self._training = training_repo
        self._blobs = blob_store

    async def register_checkpoint(
        self,
        *,
        tenant_id: str,
        voice_id: str,
        job_id: str,
        snapshot_id: str,
        artifact: TrainingArtifact,
        auto_activate: bool = True,
    ) -> VoiceCheckpoint:
        """Verify SHA-256, persist checkpoint blobs, save DB record, and optionally activate."""
        if not artifact.artifact_bytes:
            raise RawTTSError(
                ErrorCode.CHECKPOINT_CORRUPT,
                f"Checkpoint artifact {artifact.checkpoint_id} is empty",
                outcome=OutcomeClass.FAILED,
            )

        actual_sha = hashlib.sha256(artifact.artifact_bytes).hexdigest()
        if actual_sha != artifact.artifact_sha256.lower():
            raise RawTTSError(
                ErrorCode.CHECKPOINT_CORRUPT,
                f"Checkpoint SHA-256 verification failed for {artifact.checkpoint_id}: "
                f"expected {artifact.artifact_sha256}, got {actual_sha}",
                outcome=OutcomeClass.FAILED,
            )

        base_prefix = f"voices/{voice_id}/checkpoints/{artifact.checkpoint_id}"
        artifact_key = f"{base_prefix}/{artifact.filename}"
        await self._blobs.put_blob(
            artifact_key,
            artifact.artifact_bytes,
            content_type=artifact.content_type,
            expected_sha256=actual_sha,
        )

        config_payload = {
            "checkpoint_id": artifact.checkpoint_id,
            "voice_id": voice_id,
            "snapshot_id": snapshot_id,
            "engine": artifact.engine,
            "base_model_id": artifact.base_model_id,
            "lora_r": artifact.metrics.lora_r,
            "lora_alpha": artifact.metrics.lora_alpha,
            "artifact_key": artifact_key,
            "artifact_sha256": actual_sha,
        }
        await self._blobs.put_blob(
            f"{base_prefix}/lora_config.json",
            json.dumps(config_payload, ensure_ascii=False, indent=2).encode("utf-8"),
            content_type="application/json",
        )
        await self._blobs.put_blob(
            f"{base_prefix}/train_metrics.json",
            artifact.metrics.model_dump_json(indent=2).encode("utf-8"),
            content_type="application/json",
        )

        checkpoint = VoiceCheckpoint(
            checkpoint_id=artifact.checkpoint_id,
            tenant_id=tenant_id,
            voice_id=voice_id,
            job_id=job_id,
            snapshot_id=snapshot_id,
            engine=artifact.engine,
            base_model_id=artifact.base_model_id,
            artifact_key=artifact_key,
            artifact_sha256=actual_sha,
            artifact_size_bytes=len(artifact.artifact_bytes),
            metrics=artifact.metrics,
            is_active=False,
            created_at=utc_now(),
        )
        await self._training.create_checkpoint(checkpoint)

        if auto_activate:
            checkpoint = await self._training.activate_checkpoint(
                tenant_id, voice_id, checkpoint.checkpoint_id
            )
        return checkpoint

    async def list_checkpoints(
        self, tenant_id: str, voice_id: str
    ) -> tuple[list[VoiceCheckpoint], str | None, OutcomeClass]:
        """Return all checkpoints, active_checkpoint_id, and explicit ok/empty outcome."""
        voice = await self._voices.get_voice(voice_id, tenant_id=tenant_id)
        if voice is None:
            raise RawTTSError(
                ErrorCode.VOICE_NOT_FOUND,
                f"Voice not found: {voice_id}",
                outcome=OutcomeClass.NOT_RUN,
            )
        checkpoints = await self._training.list_checkpoints(tenant_id, voice_id)
        if not checkpoints:
            return [], None, OutcomeClass.EMPTY
        active_id = next((c.checkpoint_id for c in checkpoints if c.is_active), None)
        return checkpoints, active_id, OutcomeClass.OK

    async def get_checkpoint(
        self, tenant_id: str, voice_id: str, checkpoint_id: str
    ) -> VoiceCheckpoint:
        """Fetch a single checkpoint scoped to tenant and voice or fail with 404 not-run."""
        ckpt = await self._training.get_checkpoint(tenant_id, voice_id, checkpoint_id)
        if ckpt is None:
            raise RawTTSError(
                ErrorCode.CHECKPOINT_NOT_FOUND,
                f"Checkpoint not found: {checkpoint_id}",
                outcome=OutcomeClass.NOT_RUN,
            )
        return ckpt

    async def activate_checkpoint(
        self, tenant_id: str, voice_id: str, checkpoint_id: str
    ) -> tuple[VoiceCheckpoint, VoiceProfile]:
        """Atomically promote a checkpoint to active and sync VoiceProfile.phase2_lora_artifact_key."""
        voice = await self._voices.get_voice(voice_id, tenant_id=tenant_id)
        if voice is None:
            raise RawTTSError(
                ErrorCode.VOICE_NOT_FOUND,
                f"Voice not found: {voice_id}",
                outcome=OutcomeClass.NOT_RUN,
            )
        activated = await self._training.activate_checkpoint(tenant_id, voice_id, checkpoint_id)
        updated_voice = await self._voices.get_voice(voice_id, tenant_id=tenant_id)
        assert updated_voice is not None
        return activated, updated_voice

    async def delete_checkpoint(
        self, tenant_id: str, voice_id: str, checkpoint_id: str
    ) -> None:
        """Delete a checkpoint record, clear active voice pointer if needed, and remove blobs."""
        existing = await self.get_checkpoint(tenant_id, voice_id, checkpoint_id)
        deleted = await self._training.delete_checkpoint(tenant_id, voice_id, checkpoint_id)
        if not deleted:
            raise RawTTSError(
                ErrorCode.CHECKPOINT_NOT_FOUND,
                f"Checkpoint not found: {checkpoint_id}",
                outcome=OutcomeClass.NOT_RUN,
            )
        base_prefix = f"voices/{voice_id}/checkpoints/{checkpoint_id}"
        for blob_key in (
            existing.artifact_key,
            f"{base_prefix}/lora_config.json",
            f"{base_prefix}/train_metrics.json",
        ):
            try:
                await self._blobs.delete_blob(blob_key)
            except RawTTSError:
                pass
