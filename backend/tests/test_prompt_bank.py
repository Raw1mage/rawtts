"""Tests for 8-prompt Taiwanese Mandarin recording bank, corpus manifest, and style synthesis."""

from __future__ import annotations

import io
import wave
from pathlib import Path
from typing import Any

import numpy as np
from fastapi.testclient import TestClient

from app.main import create_app
from app.models import ProviderName
from app.storage import StorageConfig
from app.synthesis.providers.router import InferenceRouter
from app.voices.prompt_sets import PROMPT_SET_V1, PROMPT_SET_VERSION


def _synth_pcm16_wav(
    duration_sec: float = 1.2,
    *,
    sample_rate: int = 24000,
    freq_hz: float = 220.0,
    speech_amp: float = 0.25,
    noise_amp: float = 0.001,
) -> bytes:
    """Generate deterministic speech-like PCM16 WAV with quiet tail for SNR gate."""
    total = int(duration_sec * sample_rate)
    t = np.arange(total, dtype=np.float64) / sample_rate
    rng = np.random.default_rng(int(freq_hz))
    signal = noise_amp * rng.standard_normal(total)
    speech_end = int(total * 0.8)
    signal[:speech_end] += speech_amp * np.sin(2.0 * np.pi * freq_hz * t[:speech_end])
    pcm16 = np.round(np.clip(signal, -1.0, 1.0) * 32767.0).astype("<i2")
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(pcm16.tobytes())
    return buf.getvalue()


def _build_client(tmp_path: Path) -> TestClient:
    cfg = StorageConfig.from_env(
        {
            "RAWTTS_DATA_DIR": str(tmp_path),
            "RAWTTS_SIGNING_SECRET": "test-prompt-bank-secret-0123456789",
        }
    )
    app = create_app(
        storage_config=cfg,
        default_provider=ProviderName.MOCK,
        api_token="",
    )
    return TestClient(app)


def _create_draft_voice(client: TestClient, name: str = "Taiwan Studio Voice") -> str:
    resp = client.post(
        "/api/voices",
        headers={"X-Tenant-Id": "tenant_tw"},
        json={
            "display_name": name,
            "language_tags": ["zh-TW", "zh-TW-en-mix"],
            "style_tags": ["neutral"],
        },
    )
    assert resp.status_code == 201, resp.text
    data = resp.json()
    assert data["status"] == "DRAFT"
    return str(data["voice_id"])


def test_get_prompt_sets_no_route_collision(tmp_path: Path) -> None:
    with _build_client(tmp_path) as client:
        resp = client.get("/api/voices/prompt-sets")
        assert resp.status_code == 200, resp.text
        payload = resp.json()
        assert payload["version"] == PROMPT_SET_VERSION
        assert len(payload["prompts"]) == 8
        assert payload["prompts"][0]["prompt_id"] == "p01_neutral"
        assert payload["prompts"][0]["style_tag"] == "neutral"
        assert payload["prompts"][7]["prompt_id"] == "p08_enthusiastic_summary"
        assert [p["prompt_id"] for p in payload["prompts"]] == [
            p.prompt_id for p in PROMPT_SET_V1
        ]


