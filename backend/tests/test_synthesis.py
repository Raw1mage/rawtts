"""Deterministic unit tests for A2 TW Normalizer, Providers, DeckBatch, and SynthesisFacade."""

from __future__ import annotations

import io
import json
import zipfile
from pathlib import Path

import httpx
import pytest

from app.errors import ErrorCode, OutcomeClass, RawTTSError
from app.models import JobStatus, LanguageTag, ProviderName, VoiceProfile, VoiceStatus
from app.storage import StorageConfig, create_storage_bundle
from app.synthesis import (
    DeckBatchService,
    DginfraBatchProvider,
    HttpWorkerProvider,
    InferenceRouter,
    MockInferenceProvider,
    SlideInput,
    SpeechSegment,
    SynthesisFacade,
    TaiwanTextNormalizer,
    VgpumcpSlotProvider,
)
from app.synthesis.providers.router import inspect_wav_bytes


def test_taiwan_text_normalizer_tv03_and_precedence() -> None:
    norm = TaiwanTextNormalizer()

    # TV-03
    res = norm.normalize(
        "2026/12/09 這個 PR 的 API latency 大概 200ms [0.5s] 請 review",
        voice_dict={"PR": "P-R", "API": "A-P-I"},
        dict_overrides={"API": "自訂A-P-I", "review": "檢視"},
    )
    assert res.outcome == OutcomeClass.OK
    assert res.total_pause_ms == 500
    assert "二零二六年十二月九日" in res.normalized_text
    assert "P-R" in res.normalized_text
    assert "自訂A-P-I" in res.normalized_text
    assert "二百毫秒" in res.normalized_text
    assert "檢視" in res.normalized_text
    assert [s.kind for s in res.segments] == ["text", "pause", "text"]
    assert res.segments[1].pause_ms == 500

    # ROC year, currency, percentage, TW polyphone, clamped pause
    res2 = norm.normalize("115年 NT$1,200 成長 35.5% 垃圾分類 [99.0s] 完成")
    assert "一百一十五年" in res2.normalized_text
    assert "新台幣一千二百元" in res2.normalized_text
    assert "百分之三十五點五" in res2.normalized_text
    assert "勒瑟" in res2.normalized_text
    assert res2.total_pause_ms == 5000

    # Empty / pause-only -> EMPTY
    empty_res = norm.normalize("   [0.5s]   ")
    assert empty_res.outcome == OutcomeClass.EMPTY
    assert empty_res.segments == []


@pytest.mark.asyncio
async def test_providers_mock_http_and_fail_fast_no_fallback() -> None:
    mock = MockInferenceProvider()
    health = await mock.warmup()
    assert health.healthy is True

    short_pause = await mock.synthesize(
        [SpeechSegment(kind="text", text="測試"), SpeechSegment(kind="pause", pause_ms=500)]
    )
    long_pause = await mock.synthesize(
        [SpeechSegment(kind="text", text="測試"), SpeechSegment(kind="pause", pause_ms=2000)]
    )
    assert short_pause.outcome == OutcomeClass.OK
    assert short_pause.sample_rate == 24000
    assert abs((long_pause.duration_sec - short_pause.duration_sec) - 1.5) < 0.05

    # HttpWorkerProvider against mocked transport
    def _ok_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/health":
            return httpx.Response(200, json={"status": "ok"})
        if request.url.path == "/warmup":
            return httpx.Response(200, json={"warmed": True})
        if request.url.path == "/synthesize":
            return httpx.Response(200, content=short_pause.wav_bytes)
        return httpx.Response(404)

    http_ok = HttpWorkerProvider(
        "http://worker.local",
        transport=httpx.MockTransport(_ok_handler),
    )
    assert (await http_ok.warmup()).healthy is True
    http_audio = await http_ok.synthesize([SpeechSegment(kind="text", text="哈囉")])
    assert http_audio.provider == ProviderName.HTTP_WORKER
    assert http_audio.sha256 == short_pause.sha256

    # HttpWorkerProvider timeout -> PROVIDER_TIMEOUT_INDETERMINATE
    def _timeout_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("GPU timed out", request=request)

    http_timeout = HttpWorkerProvider(
        "http://worker.local",
        transport=httpx.MockTransport(_timeout_handler),
    )
    with pytest.raises(RawTTSError) as to_err:
        await http_timeout.synthesize([SpeechSegment(kind="text", text="逾時")])
    assert to_err.value.code == ErrorCode.PROVIDER_TIMEOUT_INDETERMINATE
    assert to_err.value.outcome == OutcomeClass.INDETERMINATE

    # dginfra-batch and vgpumcp-slot fail fast without silent fallback
    router = InferenceRouter(
        default_provider=ProviderName.MOCK,
        providers={
            ProviderName.MOCK: mock,
            ProviderName.HTTP_WORKER: HttpWorkerProvider(""),
            ProviderName.DG_INFRA_BATCH: DginfraBatchProvider(s3_bucket=""),
            ProviderName.VGPUMCP_SLOT: VgpumcpSlotProvider(),
        },
    )
    with pytest.raises(RawTTSError) as dg_err:
        await router.synthesize(
            [SpeechSegment(kind="text", text="測試")],
            provider=ProviderName.DG_INFRA_BATCH,
        )
    assert dg_err.value.code == ErrorCode.PROVIDER_UNAVAILABLE

    with pytest.raises(RawTTSError) as vgpu_err:
        await router.synthesize(
            [SpeechSegment(kind="text", text="測試")],
            provider=ProviderName.VGPUMCP_SLOT,
        )
    assert vgpu_err.value.code == ErrorCode.PROVIDER_BACKEND_UNSUPPORTED


