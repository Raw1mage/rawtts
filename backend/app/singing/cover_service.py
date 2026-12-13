"""SingingCoverFacade orchestrating async SINGING_COVER jobs with monotonic SSE progress (A1 facade)."""

from __future__ import annotations

import asyncio
import secrets
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from app.api.rest import EventBus
from app.errors import ErrorCode, OutcomeClass, RawTTSError
from app.models import JobKind, JobStatus, ProviderName, SingingArtifact, SingingJob, SynthesisJob, utc_now
from app.singing.mixer import RemixSpec
from app.singing.pitch_align import VocalPitchAligner, cleanup_scratch_dir, create_job_scratch_dir, probe_wav_info
from app.singing.providers.separator import SeparatorRouter
from app.singing.providers.svc import SingingConversionRequest
from app.singing.svc_router import SingingConversionFacade
from app.singing.validator import SingingRequestValidator
from app.storage.blob_store import BlobStore
from app.storage.repository import JobRepository
from app.storage.singing_repo import SingingRepository

_STAGE_PCT: dict[str, int] = {
    "queued": 0, "separating": 20, "aligning": 35, "converting": 75, "mixing": 92, "settled": 100,
}


@dataclass(frozen=True, slots=True)
class CoverExecutionResult:
    """Settled cover execution record with signed artifact URLs."""

    singing_job: SingingJob
    outcome: OutcomeClass
    envelope: dict[str, Any]