def test_prompt_bank_upload_primary_and_idempotent_rerecord(tmp_path: Path) -> None:
    with _build_client(tmp_path) as client:
        voice_id = _create_draft_voice(client)

        # 1. Record Prompt 1 -> unlocks PREVIEW_READY and sets primary
        wav_p1 = _synth_pcm16_wav(1.2, freq_hz=220.0)
        resp1 = client.post(
            f"/api/voices/{voice_id}/samples",
            headers={"X-Tenant-Id": "tenant_tw"},
            data={
                "prompt_id": "p01_neutral",
                "transcript": PROMPT_SET_V1[0].script,
            },
            files={"reference_audio": ("p01.wav", wav_p1, "audio/wav")},
        )
        assert resp1.status_code == 200, resp1.text
        body1 = resp1.json()
        assert body1["completed_prompts"] == 1
        assert body1["total_prompts"] == 8
        assert body1["sample"]["prompt_id"] == "p01_neutral"
        assert body1["sample"]["style_tag"] == "neutral"
        assert body1["sample"]["title"] == "基準中性聲線"
        assert body1["sample"]["is_primary"] is True
        assert body1["sample"]["audio_url"].startswith("/blobs/")
        assert body1["voice"]["status"] == "PREVIEW_READY"
        assert body1["voice"]["ref_transcript"] == PROMPT_SET_V1[0].script
        sample1_id = body1["sample"]["sample_id"]

        # 2. Record Prompt 5 -> adds presentation style without overwriting primary
        wav_p5 = _synth_pcm16_wav(1.4, freq_hz=330.0)
        resp5 = client.post(
            f"/api/voices/{voice_id}/samples",
            headers={"X-Tenant-Id": "tenant_tw"},
            data={
                "prompt_id": "p05_presentation",
                "transcript": PROMPT_SET_V1[4].script,
                "set_primary": "false",
            },
            files={"reference_audio": ("p05.wav", wav_p5, "audio/wav")},
        )
        assert resp5.status_code == 200, resp5.text
        body5 = resp5.json()
        assert body5["completed_prompts"] == 2
        assert body5["sample"]["style_tag"] == "presentation"
        assert body5["sample"]["is_primary"] is False
        assert body5["voice"]["ref_transcript"] == PROMPT_SET_V1[0].script

        # 3. Re-record Prompt 1 -> replaces in place without duplicate rows, keeps primary
        wav_p1_v2 = _synth_pcm16_wav(1.3, freq_hz=240.0)
        updated_script = "大家好，這是重新錄製的基準中性聲線範本。"
        resp1_v2 = client.post(
            f"/api/voices/{voice_id}/samples",
            headers={"X-Tenant-Id": "tenant_tw"},
            data={
                "prompt_id": "p01_neutral",
                "transcript": updated_script,
            },
            files={"reference_audio": ("p01_v2.wav", wav_p1_v2, "audio/wav")},
        )
        assert resp1_v2.status_code == 200, resp1_v2.text
        body1_v2 = resp1_v2.json()
        assert body1_v2["completed_prompts"] == 2
        assert body1_v2["sample"]["is_primary"] is True
        assert body1_v2["sample"]["sample_id"] != sample1_id
        assert body1_v2["voice"]["ref_transcript"] == updated_script

        list_resp = client.get(
            f"/api/voices/{voice_id}/samples",
            headers={"X-Tenant-Id": "tenant_tw"},
        )
        assert list_resp.status_code == 200, list_resp.text
        list_data = list_resp.json()
        assert list_data["completed_prompts"] == 2
        assert list_data["total_prompts"] == 8
        assert len(list_data["samples"]) == 2
        assert list_data["total_duration_sec"] > 2.0


