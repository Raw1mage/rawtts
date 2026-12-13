"""Deterministic Phase 2A tests for long-audio corpus curation (TV-01, TV-02, TV-03)."""

from __future__ import annotations

import asyncio
import hashlib
import io
import json
import wave
from pathlib import Path

import numpy as np
import pytest
from fastapi.testclient import TestClient

from app.corpus.asr import AsrRouter, MockAsrProvider, TranscriptResult
from app.corpus.importer import resolve_corpus_scratch_root
from app.corpus.qc import CorpusClipScorer
from app.corpus.slicer import SileroOnnxSpeechSlicer, SlicedClip
from app.errors import ErrorCode, OutcomeClass, RawTTSError
from app.main import create_app
from app.models import ProviderName, SampleReviewStatus
from app.storage.factory import StorageConfig
from app.voices.prompt_sets import PROMPT_SET_V1


def _encode_wav(samples: np.ndarray, sample_rate: int = 16000) -> bytes:
    pcm16 = np.round(np.clip(samples, -1.0, 1.0) * 32767.0).astype("<i2")
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(pcm16.tobytes())
    return buf.getvalue()


def _synth_multi_segment_wav(
    *,
    num_segments: int = 12,
    segment_sec: float = 6.0,
    pause_sec: float = 1.5,
    sample_rate: int = 16000,
    speech_amp: float = 0.25,
    noise_amp: float = 0.0008,
) -> bytes:
    """Synthesize multi-segment speech audio with quiet pauses (SNR > 25 dB)."""
    rng = np.random.default_rng(42)
    chunks: list[np.ndarray] = []
    # Leading quiet margin
    chunks.append(noise_amp * rng.standard_normal(int(0.5 * sample_rate)))
    for i in range(num_segments):
        n_seg = int(segment_sec * sample_rate)
        t = np.arange(n_seg, dtype=np.float64) / sample_rate
        # Keep brief quiet tail inside each segment so percentile-10 noise floor stays low
        tone = noise_amp * rng.standard_normal(n_seg)
        active_n = int(n_seg * 0.85)
        freq = 200.0 + (i % 5) * 35.0
        tone[:active_n] += speech_amp * np.sin(2.0 * np.pi * freq * t[:active_n])
        chunks.append(tone)
        chunks.append(noise_amp * rng.standard_normal(int(pause_sec * sample_rate)))
    return _encode_wav(np.concatenate(chunks), sample_rate=sample_rate)


def _synth_silence_wav(duration_sec: float = 60.0, sample_rate: int = 16000) -> bytes:
    """Synthesize pure silence audio (RMS <= -90 dBFS)."""
    total = int(duration_sec * sample_rate)
    return _encode_wav(np.zeros(total, dtype=np.float64), sample_rate=sample_rate)


def _make_test_silero_slicer() -> SileroOnnxSpeechSlicer:
    """Instantiate SileroOnnxSpeechSlicer with deterministic frame probability hook."""
    def _frame_prob(chunk: np.ndarray) -> float:
        rms = float(np.sqrt(np.mean(chunk.astype(np.float64) ** 2)))
        return 0.95 if rms >= 0.02 else 0.02

    return SileroOnnxSpeechSlicer(frame_prob_fn=_frame_prob)


def _build_app_client(
    tmp_path: Path,
    *,
    asr_router: AsrRouter | None = None,
    max_import_bytes: int | None = None,
    min_import_duration_sec: float = 30.0,
    min_snapshot_duration_sec: float = 60.0,
) -> TestClient:
    cfg = StorageConfig.from_env(
        {
            "RAWTTS_DATA_DIR": str(tmp_path),
            "RAWTTS_SIGNING_SECRET": "test-corpus-workflow-secret-0123456789",
        }
    )
    resolved_asr = asr_router or AsrRouter(
        default_provider="mock",
        providers={"mock": MockAsrProvider()},
    )
    app = create_app(
        storage_config=cfg,
        default_provider=ProviderName.MOCK,
        api_token="",
        asr_router=resolved_asr,
        speech_slicer=_make_test_silero_slicer(),
        max_import_bytes=max_import_bytes,
        min_import_duration_sec=min_import_duration_sec,
        min_snapshot_duration_sec=min_snapshot_duration_sec,
    )
    return TestClient(app)