@pytest.mark.asyncio
async def test_synthesis_facade_and_deck_batch_e2e(tmp_path: Path) -> None:
    cfg = StorageConfig.from_env(
        {
            "RAWTTS_DATA_DIR": str(tmp_path),
            "RAWTTS_SIGNING_SECRET": "test-a2-signing-secret-0123456789",
        }
    )
    bundle = create_storage_bundle(cfg)
    await bundle.voice_repo.initialize()
    await bundle.job_repo.initialize()

    voice = VoiceProfile(
        voice_id="voice_pincy_lecture_v1",
        tenant_id="tenant_tw",
        display_name="Pincy Lecture",
        language_tags=[LanguageTag.ZH_TW, LanguageTag.ZH_TW_EN_MIX],
        status=VoiceStatus.PREVIEW_READY,
        release_version=0,
        pronunciation_dict={"MCP": "M-C-P"},
    )
    await bundle.voice_repo.create_voice(voice)

    facade = SynthesisFacade(bundle.voice_repo, bundle.job_repo, bundle.blob_store)

    # PREVIEW_READY cannot run normal synthesis, but can run preview=True
    with pytest.raises(RawTTSError) as unpub_err:
        await facade.synthesize_single(voice.voice_id, "tenant_tw", "大家好")
    assert unpub_err.value.code == ErrorCode.VOICE_NOT_PUBLISHED

    preview_res = await facade.synthesize_single(
        voice.voice_id, "tenant_tw", "大家好 [0.5s] 這是預覽", preview=True
    )
    assert preview_res.outcome == OutcomeClass.OK
    assert preview_res.audio_url.startswith("/blobs/")
    assert preview_res.duration_sec > 0.5

    # Promote to PUBLISHED and run TV-04 deck batch
    voice.status = VoiceStatus.PUBLISHED
    voice.release_version = 1
    await bundle.voice_repo.update_voice(voice)

    progress_events: list[tuple[str, int]] = []

    async def _on_progress(job) -> None:
        progress_events.append((job.status.value, job.progress_seq))

    slides = [
        SlideInput(slide_id="P01", text="大家好，歡迎來到今天的系統架構課程。", pause_after_ms=400),
        SlideInput(slide_id="P02", text="這個模組透過 MCP 協議跟後端串接。", pause_after_ms=400),
        SlideInput(slide_id="P03", text="謝謝大家，我們下堂課見。", pause_after_ms=300),
    ]
    batch_res = await facade.synthesize_deck(
        voice.voice_id,
        "tenant_tw",
        slides,
        on_progress=_on_progress,
    )
    assert batch_res.outcome == OutcomeClass.OK
    assert batch_res.job.status == JobStatus.OK
    assert batch_res.job.completed_items == 3
    assert len(batch_res.job.items) == 3
    assert batch_res.job.archive_url is not None and batch_res.job.archive_url.startswith("/blobs/")
    assert progress_events[0][0] == "queued"
    assert progress_events[-1][0] == "ok"

    # Verify signed WAV, SRT, and ZIP archive contents (zero Base64)
    for item in batch_res.job.items:
        assert item.audio_url.startswith("/blobs/")
        assert item.srt_url is not None and item.srt_url.startswith("/blobs/")
        wav_key = bundle.blob_store.verify_token(item.audio_url.removeprefix("/blobs/"))
        wav_bytes, _ = await bundle.blob_store.get_blob(wav_key)
        dur, sr = inspect_wav_bytes(wav_bytes)
        assert abs(dur - item.duration_sec) < 0.01
        assert sr == item.sample_rate

        srt_key = bundle.blob_store.verify_token(item.srt_url.removeprefix("/blobs/"))
        srt_bytes, _ = await bundle.blob_store.get_blob(srt_key)
        srt_text = srt_bytes.decode("utf-8")
        assert "00:00:00,000 --> " in srt_text

    zip_key = bundle.blob_store.verify_token(batch_res.job.archive_url.removeprefix("/blobs/"))
    zip_bytes, _ = await bundle.blob_store.get_blob(zip_key)
    with zipfile.ZipFile(io.BytesIO(zip_bytes), "r") as zf:
        names = set(zf.namelist())
        assert "manifest.json" in names
        assert {"slides/P01.wav", "slides/P01.srt", "slides/P02.wav", "slides/P03.wav"} <= names
        manifest = json.loads(zf.read("manifest.json").decode("utf-8"))
        assert manifest["item_count"] == 3

    # Verify persisted job in JobRepository
    persisted = await bundle.job_repo.get_job(batch_res.job.job_id, tenant_id="tenant_tw")
    assert persisted is not None
    assert persisted.status == JobStatus.OK
    assert persisted.progress_seq >= 5