def test_primary_promotion_delete_fallback_and_corpus_manifest(tmp_path: Path) -> None:
    with _build_client(tmp_path) as client:
        voice_id = _create_draft_voice(client, "Corpus Voice")

        r1 = client.post(
            f"/api/voices/{voice_id}/samples",
            headers={"X-Tenant-Id": "tenant_tw"},
            data={"prompt_id": "p01_neutral", "transcript": PROMPT_SET_V1[0].script},
            files={"reference_audio": ("p01.wav", _synth_pcm16_wav(1.0, freq_hz=200.0), "audio/wav")},
        ).json()
        r5 = client.post(
            f"/api/voices/{voice_id}/samples",
            headers={"X-Tenant-Id": "tenant_tw"},
            data={"prompt_id": "p05_presentation", "transcript": PROMPT_SET_V1[4].script},
            files={"reference_audio": ("p05.wav", _synth_pcm16_wav(1.1, freq_hz=310.0), "audio/wav")},
        ).json()
        s1_id = r1["sample"]["sample_id"]
        s5_id = r5["sample"]["sample_id"]

        # Promote Prompt 5 to primary
        promo = client.post(
            f"/api/voices/{voice_id}/samples/{s5_id}/primary",
            headers={"X-Tenant-Id": "tenant_tw"},
        )
        assert promo.status_code == 200, promo.text
        promo_data = promo.json()
        assert promo_data["sample"]["is_primary"] is True
        assert promo_data["voice"]["ref_transcript"] == PROMPT_SET_V1[4].script

        # Check corpus-manifest schema, sha256, and signed audio_url download
        manifest_resp = client.get(
            f"/api/voices/{voice_id}/corpus-manifest",
            headers={"X-Tenant-Id": "tenant_tw"},
        )
        assert manifest_resp.status_code == 200, manifest_resp.text
        manifest = manifest_resp.json()
        assert manifest["schema_version"] == "rawtts-corpus-v1"
        assert manifest["voice_id"] == voice_id
        assert manifest["display_name"] == "Corpus Voice"
        assert manifest["prompt_set_version"] == "v1"
        assert manifest["completed_prompts"] == 2
        assert manifest["total_prompts"] == 8
        assert len(manifest["items"]) == 2
        for item in manifest["items"]:
            assert len(item["sha256"]) == 64
            dl = client.get(item["audio_url"])
            assert dl.status_code == 200
            assert dl.content[:4] == b"RIFF"

        # Delete current primary (Prompt 5) -> auto-promotes p01_neutral
        del5 = client.delete(
            f"/api/voices/{voice_id}/samples/{s5_id}",
            headers={"X-Tenant-Id": "tenant_tw"},
        )
        assert del5.status_code == 200, del5.text
        assert del5.json() == {"deleted": True, "sample_id": s5_id, "remaining_count": 1}

        voice_after = client.get(
            f"/api/voices/{voice_id}",
            headers={"X-Tenant-Id": "tenant_tw"},
        ).json()
        assert voice_after["ref_transcript"] == PROMPT_SET_V1[0].script

        # Delete last sample
        del1 = client.delete(
            f"/api/voices/{voice_id}/samples/{s1_id}",
            headers={"X-Tenant-Id": "tenant_tw"},
        )
        assert del1.status_code == 200
        assert del1.json()["remaining_count"] == 0


def test_synthesize_preview_routes_selected_sample_id(
    tmp_path: Path, monkeypatch: Any
) -> None:
    captured: list[dict[str, Any]] = []
    orig_synthesize = InferenceRouter.synthesize

    async def _spy_synthesize(
        self: InferenceRouter,
        segments: Any,
        *,
        ref_audio_bytes: bytes | None = None,
        ref_transcript: str | None = None,
        **kwargs: Any,
    ) -> Any:
        captured.append(
            {
                "ref_audio_bytes": ref_audio_bytes,
                "ref_transcript": ref_transcript,
            }
        )
        return await orig_synthesize(
            self,
            segments,
            ref_audio_bytes=ref_audio_bytes,
            ref_transcript=ref_transcript,
            **kwargs,
        )

    monkeypatch.setattr(InferenceRouter, "synthesize", _spy_synthesize)

    with _build_client(tmp_path) as client:
        voice_id = _create_draft_voice(client, "Style Synth Voice")

        r1 = client.post(
            f"/api/voices/{voice_id}/samples",
            headers={"X-Tenant-Id": "tenant_tw"},
            data={"prompt_id": "p01_neutral", "transcript": "中性基準逐字稿"},
            files={"reference_audio": ("p01.wav", _synth_pcm16_wav(1.0, freq_hz=210.0), "audio/wav")},
        ).json()
        r7 = client.post(
            f"/api/voices/{voice_id}/samples",
            headers={"X-Tenant-Id": "tenant_tw"},
            data={"prompt_id": "p07_question_contrast", "transcript": "疑問反問逐字稿"},
            files={"reference_audio": ("p07.wav", _synth_pcm16_wav(1.5, freq_hz=370.0), "audio/wav")},
        ).json()
        s7_id = r7["sample"]["sample_id"]
        s7_bytes = client.get(r7["sample"]["audio_url"]).content

        # Synthesize with sample_id=s7_id -> must route s7 audio & transcript
        synth_resp = client.post(
            "/api/synthesize/preview",
            headers={"X-Tenant-Id": "tenant_tw"},
            json={
                "voice_id": voice_id,
                "text": "你真的以為這樣就結束了嗎？",
                "sample_id": s7_id,
            },
        )
        assert synth_resp.status_code == 200, synth_resp.text
        synth_data = synth_resp.json()
        assert synth_data["sample_id"] == s7_id
        assert len(captured) == 1
        assert captured[0]["ref_transcript"] == "疑問反問逐字稿"
        assert captured[0]["ref_audio_bytes"] == s7_bytes

        # Default synthesis without sample_id -> routes primary (p01_neutral)
        synth_default = client.post(
            "/api/synthesize/preview",
            headers={"X-Tenant-Id": "tenant_tw"},
            json={
                "voice_id": voice_id,
                "text": "這是預設基準聲線測試。",
            },
        )
        assert synth_default.status_code == 200, synth_default.text
        assert "sample_id" not in synth_default.json()
        assert captured[1]["ref_transcript"] == "中性基準逐字稿"
        assert captured[1]["ref_audio_bytes"] == client.get(r1["sample"]["audio_url"]).content

        # Unknown sample_id -> 404 VOICE_NOT_FOUND
        bad_resp = client.post(
            "/api/synthesize/preview",
            headers={"X-Tenant-Id": "tenant_tw"},
            json={
                "voice_id": voice_id,
                "text": "測試不存在的 sample_id。",
                "sample_id": "smp_does_not_exist",
            },
        )
        assert bad_resp.status_code == 404
        assert bad_resp.json()["error_code"] == "VOICE_NOT_FOUND"