def _await_import(client: TestClient, import_id: str) -> None:
    """Deterministically await background CORPUS_PREP task on TestClient's event loop."""
    assert client.portal is not None
    client.portal.call(client.app.state.corpus_pipeline.wait_for_import, import_id)


def _create_voice(client: TestClient, name: str = "TW Lecture Speaker") -> str:
    resp = client.post(
        "/api/voices",
        headers={"X-Tenant-Id": "tenant_tw"},
        json={
            "display_name": name,
            "language_tags": ["zh-TW", "zh-TW-en-mix"],
            "style_tags": ["lecture"],
        },
    )
    assert resp.status_code == 201, resp.text
    return str(resp.json()["voice_id"])


def test_tv01_multi_segment_import_vad_qc_asr_review_and_multi_engine_snapshot(
    tmp_path: Path,
) -> None:
    """TV-01: Long WAV -> ffmpeg 48k/16k -> VAD 3-12s -> -23 LUFS -> MockASR -> review -> freeze."""
    wav_bytes = _synth_multi_segment_wav(num_segments=12, segment_sec=6.0, pause_sec=1.5)

    with _build_app_client(tmp_path) as client:
        voice_id = _create_voice(client)
        headers = {"X-Tenant-Id": "tenant_tw"}

        upload_resp = client.post(
            f"/api/voices/{voice_id}/long-audio-imports",
            headers=headers,
            files={"media_file": ("lecture_20m.wav", wav_bytes, "audio/wav")},
            data={"asr_provider": "mock", "min_clip_sec": "3.0", "max_clip_sec": "12.0"},
        )
        assert upload_resp.status_code == 202, upload_resp.text
        up_data = upload_resp.json()
        import_id = up_data["import_id"]
        job_id = up_data["job_id"]
        assert up_data["status"] == "queued"
        assert up_data["progress_seq"] == 0

        # Wait deterministically for background CORPUS_PREP task
        _await_import(client, import_id)
        list_resp = client.get(f"/api/voices/{voice_id}/long-audio-imports", headers=headers)
        assert list_resp.status_code == 200
        imp = list_resp.json()["imports"][0]
        assert imp["status"] == "ok", imp
        assert imp["total_clips"] >= 10
        assert imp["approved_clips"] >= 10
        assert imp["rejected_clips"] == 0
        assert imp["duration_sec"] >= 85.0

        # Verify scratch dir cleaned up in finally
        scratch_path = resolve_corpus_scratch_root() / import_id
        assert not scratch_path.exists()

        # Verify job status & SSE endpoint
        job_resp = client.get(f"/api/jobs/{job_id}", headers=headers)
        assert job_resp.status_code == 200
        job_data = job_resp.json()
        assert job_data["kind"] == "corpus_prep"
        assert job_data["status"] == "ok"
        assert job_data["progress_seq"] >= 4

        sse_resp = client.get(f"/api/jobs/{job_id}/events?once=true", headers=headers)
        assert sse_resp.status_code == 200
        assert "event: job_progress" in sse_resp.text

        # Verify clipped samples & Range playback
        samples_resp = client.get(
            f"/api/voices/{voice_id}/samples?source_import_id={import_id}",
            headers=headers,
        )
        assert samples_resp.status_code == 200
        samples = samples_resp.json()["samples"]
        assert len(samples) >= 10
        for s in samples:
            assert 3.0 <= s["duration_sec"] <= 12.0
            assert s["sample_rate"] == 48000
            assert -26.0 <= s["lufs"] <= -20.0
            assert s["source_import_id"] == import_id
            assert s["asr_confidence"] is not None and s["asr_confidence"] >= 0.75

        range_resp = client.get(samples[0]["audio_url"], headers={"Range": "bytes=0-127"})
        assert range_resp.status_code == 206
        assert len(range_resp.content) == 128

        # Edit transcript of first clip via PATCH
        first_id = samples[0]["sample_id"]
        patch_resp = client.patch(
            f"/api/voices/{voice_id}/samples/{first_id}",
            headers=headers,
            json={
                "transcript": "歡迎收聽 RawTTS 繁體中文長語音訓練課程。",
                "review_status": "approved",
            },
        )
        assert patch_resp.status_code == 200, patch_resp.text
        assert patch_resp.json()["sample"]["transcript"] == "歡迎收聽 RawTTS 繁體中文長語音訓練課程。"
        assert patch_resp.json()["sample"]["review_status"] == "approved"

        # Bulk-approve high-confidence clips
        bulk_resp = client.post(
            f"/api/voices/{voice_id}/samples/bulk-review",
            headers=headers,
            json={
                "source_import_id": import_id,
                "min_snr_db": 20.0,
                "min_asr_confidence": 0.75,
                "target_status": "approved",
            },
        )
        assert bulk_resp.status_code == 200, bulk_resp.text
        assert bulk_resp.json()["updated_count"] >= 10

        # Freeze immutable rawtts-corpus-v1 snapshot
        snap_resp = client.post(
            f"/api/voices/{voice_id}/corpus-snapshots",
            headers=headers,
            json={"include_prompt_bank": False, "val_split_ratio": 0.1},
        )
        assert snap_resp.status_code == 201, snap_resp.text
        snap_body = snap_resp.json()
        snap = snap_body["snapshot"]
        signed = snap_body["signed_urls"]
        assert snap["schema_version"] == "rawtts-corpus-v1"
        assert snap["clip_count"] >= 10
        assert snap["total_duration_sec"] >= 60.0
        assert len(snap["manifest_sha256"]) == 64

        # Verify manifest integrity and all 3 exporter formats via signed URLs
        manifest_raw = client.get(signed["manifest"]).content
        assert hashlib.sha256(manifest_raw).hexdigest() == snap["manifest_sha256"]
        manifest_obj = json.loads(manifest_raw.decode("utf-8"))
        assert manifest_obj["schema_version"] == "rawtts-corpus-v1"
        assert manifest_obj["clip_count"] == snap["clip_count"]

        voxcpm_lines = [
            json.loads(line)
            for line in client.get(signed["voxcpm_train_jsonl"]).text.strip().splitlines()
        ]
        assert len(voxcpm_lines) == snap["clip_count"]
        assert all("audio" in row and "text" in row for row in voxcpm_lines)

        wav_scp = client.get(signed["cosyvoice_kaldi_wav_scp"]).text.strip().splitlines()
        kaldi_text = client.get(signed["cosyvoice_kaldi_text"]).text.strip().splitlines()
        utt2spk = client.get(signed["cosyvoice_kaldi_utt2spk"]).text.strip().splitlines()
        spk2utt = client.get(signed["cosyvoice_kaldi_spk2utt"]).text.strip()
        assert len(wav_scp) == len(kaldi_text) == len(utt2spk) == snap["clip_count"]
        assert spk2utt.startswith(f"{voice_id} ")

        gptsovits_lines = client.get(signed["gptsovits_list"]).text.strip().splitlines()
        assert len(gptsovits_lines) == snap["clip_count"]
        assert all(f"|{voice_id}|ZH|" in line for line in gptsovits_lines)

        # List snapshots
        list_snaps = client.get(f"/api/voices/{voice_id}/corpus-snapshots", headers=headers)
        assert list_snaps.status_code == 200
        assert list_snaps.json()["outcome"] == "ok"
        assert len(list_snaps.json()["snapshots"]) == 1


