"""Immutable rawtts-corpus-v1 snapshot freezer and multi-engine manifest exporters (A23)."""

from __future__ import annotations

import hashlib
import json
import os
import secrets
from dataclasses import dataclass
from typing import Any

from app.errors import ErrorCode, OutcomeClass, RawTTSError
from app.models import (
    CorpusSnapshot,
    CorpusSnapshotExporters,
    CorpusSnapshotStatus,
    SampleReviewStatus,
    VoiceSample,
    utc_now,
)
from app.storage.blob_store import BlobStore
from app.storage.repository import VoiceRepository
from app.storage.training_repo import TrainingRepository

DEFAULT_MIN_SNAPSHOT_DURATION_SEC = 60.0
VAL_SPLIT_MIN_CLIPS = 20


@dataclass(frozen=True, slots=True)
class CorpusSnapshotManifest:
    """Frozen snapshot record paired with canonical manifest payload and signed download URLs."""

    snapshot: CorpusSnapshot
    manifest: dict[str, Any]
    signed_urls: dict[str, str]


def _render_voxcpm_jsonl(samples: list[VoiceSample]) -> bytes:
    """Format clips as OpenBMB/VoxCPM JSONL ({audio, text} per line)."""
    lines = [
        json.dumps(
            {"audio": s.audio_key, "text": s.transcript.strip()},
            ensure_ascii=False,
        )
        for s in samples
    ]
    return ("\n".join(lines) + "\n").encode("utf-8")


def _render_cosyvoice_kaldi(
    voice_id: str, samples: list[VoiceSample]
) -> dict[str, bytes]:
    """Format clips as Kaldi-style CosyVoice manifests (wav.scp, text, utt2spk, spk2utt)."""
    wav_scp: list[str] = []
    text_lines: list[str] = []
    utt2spk: list[str] = []
    utt_ids: list[str] = []
    for s in samples:
        utt_id = s.sample_id
        utt_ids.append(utt_id)
        wav_scp.append(f"{utt_id} {s.audio_key}")
        text_lines.append(f"{utt_id} {s.transcript.strip()}")
        utt2spk.append(f"{utt_id} {voice_id}")
    spk2utt = f"{voice_id} {' '.join(utt_ids)}\n"
    return {
        "wav.scp": ("\n".join(wav_scp) + "\n").encode("utf-8"),
        "text": ("\n".join(text_lines) + "\n").encode("utf-8"),
        "utt2spk": ("\n".join(utt2spk) + "\n").encode("utf-8"),
        "spk2utt": spk2utt.encode("utf-8"),
    }


def _render_gptsovits_list(voice_id: str, samples: list[VoiceSample]) -> bytes:
    """Format clips as GPT-SoVITS list (path|speaker|ZH|text)."""
    lines = [
        f"{s.audio_key}|{voice_id}|ZH|{s.transcript.strip().replace('|', ' ')}"
        for s in samples
    ]
    return ("\n".join(lines) + "\n").encode("utf-8")