class SingingCoverFacade:
    """Orchestrates Phase 3A Zero-Shot AI Singing Cover end-to-end (A1 facade)."""

    def __init__(
        self,
        *,
        validator: SingingRequestValidator,
        separator_router: SeparatorRouter,
        pitch_aligner: VocalPitchAligner,
        svc_facade: SingingConversionFacade,
        job_repo: JobRepository,
        singing_repo: SingingRepository,
        blob_store: BlobStore,
        event_bus: EventBus | None = None,
        signed_url_ttl_sec: int = 3600,
    ) -> None:
        self._validator = validator
        self._separator = separator_router
        self._aligner = pitch_aligner
        self._svc = svc_facade
        self._jobs = job_repo
        self._singing = singing_repo
        self._blobs = blob_store
        self._bus = event_bus
        self._url_ttl = signed_url_ttl_sec
        self._tasks: dict[str, asyncio.Task[CoverExecutionResult]] = {}

    async def submit_cover(
        self,
        *,
        tenant_id: str,
        voice_id: str,
        filename: str,
        content_type: str | None,
        raw_bytes: bytes,
        sample_id: str | None = None,
        checkpoint_id: str | None = None,
        pitch_shift_mode: str = "auto",
        semi_tone_shift: int = 0,
        vocal_gain_db: float = 0.0,
        instrumental_gain_db: float = 0.0,
        provider: ProviderName | None = None,
    ) -> tuple[SingingJob, SynthesisJob]:
        """Run preflight gates, persist source_song, create queued job rows, and launch async cover."""
        v = await self._validator.validate_cover(
            tenant_id=tenant_id, voice_id=voice_id, filename=filename, content_type=content_type,
            raw_bytes=raw_bytes, sample_id=sample_id, checkpoint_id=checkpoint_id,
            pitch_shift_mode=pitch_shift_mode, semi_tone_shift=semi_tone_shift,
            vocal_gain_db=vocal_gain_db, instrumental_gain_db=instrumental_gain_db,
        )
        prov = provider or self._separator.default_provider
        self._separator.resolve(prov)
        self._svc._router.resolve(prov, checkpoint_engine=v.checkpoint_engine)

        sjob_id, job_id, now = f"sjob_{secrets.token_hex(8)}", f"job_{secrets.token_hex(8)}", utc_now()
        source_key = f"singing/{tenant_id}/{voice_id}/{sjob_id}/source{v.ext}"
        source_meta = await self._blobs.put_blob(source_key, raw_bytes, content_type=v.mime_type)
        src_rate, src_ch, src_dur = 48000, 2, v.duration_sec or 0.1
        if v.ext == ".wav":
            try:
                w = probe_wav_info(raw_bytes)
                src_rate, src_ch, src_dur = w.sample_rate, w.channels, w.duration_sec
            except RawTTSError:
                pass

        synth_job = SynthesisJob(
            job_id=job_id, tenant_id=tenant_id, voice_id=voice_id, kind=JobKind.SINGING_COVER,
            provider=prov, status=JobStatus.QUEUED, progress_seq=0, total_items=5, created_at=now, updated_at=now,
        )
        singing_job = SingingJob(
            singing_job_id=sjob_id, job_id=job_id, tenant_id=tenant_id, voice_id=voice_id,
            kind=JobKind.SINGING_COVER, mode="cover", provider=prov, stage="queued",
            status=JobStatus.QUEUED, progress_seq=0,
            params_json={
                "filename": filename, "mime_type": v.mime_type, "reference_audio_key": v.reference_audio_key,
                "reference_sample_id": v.reference_sample_id, "checkpoint_id": v.checkpoint_id,
                "checkpoint_engine": v.checkpoint_engine, "pitch_shift_mode": v.pitch_shift_mode,
                "semi_tone_shift": v.semi_tone_shift, "vocal_gain_db": v.vocal_gain_db,
                "instrumental_gain_db": v.instrumental_gain_db,
            },
            created_at=now, updated_at=now,
        )
        await self._jobs.create_job(synth_job)
        await self._singing.create_job(singing_job)
        await self._singing.add_artifact(
            SingingArtifact(
                artifact_id=f"sart_{secrets.token_hex(8)}", singing_job_id=sjob_id, tenant_id=tenant_id,
                role="source_song", blob_key=source_key, sha256=source_meta.sha256,
                size_bytes=source_meta.size_bytes, sample_rate=src_rate, channels=src_ch,
                duration_sec=src_dur, created_at=now,
            )
        )
        task = asyncio.create_task(self.run_cover(singing_job=singing_job, synth_job=synth_job, source_bytes=raw_bytes))
        self._tasks[sjob_id] = task
        task.add_done_callback(lambda _t, k=sjob_id: self._tasks.pop(k, None))
        return singing_job, synth_job

    async def await_job(self, singing_job_id: str, *, timeout_sec: float = 120.0) -> CoverExecutionResult | None:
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
                "outcome": status.value, "progress_seq": sj.progress_seq, "pct": _STAGE_PCT.get(stage, 0),
                "error_code": sj.error_code, "error_message": sj.error_message, "updated_at": now.isoformat(),
            }
            if env is not None:
                for k in ("mix_url", "vocals_url", "instrumental_url", "base_song_url"):
                    payload[k] = env.get(k)
            await self._bus.publish("job_progress", payload)

    async def _settle(
        self, sj: SingingJob, tj: SynthesisJob, status: JobStatus, outcome: OutcomeClass,
        error_code: str | None = None, error_message: str | None = None
    ) -> CoverExecutionResult:
        if error_code is not None:
            sj.error_code, sj.error_message = error_code, error_message
        sj.stage, sj.status = "settled", status
        env = await self.build_signed_envelope(sj)
        await self._advance(sj, tj, stage="settled", status=status, done=5, env=env)
        env["progress_seq"] = sj.progress_seq
        return CoverExecutionResult(singing_job=sj, outcome=outcome, envelope=env)

    async def run_cover(self, *, singing_job: SingingJob, synth_job: SynthesisJob, source_bytes: bytes) -> CoverExecutionResult:
        """Execute separating -> aligning -> converting -> mixing -> settled with 0700 scratch cleanup."""
        p = singing_job.params_json
        scratch_dir: Path | None = None
        try:
            scratch_dir = create_job_scratch_dir(singing_job.singing_job_id)
            await self._advance(singing_job, synth_job, stage="separating", status=JobStatus.RUNNING, done=1)
            stems = await self._separator.separate(
                audio_bytes=source_bytes, filename=str(p.get("filename", "song.wav")),
                mime_type=str(p.get("mime_type", "audio/wav")), provider=singing_job.provider,
            )
            singing_job.engine_chain.append(stems.driver_id)
            await self._persist_wav(singing_job, "raw_vocals", "raw_vocals.wav", stems.vocals_wav)
            await self._persist_wav(singing_job, "instrumental", "instrumental.wav", stems.instrumental_wav)

            await self._advance(singing_job, synth_job, stage="aligning", status=JobStatus.RUNNING, done=2)
            aligned = self._aligner.align(
                singing_job_id=singing_job.singing_job_id, raw_vocals_wav=stems.vocals_wav,
                instrumental_wav=stems.instrumental_wav, pitch_shift_mode=str(p.get("pitch_shift_mode", "auto")),
                semi_tone_shift=int(p.get("semi_tone_shift", 0)), scratch_dir=scratch_dir,
            )
            if aligned.outcome == OutcomeClass.EMPTY:
                code = (aligned.error_code or ErrorCode.SINGING_NO_VOCALS_DETECTED).value
                return await self._settle(singing_job, synth_job, JobStatus.EMPTY, OutcomeClass.EMPTY, code, aligned.error_message)

            await self._advance(singing_job, synth_job, stage="converting", status=JobStatus.RUNNING, done=3)
            ref_bytes, _ = await self._blobs.get_blob(str(p["reference_audio_key"]))
            svc_res = await self._svc.convert_vocal(
                SingingConversionRequest(
                    singing_job_id=singing_job.singing_job_id, voice_id=singing_job.voice_id,
                    dry_vocal_wav=stems.vocals_wav, reference_voice_wav=ref_bytes,
                    pitch_shift_mode=str(p.get("pitch_shift_mode", "auto")), semi_tone_shift=aligned.semi_tone_shift,
                    checkpoint_id=p.get("checkpoint_id") if isinstance(p.get("checkpoint_id"), str) else None,
                    checkpoint_engine=p.get("checkpoint_engine") if isinstance(p.get("checkpoint_engine"), str) else None,
                ),
                provider=singing_job.provider,
            )
            singing_job.engine_chain.append(svc_res.driver_id)
            singing_job.pitch_shift_applied = svc_res.pitch_shift_applied
            await self._persist_wav(singing_job, "converted_vocals", "converted_vocals.wav", svc_res.converted_vocal_wav)
            converted_path = scratch_dir / "converted_vocals.wav"
            converted_path.write_bytes(svc_res.converted_vocal_wav)

            await self._advance(singing_job, synth_job, stage="mixing", status=JobStatus.RUNNING, done=4)
            mastered = await self._svc.master_mix(
                converted_vocals_path=converted_path,
                instrumental_path=aligned.instrumental_path or (scratch_dir / "instrumental.wav"),
                output_mix_path=scratch_dir / "mix.wav",
                spec=RemixSpec(
                    vocal_gain_db=float(p.get("vocal_gain_db", 0.0)),
                    instrumental_gain_db=float(p.get("instrumental_gain_db", 0.0)),
                ),
            )
            singing_job.engine_chain.append("ffmpeg-loudnorm")
            await self._persist_wav(singing_job, "mix", "mix.wav", mastered.mix_wav, lufs=mastered.lufs_integrated)
            return await self._settle(singing_job, synth_job, JobStatus.OK, OutcomeClass.OK)
        except RawTTSError as exc:
            term = JobStatus.INDETERMINATE if exc.outcome == OutcomeClass.INDETERMINATE else JobStatus.FAILED
            return await self._settle(singing_job, synth_job, term, exc.outcome, exc.code.value, exc.message)
        except Exception as exc:
            return await self._settle(
                singing_job, synth_job, JobStatus.FAILED, OutcomeClass.FAILED,
                ErrorCode.SINGING_MIX_FAILED.value, f"Unexpected singing cover error: {exc}",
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

    async def list_covers(self, tenant_id: str, voice_id: str) -> list[dict[str, Any]]:
        jobs = await self._singing.list_jobs(tenant_id, voice_id, kind=JobKind.SINGING_COVER)
        return [await self.build_signed_envelope(j) for j in jobs]