def test_tv02_pure_silence_settles_empty_with_zero_clips(tmp_path: Path) -> None:
    """TV-02: Pure-silence 60s WAV decodes cleanly but settles as empty with zero clips."""
    silence_wav = _synth_silence_wav(duration_sec=60.0)

    with _build_app_client(tmp_path) as client:
        voice_id = _create_voice(client, "Silence Test Voice")
        headers = {"X-Tenant-Id": "tenant_tw"}

        upload_resp = client.post(
            f"/api/voices/{voice_id}/long-audio-imports",
            headers=headers,
            files={"media_file": ("silence_60s.wav", silence_wav, "audio/wav")},
            data={"asr_provider": "mock"},
        )
        assert upload_resp.status_code == 202, upload_resp.text
        _await_import(client, upload_resp.json()["import_id"])

        list_resp = client.get(f"/api/voices/{voice_id}/long-audio-imports", headers=headers)
        imp = list_resp.json()["imports"][0]
        assert imp["status"] == "empty"
        assert imp["error_code"] == "CORPUS_NO_SPEECH_SEGMENTS"
        assert imp["total_clips"] == 0

        samples_resp = client.get(f"/api/voices/{voice_id}/samples", headers=headers)
        assert samples_resp.status_code == 200
        assert samples_resp.json()["samples"] == []