class CorpusSnapshotExporter:
    """Freezes approved clips into immutable rawtts-corpus-v1 snapshots + engine manifests (A23)."""

    def __init__(
        self,
        voice_repo: VoiceRepository,
        training_repo: TrainingRepository,
        blob_store: BlobStore,
        *,
        min_duration_sec: float | None = None,
    ) -> None:
        self._voices = voice_repo
        self._training = training_repo
        self._blobs = blob_store
        self._min_duration_sec = (
            min_duration_sec
            if min_duration_sec is not None
            else float(
                os.environ.get(
                    "RAWTTS_SNAPSHOT_MIN_DURATION_SEC",
                    str(DEFAULT_MIN_SNAPSHOT_DURATION_SEC),
                )
            )
        )

    def sign_snapshot_urls(
        self, snapshot: CorpusSnapshot, *, ttl_seconds: int = 3600
    ) -> dict[str, str]:
        """Mint short-lived HMAC signed URLs for all files in a frozen snapshot."""
        urls: dict[str, str] = {
            "manifest": self._blobs.sign_url(snapshot.manifest_blob_key, ttl_seconds=ttl_seconds),
            "voxcpm_train_jsonl": self._blobs.sign_url(
                snapshot.exporters.voxcpm_train_jsonl, ttl_seconds=ttl_seconds
            ),
            "cosyvoice_kaldi_wav_scp": self._blobs.sign_url(
                f"{snapshot.exporters.cosyvoice_kaldi_prefix}/wav.scp",
                ttl_seconds=ttl_seconds,
            ),
            "cosyvoice_kaldi_text": self._blobs.sign_url(
                f"{snapshot.exporters.cosyvoice_kaldi_prefix}/text",
                ttl_seconds=ttl_seconds,
            ),
            "cosyvoice_kaldi_utt2spk": self._blobs.sign_url(
                f"{snapshot.exporters.cosyvoice_kaldi_prefix}/utt2spk",
                ttl_seconds=ttl_seconds,
            ),
            "cosyvoice_kaldi_spk2utt": self._blobs.sign_url(
                f"{snapshot.exporters.cosyvoice_kaldi_prefix}/spk2utt",
                ttl_seconds=ttl_seconds,
            ),
            "gptsovits_list": self._blobs.sign_url(
                snapshot.exporters.gptsovits_list, ttl_seconds=ttl_seconds
            ),
        }
        if snapshot.exporters.voxcpm_val_jsonl:
            urls["voxcpm_val_jsonl"] = self._blobs.sign_url(
                snapshot.exporters.voxcpm_val_jsonl, ttl_seconds=ttl_seconds
            )
        return urls

    async def freeze(
        self,
        *,
        tenant_id: str,
        voice_id: str,
        include_prompt_bank: bool = True,
        val_split_ratio: float = 0.1,
    ) -> CorpusSnapshotManifest:
        """Validate approved clips, write immutable snapshot manifests to BlobStore, and persist DB row."""
        voice = await self._voices.get_voice(voice_id, tenant_id=tenant_id)
        if voice is None:
            raise RawTTSError(
                ErrorCode.VOICE_NOT_FOUND,
                f"Voice not found: {voice_id}",
                outcome=OutcomeClass.NOT_RUN,
            )

        all_samples = await self._training.list_samples_filtered(tenant_id, voice_id)
        approved = [
            s
            for s in all_samples
            if s.review_status in (SampleReviewStatus.APPROVED, SampleReviewStatus.AUTO_APPROVED)
            and (include_prompt_bank or s.source_import_id is not None)
        ]

        empty_transcript_ids = [s.sample_id for s in approved if not s.transcript.strip()]
        if empty_transcript_ids:
            raise RawTTSError(
                ErrorCode.CORPUS_TRANSCRIPT_EMPTY,
                f"{len(empty_transcript_ids)} approved clip(s) have empty transcripts",
                outcome=OutcomeClass.FAILED,
                details={"sample_ids": empty_transcript_ids[:20]},
            )

        total_duration = round(sum(s.duration_sec for s in approved), 3)
        if not approved or total_duration < self._min_duration_sec:
            raise RawTTSError(
                ErrorCode.CORPUS_INSUFFICIENT_DURATION,
                f"Approved speech duration {total_duration:.2f}s is below minimum "
                f"{self._min_duration_sec:.1f}s",
                outcome=OutcomeClass.FAILED,
                details={
                    "approved_clips": len(approved),
                    "total_duration_sec": total_duration,
                    "min_duration_sec": self._min_duration_sec,
                },
            )

        snapshot_id = f"snap_{secrets.token_hex(8)}"
        prefix = f"voices/{voice_id}/corpus_snapshots/{snapshot_id}"
        created_at = utc_now()

        # Deterministic 90/10 train/val split when clip_count >= 20
        val_samples: list[VoiceSample] = []
        train_samples: list[VoiceSample] = list(approved)
        if len(approved) >= VAL_SPLIT_MIN_CLIPS and 0.0 < val_split_ratio < 0.5:
            val_count = max(1, int(round(len(approved) * val_split_ratio)))
            step = max(2, len(approved) // val_count)
            val_indices = set(range(step - 1, len(approved), step)[:val_count])
            val_samples = [s for i, s in enumerate(approved) if i in val_indices]
            train_samples = [s for i, s in enumerate(approved) if i not in val_indices]

        voxcpm_train_key = f"{prefix}/voxcpm_train.jsonl"
        await self._blobs.put_blob(
            voxcpm_train_key,
            _render_voxcpm_jsonl(train_samples),
            content_type="application/x-ndjson",
        )

        voxcpm_val_key: str | None = None
        if val_samples:
            voxcpm_val_key = f"{prefix}/voxcpm_val.jsonl"
            await self._blobs.put_blob(
                voxcpm_val_key,
                _render_voxcpm_jsonl(val_samples),
                content_type="application/x-ndjson",
            )

        kaldi_prefix = f"{prefix}/cosyvoice_kaldi"
        for fname, payload in _render_cosyvoice_kaldi(voice_id, approved).items():
            await self._blobs.put_blob(
                f"{kaldi_prefix}/{fname}",
                payload,
                content_type="text/plain; charset=utf-8",
            )

        gptsovits_key = f"{prefix}/gptsovits.list"
        await self._blobs.put_blob(
            gptsovits_key,
            _render_gptsovits_list(voice_id, approved),
            content_type="text/plain; charset=utf-8",
        )

        exporters = CorpusSnapshotExporters(
            voxcpm_train_jsonl=voxcpm_train_key,
            voxcpm_val_jsonl=voxcpm_val_key,
            cosyvoice_kaldi_prefix=kaldi_prefix,
            gptsovits_list=gptsovits_key,
        )

        manifest_body: dict[str, Any] = {
            "schema_version": "rawtts-corpus-v1",
            "snapshot_id": snapshot_id,
            "tenant_id": tenant_id,
            "voice_id": voice_id,
            "clip_count": len(approved),
            "total_duration_sec": total_duration,
            "include_prompt_bank": include_prompt_bank,
            "created_at": created_at.isoformat(),
            "exporters": exporters.model_dump(mode="json"),
            "items": [
                {
                    "sample_id": s.sample_id,
                    "audio_key": s.audio_key,
                    "transcript": s.transcript.strip(),
                    "duration_sec": s.duration_sec,
                    "sample_rate": s.sample_rate,
                    "snr_db": s.snr_db,
                    "lufs": s.lufs,
                    "sha256": s.sha256,
                    "source_import_id": s.source_import_id,
                    "review_status": s.review_status.value,
                    "asr_confidence": s.asr_confidence,
                    "start_ms": s.start_ms,
                    "end_ms": s.end_ms,
                }
                for s in approved
            ],
        }
        manifest_bytes = json.dumps(manifest_body, ensure_ascii=False, indent=2).encode("utf-8")
        manifest_sha256 = hashlib.sha256(manifest_bytes).hexdigest()
        manifest_key = f"{prefix}/manifest.json"
        await self._blobs.put_blob(
            manifest_key,
            manifest_bytes,
            content_type="application/json",
            expected_sha256=manifest_sha256,
        )

        snapshot = CorpusSnapshot(
            snapshot_id=snapshot_id,
            tenant_id=tenant_id,
            voice_id=voice_id,
            schema_version="rawtts-corpus-v1",
            clip_count=len(approved),
            total_duration_sec=total_duration,
            manifest_blob_key=manifest_key,
            manifest_sha256=manifest_sha256,
            exporters=exporters,
            status=CorpusSnapshotStatus.READY,
            created_at=created_at,
        )
        saved = await self._training.create_snapshot(snapshot)
        return CorpusSnapshotManifest(
            snapshot=saved,
            manifest=manifest_body,
            signed_urls=self.sign_snapshot_urls(saved),
        )