def test_mcp_lists_published_voices_with_samples_and_synthesizes_by_sample_id(
    tmp_path: Path, monkeypatch: Any
) -> None:
    import json
    from unittest.mock import ANY

    captured: list[dict[str, Any]] = []
    orig_synthesize = InferenceRouter.synthesize

    async def _spy_synthesize(
        self: InferenceRouter,
        segments: Any,
        *,
        ref_audio_bytes: bytes | None = None,
        ref_transcript: str | None = None,
        **kwargs: Any,
    ) -> Any:
        captured.append(
            {
                "ref_audio_bytes": ref_audio_bytes,
                "ref_transcript": ref_transcript,
                "quality_params": kwargs.get("quality_params"),
            }
        )
        return await orig_synthesize(
            self,
            segments,
            ref_audio_bytes=ref_audio_bytes,
            ref_transcript=ref_transcript,
            **kwargs,
        )

    monkeypatch.setattr(InferenceRouter, "synthesize", _spy_synthesize)

    cfg = StorageConfig.from_env(
        {
            "RAWTTS_DATA_DIR": str(tmp_path),
            "RAWTTS_SIGNING_SECRET": "test-mcp-prompt-bank-secret-0123456",
            "RAWTTS_BLOB_URL_PREFIX": "/rawtts/blobs",
            "RAWTTS_PUBLIC_BASE_URL": "https://cms.thesmart.cc",
        }
    )
    app = create_app(
        storage_config=cfg,
        default_provider=ProviderName.MOCK,
        api_token="",
    )
    with TestClient(app) as client:
        draft_id = _create_draft_voice(client, "Draft Voice")
        pub_id = _create_draft_voice(client, "Published Style Voice")

        r1 = client.post(
            f"/api/voices/{pub_id}/samples",
            headers={"X-Tenant-Id": "tenant_tw"},
            data={"prompt_id": "p01_neutral", "transcript": "中性基準樣本"},
            files={"reference_audio": ("p01.wav", _synth_pcm16_wav(1.0, freq_hz=210.0), "audio/wav")},
        ).json()
        r8 = client.post(
            f"/api/voices/{pub_id}/samples",
            headers={"X-Tenant-Id": "tenant_tw"},
            data={"prompt_id": "p08_enthusiastic_summary", "transcript": "振奮結語樣本"},
            files={"reference_audio": ("p08.wav", _synth_pcm16_wav(1.2, freq_hz=360.0), "audio/wav")},
        ).json()
        s8_id = r8["sample"]["sample_id"]
        assert r1["sample"]["audio_url"].startswith("https://cms.thesmart.cc/rawtts/blobs/")

        pub = client.post(f"/api/voices/{pub_id}/publish", headers={"X-Tenant-Id": "tenant_tw"})
        assert pub.status_code == 200, pub.text
        assert pub.json()["voice"]["status"] == "PUBLISHED"

        mcp_headers = {
            "Accept": "application/json, text/event-stream",
            "Content-Type": "application/json",
        }
        init_resp = client.post(
            "/mcp",
            headers=mcp_headers,
            json={
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2025-03-26",
                    "capabilities": {},
                    "clientInfo": {"name": "prompt-bank-mcp", "version": "1.0"},
                },
            },
        )
        assert init_resp.status_code == 200, init_resp.text
        session_headers = {**mcp_headers, "mcp-session-id": init_resp.headers["mcp-session-id"]}
        client.post(
            "/mcp",
            headers=session_headers,
            json={"jsonrpc": "2.0", "method": "notifications/initialized"},
        )

        # Default tts_list_voices returns PUBLISHED only and includes samples[]
        list_pub = client.post(
            "/mcp",
            headers=session_headers,
            json={
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/call",
                "params": {"name": "tts_list_voices", "arguments": {"tenant_id": "tenant_tw"}},
            },
        )
        assert list_pub.status_code == 200
        pub_payload = json.loads(list_pub.json()["result"]["content"][0]["text"])
        assert pub_payload["count"] == 1
        assert pub_payload["voices"][0]["voice_id"] == pub_id
        assert len(pub_payload["voices"][0]["samples"]) == 2
        assert {s["sample_id"] for s in pub_payload["voices"][0]["samples"]} == {
            r1["sample"]["sample_id"],
            s8_id,
        }

        # status="ALL" includes DRAFT voice as well
        list_all = client.post(
            "/mcp",
            headers=session_headers,
            json={
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {
                    "name": "tts_list_voices",
                    "arguments": {"tenant_id": "tenant_tw", "status": "ALL"},
                },
            },
        )
        all_payload = json.loads(list_all.json()["result"]["content"][0]["text"])
        assert {v["voice_id"] for v in all_payload["voices"]} == {draft_id, pub_id}

        # tts_synthesize with sample_id routes that sample and emits absolute HTTPS URL
        synth_resp = client.post(
            "/mcp",
            headers=session_headers,
            json={
                "jsonrpc": "2.0",
                "id": 4,
                "method": "tools/call",
                "params": {
                    "name": "tts_synthesize",
                    "arguments": {
                        "tenant_id": "tenant_tw",
                        "voice_id": pub_id,
                        "text": "外部 MCP 風格合成測試",
                        "sample_id": s8_id,
                    },
                },
            },
        )
        assert synth_resp.status_code == 200, synth_resp.text
        synth_payload = json.loads(synth_resp.json()["result"]["content"][0]["text"])
        assert synth_payload["sample_id"] == s8_id
        assert synth_payload["audio_url"].startswith("https://cms.thesmart.cc/rawtts/blobs/")
        assert captured[-1]["ref_transcript"] == "振奮結語樣本"

        # tts_synthesize_deck with sample_id routes that sample and emits absolute HTTPS URLs
        deck_resp = client.post(
            "/mcp",
            headers=session_headers,
            json={
                "jsonrpc": "2.0",
                "id": 5,
                "method": "tools/call",
                "params": {
                    "name": "tts_synthesize_deck",
                    "arguments": {
                        "tenant_id": "tenant_tw",
                        "voice_id": pub_id,
                        "sample_id": s8_id,
                        "slides": [
                            {"slide_id": "S1", "text": "第一頁振奮風格測試"},
                        ],
                    },
                },
            },
        )
        assert deck_resp.status_code == 200, deck_resp.text
        deck_payload = json.loads(deck_resp.json()["result"]["content"][0]["text"])
        assert deck_payload["sample_id"] == s8_id
        assert deck_payload["archive_url"].startswith("https://cms.thesmart.cc/rawtts/blobs/")
        assert deck_payload["items"][0]["audio_url"].startswith("https://cms.thesmart.cc/rawtts/blobs/")
        assert deck_payload["items"][0]["srt_url"].startswith("https://cms.thesmart.cc/rawtts/blobs/")
        assert captured[-1]["ref_transcript"] == "振奮結語樣本"
        del ANY