def test_tv03_negative_gates_bad_mime_oversize_low_conf_and_short_snapshot(
    tmp_path: Path,
) -> None:
    """TV-03: Bad MIME, oversize, low-confidence ASR downgrade, and <60s freeze fail fast."""
    low_conf_asr = AsrRouter(
        default_provider="mock",
        providers={"mock": MockAsrProvider(default_confidence=0.61)},
    )
    short_wav = _synth_multi_segment_wav(num_segments=4, segment_sec=5.0, pause_sec=1.0)

    with _build_app_client(
        tmp_path,
        asr_router=low_conf_asr,
        max_import_bytes=len(short_wav) + 1024,
        min_import_duration_sec=10.0,
        min_snapshot_duration_sec=60.0,
    ) as client:
        voice_id = _create_voice(client, "Negative Gate Voice")
        headers = {"X-Tenant-Id": "tenant_tw"}

        # 1. Unsupported MIME rejected fail-fast (422)
        bad_mime = client.post(
            f"/api/voices/{voice_id}/long-audio-imports",
            headers=headers,
            files={"media_file": ("doc.pdf", b"%PDF-1.7 fake", "application/pdf")},
        )
        assert bad_mime.status_code == 422
        assert bad_mime.json()["error_code"] == "IMPORT_FORMAT_UNSUPPORTED"

        # 2. Oversize upload rejected fail-fast (413)
        oversize = client.post(
            f"/api/voices/{voice_id}/long-audio-imports",
            headers=headers,
            files={"media_file": ("huge.wav", b"0" * (len(short_wav) + 4096), "audio/wav")},
        )
        assert oversize.status_code == 413
        assert oversize.json()["error_code"] == "IMPORT_TOO_LARGE"

        # 3. Low-confidence ASR (0.61 < 0.75) downgrades auto_approved -> needs_review
        up = client.post(
            f"/api/voices/{voice_id}/long-audio-imports",
            headers=headers,
            files={"media_file": ("short_24s.wav", short_wav, "audio/wav")},
            data={"asr_provider": "mock"},
        )
        assert up.status_code == 202
        imp_id = up.json()["import_id"]
        _await_import(client, imp_id)

        st = client.get(f"/api/voices/{voice_id}/long-audio-imports", headers=headers).json()[
            "imports"
        ][0]["status"]
        assert st == "ok"

        needs_review = client.get(
            f"/api/voices/{voice_id}/samples?review_status=needs_review&source_import_id={imp_id}",
            headers=headers,
        ).json()["samples"]
        assert len(needs_review) >= 3
        assert all(s["review_status"] == "needs_review" for s in needs_review)

        # Approve them (< 60s total) -> snapshot freeze must reject with 422 CORPUS_INSUFFICIENT_DURATION
        client.post(
            f"/api/voices/{voice_id}/samples/bulk-review",
            headers=headers,
            json={"source_import_id": imp_id, "target_status": "approved"},
        )
        snap_short = client.post(
            f"/api/voices/{voice_id}/corpus-snapshots",
            headers=headers,
            json={"include_prompt_bank": False},
        )
        assert snap_short.status_code == 422
        assert snap_short.json()["error_code"] == "CORPUS_INSUFFICIENT_DURATION"

        # Blank transcript on approved clip -> 422 CORPUS_TRANSCRIPT_EMPTY
        first_sample_id = needs_review[0]["sample_id"]
        client.patch(
            f"/api/voices/{voice_id}/samples/{first_sample_id}",
            headers=headers,
            json={"transcript": "   ", "review_status": "approved"},
        )
        snap_blank = client.post(
            f"/api/voices/{voice_id}/corpus-snapshots",
            headers=headers,
            json={"include_prompt_bank": False},
        )
        assert snap_blank.status_code == 422
        assert snap_blank.json()["error_code"] == "CORPUS_TRANSCRIPT_EMPTY"


