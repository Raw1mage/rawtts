"""Two-stage SongVoiceSwapBridge connecting composed base_song.wav to Phase 3A separation/SVC/remix (A33 leaf)."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path

from app.errors import ErrorCode, OutcomeClass
from app.models import JobStatus, ProviderName, SingingArtifact, SingingJob
from app.singing.mixer import RemixSpec
from app.singing.pitch_align import VocalPitchAligner
from app.singing.providers.separator import SeparatorRouter
from app.singing.providers.svc import SingingConversionRequest
from app.singing.svc_router import SingingConversionFacade
from app.storage.blob_store import BlobStore

StageAdvanceFn = Callable[[str, int], Awaitable[None]]
PersistArtifactFn = Callable[[str, str, bytes, float | None], Awaitable[SingingArtifact]]


@dataclass(frozen=True, slots=True)
class SongBridgeResult:
    """Outcome of SongVoiceSwapBridge after persisting base_song and optional two-stage swap."""

    status: JobStatus
    outcome: OutcomeClass
    pitch_shift_applied: int | None = None
    error_code: str | None = None
    error_message: str | None = None


class SongVoiceSwapBridge:
    """Routes base_only directly to settlement or feeds base_song.wav into A12->A13->A22->A23 (A33)."""

    def __init__(
        self,
        *,
        separator_router: SeparatorRouter,
        pitch_aligner: VocalPitchAligner,
        svc_facade: SingingConversionFacade,
        blob_store: BlobStore,
    ) -> None:
        self._separator = separator_router
        self._aligner = pitch_aligner
        self._svc = svc_facade
        self._blobs = blob_store

    def validate_swap_providers(
        self,
        provider: ProviderName,
        *,
        checkpoint_engine: str | None = None,
    ) -> None:
        """Fail fast before job creation when voice_cloned requires unconfigured separator/SVC adapters."""
        self._separator.resolve(provider)
        self._svc._router.resolve(provider, checkpoint_engine=checkpoint_engine)

    async def execute(
        self,
        *,
        singing_job: SingingJob,
        base_song_wav: bytes,
        scratch_dir: Path,
        on_stage: StageAdvanceFn,
        on_artifact: PersistArtifactFn,
    ) -> SongBridgeResult:
        """Persist base_song.wav and either settle immediately (base_only) or execute two-stage swap."""
        await on_artifact("base_song", "base_song.wav", base_song_wav, None)

        if singing_job.mode == "base_only":
            return SongBridgeResult(status=JobStatus.OK, outcome=OutcomeClass.OK)

        p = singing_job.params_json
        # Stage 2: Separate base_song.wav into dry vocals + instrumental via A12
        await on_stage("separating", 2)
        stems = await self._separator.separate(
            audio_bytes=base_song_wav,
            filename="base_song.wav",
            mime_type="audio/wav",
            provider=singing_job.provider,
        )
        singing_job.engine_chain.append(stems.driver_id)
        await on_artifact("raw_vocals", "raw_vocals.wav", stems.vocals_wav, None)
        await on_artifact("instrumental", "instrumental.wav", stems.instrumental_wav, None)

        # Stage 3: Vocal activity gate (< -55 dBFS -> empty while preserving base_song_url) + key alignment (A13)
        await on_stage("aligning", 3)
        aligned = self._aligner.align(
            singing_job_id=singing_job.singing_job_id,
            raw_vocals_wav=stems.vocals_wav,
            instrumental_wav=stems.instrumental_wav,
            pitch_shift_mode=str(p.get("pitch_shift_mode", "auto")),
            semi_tone_shift=int(p.get("semi_tone_shift", 0)),
            scratch_dir=scratch_dir,
        )
        if aligned.outcome == OutcomeClass.EMPTY:
            code = (aligned.error_code or ErrorCode.SINGING_NO_VOCALS_DETECTED).value
            return SongBridgeResult(
                status=JobStatus.EMPTY,
                outcome=OutcomeClass.EMPTY,
                error_code=code,
                error_message=aligned.error_message,
            )

        # Stage 4: Zero-shot singing voice conversion onto the user's consented voice (A22)
        await on_stage("converting", 4)
        ref_bytes, _ = await self._blobs.get_blob(str(p["reference_audio_key"]))
        svc_res = await self._svc.convert_vocal(
            SingingConversionRequest(
                singing_job_id=singing_job.singing_job_id,
                voice_id=singing_job.voice_id,
                dry_vocal_wav=stems.vocals_wav,
                reference_voice_wav=ref_bytes,
                pitch_shift_mode=str(p.get("pitch_shift_mode", "auto")),
                semi_tone_shift=aligned.semi_tone_shift,
                checkpoint_id=p.get("checkpoint_id") if isinstance(p.get("checkpoint_id"), str) else None,
                checkpoint_engine=p.get("checkpoint_engine") if isinstance(p.get("checkpoint_engine"), str) else None,
            ),
            provider=singing_job.provider,
        )
        singing_job.engine_chain.append(svc_res.driver_id)
        singing_job.pitch_shift_applied = svc_res.pitch_shift_applied
        await on_artifact("converted_vocals", "converted_vocals.wav", svc_res.converted_vocal_wav, None)
        converted_path = scratch_dir / "converted_vocals.wav"
        converted_path.write_bytes(svc_res.converted_vocal_wav)

        # Stage 5: Bounded ffmpeg stem remix & -14 LUFS 48kHz WAV mastering (A23)
        await on_stage("mixing", 5)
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
        await on_artifact("mix", "mix.wav", mastered.mix_wav, mastered.lufs_integrated)

        return SongBridgeResult(
            status=JobStatus.OK,
            outcome=OutcomeClass.OK,
            pitch_shift_applied=svc_res.pitch_shift_applied,
        )
