"""SongGenerationFacade orchestrating async SONG_GENERATE jobs with monotonic SSE progress (A3 facade)."""

from __future__ import annotations

import asyncio
import secrets
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from app.api.rest import EventBus
from app.errors import ErrorCode, OutcomeClass, RawTTSError
from app.models import JobKind, JobStatus, ProviderName, SingingArtifact, SingingJob, SynthesisJob, utc_now
from app.singing.lyrics import LyricsPromptValidator
from app.singing.pipeline_bridge import SongVoiceSwapBridge
from app.singing.pitch_align import cleanup_scratch_dir, create_job_scratch_dir, probe_wav_info
from app.singing.providers.composer import ComposerRouter, SongComposeRequest
from app.storage.blob_store import BlobStore
from app.storage.repository import JobRepository
from app.storage.singing_repo import SingingRepository

_SONG_STAGE_PCT: dict[str, int] = {
    "queued": 0, "composing": 30, "separating": 50, "aligning": 60, "converting": 80, "mixing": 93, "settled": 100,
}


@dataclass(frozen=True, slots=True)
class SongExecutionResult:
    """Settled original song generation record with freshly signed artifact URLs."""

    singing_job: SingingJob
    outcome: OutcomeClass
    envelope: dict[str, Any]


class SongGenerationFacade:
    """Orchestrates Phase 3B Original Lyrics-to-Song + Two-Stage Voice Swap (A3 facade)."""

    def __init__(
        self,
        *,
        lyrics_validator: LyricsPromptValidator,
        composer_router: ComposerRouter,
        swap_bridge: SongVoiceSwapBridge,
        job_repo: JobRepository,
        singing_repo: SingingRepository,
        blob_store: BlobStore,
        event_bus: EventBus | None = None,
        signed_url_ttl_sec: int = 3600,
    ) -> None:
        self._validator = lyrics_validator
        self._composer = composer_router
        self._bridge = swap_bridge
        self._jobs = job_repo
        self._singing = singing_repo
        self._blobs = blob_store
        self._bus = event_bus
        self._url_ttl = signed_url_ttl_sec
        self._tasks: dict[str, asyncio.Task[SongExecutionResult]] = {}

    async def submit_song(
        self,
        *,
        tenant_id: str,
        voice_id: str,
        lyrics: str,
        style_prompt: str,
        language: str = "zh-TW",
        duration_sec: int = 90,
        mode: str = "voice_cloned",
        composer_tier: str = "2b-turbo",
        seed: int | None = None,
        sample_id: str | None = None,
        checkpoint_id: str | None = None,
        pitch_shift_mode: str = "auto",
        semi_tone_shift: int = 0,
        vocal_gain_db: float = 0.0,
        instrumental_gain_db: float = 0.0,
        provider: ProviderName | None = None,
    ) -> tuple[SingingJob, SynthesisJob]:
        """Run preflight gates, create queued SONG_GENERATE job rows, and launch async task."""
        v = await self._validator.validate(
            tenant_id=tenant_id, voice_id=voice_id, lyrics=lyrics, style_prompt=style_prompt,
            language=language, duration_sec=duration_sec, mode=mode, composer_tier=composer_tier,
            seed=seed, sample_id=sample_id, checkpoint_id=checkpoint_id,
            pitch_shift_mode=pitch_shift_mode, semi_tone_shift=semi_tone_shift,
            vocal_gain_db=vocal_gain_db, instrumental_gain_db=instrumental_gain_db,
        )
        prov = provider or self._composer.default_provider
        self._composer.resolve(prov, composer_tier=v.composer_tier)
        if v.mode == "voice_cloned":
            self._bridge.validate_swap_providers(prov, checkpoint_engine=v.checkpoint_engine)

        sjob_id, job_id, now = f"sjob_{secrets.token_hex(8)}", f"job_{secrets.token_hex(8)}", utc_now()
        total_items = 2 if v.mode == "base_only" else 6
        synth_job = SynthesisJob(
            job_id=job_id, tenant_id=tenant_id, voice_id=voice_id, kind=JobKind.SONG_GENERATE,
            provider=prov, status=JobStatus.QUEUED, progress_seq=0, total_items=total_items,
            created_at=now, updated_at=now,
        )
        singing_job = SingingJob(
            singing_job_id=sjob_id, job_id=job_id, tenant_id=tenant_id, voice_id=voice_id,
            kind=JobKind.SONG_GENERATE, mode=v.mode, provider=prov, stage="queued",
            status=JobStatus.QUEUED, progress_seq=0, lyrics=v.lyrics, style_prompt=v.style_prompt,
            params_json={
                "language": v.language, "duration_sec": v.duration_sec, "composer_tier": v.composer_tier,
                "seed": v.seed, "reference_audio_key": v.reference_audio_key,
                "reference_sample_id": v.reference_sample_id, "checkpoint_id": v.checkpoint_id,
                "checkpoint_engine": v.checkpoint_engine, "pitch_shift_mode": v.pitch_shift_mode,
                "semi_tone_shift": v.semi_tone_shift, "vocal_gain_db": v.vocal_gain_db,
                "instrumental_gain_db": v.instrumental_gain_db,
            },
            created_at=now, updated_at=now,
        )
        await self._jobs.create_job(synth_job)
        await self._singing.create_job(singing_job)

        task = asyncio.create_task(self.run_song(singing_job=singing_job, synth_job=synth_job))
        self._tasks[sjob_id] = task
        task.add_done_callback(lambda _t, k=sjob_id: self._tasks.pop(k, None))
        return singing_job, synth_job

    async def await_job(self, singing_job_id: str, *, timeout_sec: float = 180.0) -> SongExecutionResult | None:
        task = self._tasks.get(singing_job_id)
        return await asyncio.wait_for(asyncio.shield(task), timeout=timeout_sec) if task is not None else None

    async def _persist_wav(
        self, job: SingingJob, role: str, filename: str, wav_bytes: bytes, lufs: float | None = None
    ) -> SingingArtifact:
        info = probe_wav_info(wav_bytes)
        blob_key = f"singing/{job.tenant_id}/{job.voice_id}/{job.singing_job_id}/{filename}"
        meta = await self._blobs.put_blob(blob_key, wav_bytes, content_type="audio/wav")
        return await self._singing.add_artifact(
            SingingArtifact(
                artifact_id=f"sart_{secrets.token_hex(8)}", singing_job_id=job.singing_job_id,
                tenant_id=job.tenant_id, role=role, blob_key=blob_key, sha256=meta.sha256,
                size_bytes=meta.size_bytes, sample_rate=info.sample_rate, channels=info.channels,
                duration_sec=info.duration_sec, lufs_integrated=lufs, created_at=utc_now(),
            )
        )

    async def _advance(
        self, sj: SingingJob, tj: SynthesisJob, *, stage: str, status: JobStatus, done: int, env: dict[str, Any] | None = None
    ) -> None:
        now = utc_now()
        sj.stage, sj.status, sj.progress_seq, sj.updated_at = stage, status, sj.progress_seq + 1, now
        tj.status, tj.progress_seq, tj.completed_items, tj.updated_at = status, sj.progress_seq, done, now
        tj.error_code, tj.error_message = sj.error_code, sj.error_message
        await self._singing.update_job(sj)
        await self._jobs.update_job(tj)
        if self._bus is not None:
            payload: dict[str, Any] = {
                "job_id": tj.job_id, "singing_job_id": sj.singing_job_id, "voice_id": sj.voice_id,
                "kind": sj.kind.value, "mode": sj.mode, "stage": stage, "status": status.value,
                "outcome": status.value, "progress_seq": sj.progress_seq, "pct": _SONG_STAGE_PCT.get(stage, 0),
                "error_code": sj.error_code, "error_message": sj.error_message, "updated_at": now.isoformat(),
            }
            if env is not None:
                for key in ("mix_url", "vocals_url", "instrumental_url", "base_song_url"):
                    payload[key] = env.get(key)
            await self._bus.publish("job_progress", payload)

    async def _settle(
        self, sj: SingingJob, tj: SynthesisJob, status: JobStatus, outcome: OutcomeClass,
        error_code: str | None = None, error_message: str | None = None,
    ) -> SongExecutionResult:
        if error_code is not None:
            sj.error_code, sj.error_message = error_code, error_message
        sj.stage, sj.status = "settled", status
        env = await self.build_signed_envelope(sj)
        await self._advance(sj, tj, stage="settled", status=status, done=tj.total_items, env=env)
        env["progress_seq"] = sj.progress_seq
        return SongExecutionResult(singing_job=sj, outcome=outcome, envelope=env)

    async def run_song(self, *, singing_job: SingingJob, synth_job: SynthesisJob) -> SongExecutionResult:
        """Execute composing -> (base_only settle | separating -> aligning -> converting -> mixing -> settled)."""
        p = singing_job.params_json
        scratch_dir: Path | None = None
        try:
            scratch_dir = create_job_scratch_dir(singing_job.singing_job_id)
            await self._advance(singing_job, synth_job, stage="composing", status=JobStatus.RUNNING, done=1)
            composed = await self._composer.compose(
                SongComposeRequest(
                    singing_job_id=singing_job.singing_job_id, lyrics=singing_job.lyrics or "",
                    style_prompt=singing_job.style_prompt or "", language=str(p.get("language", "zh-TW")),
                    duration_sec=int(p.get("duration_sec", 90)), composer_tier=str(p.get("composer_tier", "2b-turbo")),
                    seed=p.get("seed") if isinstance(p.get("seed"), int) else None,
                ),
                provider=singing_job.provider,
            )
            singing_job.engine_chain.append(composed.driver_id)

            async def _on_stage(stage: str, done: int) -> None:
                await self._advance(singing_job, synth_job, stage=stage, status=JobStatus.RUNNING, done=done)

            async def _on_artifact(role: str, filename: str, wav_bytes: bytes, lufs: float | None) -> SingingArtifact:
                return await self._persist_wav(singing_job, role, filename, wav_bytes, lufs=lufs)

            bridge_res = await self._bridge.execute(
                singing_job=singing_job, base_song_wav=composed.base_song_wav,
                scratch_dir=scratch_dir, on_stage=_on_stage, on_artifact=_on_artifact,
            )
            return await self._settle(
                singing_job, synth_job, bridge_res.status, bridge_res.outcome,
                bridge_res.error_code, bridge_res.error_message,
            )
        except RawTTSError as exc:
            term = JobStatus.INDETERMINATE if exc.outcome == OutcomeClass.INDETERMINATE else JobStatus.FAILED
            return await self._settle(singing_job, synth_job, term, exc.outcome, exc.code.value, exc.message)
        except Exception as exc:
            return await self._settle(
                singing_job, synth_job, JobStatus.FAILED, OutcomeClass.FAILED,
                ErrorCode.SINGING_COMPOSE_FAILED.value, f"Unexpected song generation error: {exc}",
            )
        finally:
            cleanup_scratch_dir(scratch_dir)

    async def build_signed_envelope(self, job: SingingJob) -> dict[str, Any]:
        """Build SingingSignedResultEnvelope with freshly signed /blobs/{token} URLs (zero Base64)."""
        artifacts = await self._singing.list_artifacts(job.tenant_id, job.singing_job_id)
        by_role = {a.role: a for a in artifacts}
        sign = lambda r: self._blobs.sign_url(by_role[r].blob_key, ttl_seconds=self._url_ttl) if r in by_role else None
        primary = by_role.get("mix") or by_role.get("converted_vocals") or by_role.get("base_song") or by_role.get("source_song")
        vocal_art = by_role.get("converted_vocals") or by_role.get("raw_vocals")
        outcome_val = job.status.value if job.status.value in ("ok", "failed", "not-run", "empty", "indeterminate") else "ok"
        return {
            "singing_job_id": job.singing_job_id, "job_id": job.job_id, "voice_id": job.voice_id,
            "kind": job.kind.value, "mode": job.mode, "provider": job.provider.value,
            "engine_chain": list(job.engine_chain), "stage": job.stage, "status": job.status.value,
            "outcome": outcome_val, "progress_seq": job.progress_seq,
            "mix_url": sign("mix"),
            "vocals_url": self._blobs.sign_url(vocal_art.blob_key, ttl_seconds=self._url_ttl) if vocal_art else None,
            "instrumental_url": sign("instrumental"), "base_song_url": sign("base_song"),
            "sha256": primary.sha256 if primary else None,
            "sample_rate": primary.sample_rate if primary else 48000,
            "duration_sec": primary.duration_sec if primary else 0.0,
            "lufs_integrated": by_role["mix"].lufs_integrated if "mix" in by_role else None,
            "pitch_shift_applied": job.pitch_shift_applied,
            "lyrics": job.lyrics, "style_prompt": job.style_prompt,
            "error_code": job.error_code, "error_message": job.error_message,
            "created_at": job.created_at.isoformat(), "updated_at": job.updated_at.isoformat(),
        }

    async def get_signed_envelope(self, tenant_id: str, singing_job_id: str) -> dict[str, Any]:
        job = await self._singing.get_job(tenant_id, singing_job_id)
        if job is None:
            raise RawTTSError(ErrorCode.SINGING_JOB_NOT_FOUND, f"Singing job not found: {singing_job_id}", outcome=OutcomeClass.NOT_RUN)
        return await self.build_signed_envelope(job)

    async def list_songs(self, tenant_id: str, voice_id: str) -> list[dict[str, Any]]:
        jobs = await self._singing.list_jobs(tenant_id, voice_id, kind=JobKind.SONG_GENERATE)
        return [await self.build_signed_envelope(j) for j in jobs]