def test_fail_loud_no_silent_fallback_and_no_rawbase_asr(tmp_path: Path) -> None:
    """Verify zero silent fallback on missing silero-vad / faster-whisper / unknown ASR & timeouts."""
    # 1. SileroOnnxSpeechSlicer fails loud when onnxruntime/model absent
    slicer = SileroOnnxSpeechSlicer(model_path=tmp_path / "nonexistent.onnx")
    with pytest.raises(RawTTSError) as exc_info:
        slicer.detect_speech_intervals(np.zeros(16000, dtype=np.float32), 16000)
    assert exc_info.value.code == ErrorCode.PROVIDER_BACKEND_UNSUPPORTED

    # 2. AsrRouter rejects retired rawbase llmserver-asr assumption
    router = AsrRouter()
    with pytest.raises(RawTTSError) as exc_asr:
        router.resolve("llmserver-asr")
    assert exc_asr.value.code == ErrorCode.PROVIDER_BACKEND_UNSUPPORTED

    # 3. Default faster-whisper fails loud when package absent (zero silent fallback to mock)
    dummy_wav = tmp_path / "clip.wav"
    dummy_wav.write_bytes(_synth_silence_wav(1.0))
    with pytest.raises(RawTTSError) as exc_fw:
        asyncio.run(router.transcribe_batch([dummy_wav], provider_name="faster-whisper"))
    assert exc_fw.value.code == ErrorCode.ASR_PROVIDER_UNAVAILABLE

    # 4. Timeout returns OutcomeClass.INDETERMINATE
    class _SlowProvider:
        name = "slow"

        async def transcribe_clip(
            self,
            wav_path: Path,
            *,
            initial_prompt: str = "",
            enable_diarization: bool = False,
        ) -> TranscriptResult:
            _ = (wav_path, initial_prompt, enable_diarization)
            await asyncio.sleep(0.5)
            return TranscriptResult(transcript="late", confidence=0.9, provider="slow")

    slow_router = AsrRouter(
        default_provider="slow",
        providers={"slow": _SlowProvider()},
        per_clip_timeout_sec=0.05,
    )
    with pytest.raises(RawTTSError) as exc_to:
        asyncio.run(slow_router.transcribe_batch([dummy_wav]))
    assert exc_to.value.code == ErrorCode.PROVIDER_TIMEOUT_INDETERMINATE
    assert exc_to.value.outcome == OutcomeClass.INDETERMINATE


def test_backward_compatibility_with_prompt_bank_and_val_split_export(
    tmp_path: Path,
) -> None:
    """Existing 8-prompt bank recordings coexist with long-audio slices and >=20 clips emit val JSONL."""
    wav_22 = _synth_multi_segment_wav(num_segments=22, segment_sec=3.5, pause_sec=0.8)
    prompt_wav = _synth_multi_segment_wav(num_segments=1, segment_sec=2.0, pause_sec=0.3)

    with _build_app_client(tmp_path) as client:
        voice_id = _create_voice(client, "Hybrid Prompt + Corpus Voice")
        headers = {"X-Tenant-Id": "tenant_tw"}

        # Upload 1 guided prompt sample via existing Phase 1 / prompt-bank route
        p_resp = client.post(
            f"/api/voices/{voice_id}/samples",
            headers=headers,
            files={"reference_audio": ("p01.wav", prompt_wav, "audio/wav")},
            data={
                "prompt_id": PROMPT_SET_V1[0].prompt_id,
                "transcript": "這是八句引導錄音的第一句。",
                "set_primary": "true",
            },
        )
        assert p_resp.status_code == 200, p_resp.text
        assert p_resp.json()["sample"]["review_status"] == "approved"
        assert p_resp.json()["sample"]["source_import_id"] is None

        # Import 22-segment long audio
        up = client.post(
            f"/api/voices/{voice_id}/long-audio-imports",
            headers=headers,
            files={"media_file": ("long_22.wav", wav_22, "audio/wav")},
            data={"asr_provider": "mock"},
        )
        assert up.status_code == 202
        imp_id = up.json()["import_id"]
        _await_import(client, imp_id)

        st = client.get(f"/api/voices/{voice_id}/long-audio-imports", headers=headers).json()[
            "imports"
        ][0]["status"]
        assert st == "ok"

        # Existing GET /samples preserves completed_prompts == 1 and includes both prompt + slices
        all_samples_resp = client.get(f"/api/voices/{voice_id}/samples", headers=headers).json()
        assert all_samples_resp["completed_prompts"] == 1
        assert len(all_samples_resp["samples"]) >= 23

        # Freeze including prompt bank -> >= 20 clips triggers voxcpm_val.jsonl (90/10 split)
        snap_resp = client.post(
            f"/api/voices/{voice_id}/corpus-snapshots",
            headers=headers,
            json={"include_prompt_bank": True, "val_split_ratio": 0.1},
        )
        assert snap_resp.status_code == 201, snap_resp.text
        snap_data = snap_resp.json()
        assert snap_data["snapshot"]["exporters"]["voxcpm_val_jsonl"] is not None
        assert "voxcpm_val_jsonl" in snap_data["signed_urls"]
        val_lines = client.get(snap_data["signed_urls"]["voxcpm_val_jsonl"]).text.strip().splitlines()
        train_lines = client.get(snap_data["signed_urls"]["voxcpm_train_jsonl"]).text.strip().splitlines()
        assert len(val_lines) >= 2
        assert len(train_lines) + len(val_lines) == snap_data["snapshot"]["clip_count"]

        # Filtering by source_import_id returns only slices from imp_id
        only_imp = client.get(
            f"/api/voices/{voice_id}/samples?source_import_id={imp_id}",
            headers=headers,
        ).json()["samples"]
        assert all(s["source_import_id"] == imp_id for s in only_imp)
        assert len(only_imp) == snap_data["snapshot"]["clip_count"] - 1


def test_qc_rejects_low_snr_and_clipped_slices() -> None:
    """Negative control: CorpusClipScorer rejects noisy (<18 dB SNR) and clipped slices."""
    scorer = CorpusClipScorer()
    sr = 48000
    t = np.arange(int(4.0 * sr), dtype=np.float64) / sr
    rng = np.random.default_rng(7)

    # Low SNR (~10 dB) clip
    noisy = 0.06 * rng.standard_normal(len(t)) + 0.20 * np.sin(2.0 * np.pi * 220.0 * t)
    noisy_clip = SlicedClip(
        index=1, start_ms=0, end_ms=4000, duration_sec=4.0, sample_rate=sr, wav_bytes=_encode_wav(noisy, sr)
    )
    res_noisy = scorer.score_clip(noisy_clip)
    assert res_noisy.review_status == SampleReviewStatus.REJECTED
    assert res_noisy.rejection_reason is not None and "AUDIO_LOW_SNR" in res_noisy.rejection_reason

    # Consecutive full-scale clipped slice
    clipped = 0.2 * np.sin(2.0 * np.pi * 220.0 * t)
    clipped[1000:1020] = 1.0
    clipped_clip = SlicedClip(
        index=2, start_ms=0, end_ms=4000, duration_sec=4.0, sample_rate=sr, wav_bytes=_encode_wav(clipped, sr)
    )
    res_clipped = scorer.score_clip(clipped_clip)
    assert res_clipped.review_status == SampleReviewStatus.REJECTED
    assert res_clipped.rejection_reason == "AUDIO_CLIPPED"


def test_faster_whisper_decodes_wav_to_16k_float32_ndarray_without_pyav(tmp_path: Path) -> None:
    """FasterWhisperAsrProvider passes a 1D 16kHz float32 ndarray (not path) to model.transcribe."""
    from types import SimpleNamespace

    from app.corpus.asr import FasterWhisperAsrProvider, WHISPER_SAMPLE_RATE

    sr = 24000
    duration_sec = 1.5
    t = np.arange(int(duration_sec * sr), dtype=np.float64) / sr
    tone = 0.25 * np.sin(2.0 * np.pi * 440.0 * t)
    wav_path = tmp_path / "sample_24k.wav"
    wav_path.write_bytes(_encode_wav(tone, sr))

    captured: dict[str, object] = {}

    class _FakeWhisperModel:
        def transcribe(
            self,
            audio: object,
            *,
            language: str,
            initial_prompt: str,
            vad_filter: bool,
        ) -> tuple[list[SimpleNamespace], SimpleNamespace]:
            captured["audio"] = audio
            captured["language"] = language
            captured["initial_prompt"] = initial_prompt
            captured["vad_filter"] = vad_filter
            return (
                [SimpleNamespace(text="今天台北天氣晴朗。", avg_logprob=-0.12)],
                SimpleNamespace(language="zh"),
            )

    provider = FasterWhisperAsrProvider(model_size="tiny", device="cpu", compute_type="int8")
    provider._model = _FakeWhisperModel()

    result = provider._transcribe_sync(wav_path, "繁體中文測試提示")

    audio = captured["audio"]
    assert isinstance(audio, np.ndarray)
    assert not isinstance(audio, (str, Path))
    assert audio.ndim == 1
    assert audio.dtype == np.float32
    expected_samples = int(duration_sec * WHISPER_SAMPLE_RATE)
    assert abs(audio.shape[0] - expected_samples) <= 320
    assert float(np.max(np.abs(audio))) > 0.15
    assert float(np.max(np.abs(audio))) <= 1.0
    assert captured["language"] == "zh"
    assert captured["vad_filter"] is False
    assert result.transcript == "今天台北天氣晴朗。"
    assert result.language == "zh-TW"
    assert result.provider == "faster-whisper"
    assert result.confidence > 0.85

    # Negative control: invalid/corrupt file fails loud with ASR_PROVIDER_UNAVAILABLE
    bad_wav = tmp_path / "corrupt.wav"
    bad_wav.write_bytes(b"not-a-valid-wav-payload")
    with pytest.raises(RawTTSError) as exc_bad:
        provider._transcribe_sync(bad_wav, "")
    assert exc_bad.value.code == ErrorCode.ASR_PROVIDER_UNAVAILABLE
    assert exc_bad.value.outcome == OutcomeClass.FAILED
