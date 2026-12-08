"""End-to-end REST, Streamable-HTTP MCP, and negative security suite (A52 / TV-01..TV-06)."""

from __future__ import annotations

import io
import json
import wave
import zipfile
from pathlib import Path
from typing import Any

import httpx
import numpy as np
import pytest

from app.main import create_app
from app.models import ProviderName
from app.storage.factory import StorageConfig
from app.synthesis.normalizer import TaiwanTextNormalizer

TEST_TOKEN = "e2e-rawtts-bearer-token-2026"
REPO_ROOT = Path(__file__).resolve().parents[2]
TEST_VECTORS_PATH = REPO_ROOT / "plans" / "core_phase1-architecture" / "test-vectors.json"


def _load_test_vectors() -> dict[str, dict[str, Any]]:
    raw = json.loads(TEST_VECTORS_PATH.read_text(encoding="utf-8"))
    return {item["id"]: item for item in raw}


def _make_clean_wav(duration_sec: float = 10.5, sample_rate: int = 24000) -> bytes:
    total = int(sample_rate * duration_sec)
    t = np.arange(total, dtype=np.float64) / sample_rate
    rng = np.random.default_rng(7)
    signal = 0.001 * rng.standard_normal(total)
    speech_end = int(total * 0.85)
    signal[:speech_end] += 0.25 * np.sin(2 * np.pi * 220.0 * t[:speech_end])
    pcm = (np.clip(signal, -0.9, 0.9) * 32767).astype(np.int16)
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(pcm.tobytes())
    return buf.getvalue()


def _make_silent_wav(duration_sec: float = 1.8, sample_rate: int = 24000) -> bytes:
    total = int(sample_rate * duration_sec)
    pcm = np.zeros(total, dtype=np.int16)
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(pcm.tobytes())
    return buf.getvalue()


def _make_clipped_wav(duration_sec: float = 6.0, sample_rate: int = 24000) -> bytes:
    total = int(sample_rate * duration_sec)
    pcm = np.full(total, 32767, dtype=np.int16)
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(pcm.tobytes())
    return buf.getvalue()


def _build_e2e_app(tmp_path: Path):
    cfg = StorageConfig(
        data_dir=tmp_path,
        db_backend="sqlite",
        sqlite_path=tmp_path / "rawtts_e2e.sqlite",
        blob_backend="local",
        signing_secret="e2e-test-hmac-secret-2026",
    )
    return create_app(
        storage_config=cfg,
        api_token=TEST_TOKEN,
        default_provider=ProviderName.MOCK,
    )


def _assert_no_inline_base64(payload: Any) -> None:
    serialized = json.dumps(payload, ensure_ascii=False)
    assert "audio_base64" not in serialized
    assert "data:audio" not in serialized
    assert "UklGR" not in serialized  # base64("RIFF")


@pytest.mark.asyncio
async def test_full_voice_to_mcp_flow(tmp_path: Path) -> None:
    """Execute TV-01 through TV-06 against the unified FastAPI + FastMCP app."""
    vectors = _load_test_vectors()
    app = _build_e2e_app(tmp_path)
    auth = {"Authorization": f"Bearer {TEST_TOKEN}"}

    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://testserver",
        ) as client:
            # ------------------------------------------------------------------
            # TV-01: Voice onboarding -> PREVIEW_READY (-23 LUFS) -> PUBLISHED
            # ------------------------------------------------------------------
            tv01 = vectors["TV-01"]
            tv04 = vectors["TV-04"]
            target_voice_id = tv04["input"]["voice_id"]

            created = await client.post(
                "/api/voices",
                headers=auth,
                json={
                    "voice_id": target_voice_id,
                    "display_name": "Pincy Lecture Voice",
                    "language_tags": ["zh-TW", "en-US"],
                    "pronunciation_dict": {"PR": "P-R", "API": "A-P-I"},
                },
            )
            assert created.status_code == 201, created.text

            inv = await client.post(
                f"/api/voices/{target_voice_id}/invites",
                headers=auth,
                json={"ttl_hours": 24},
            )
            assert inv.status_code == 201, inv.text
            invite_data = inv.json()
            invite_token = invite_data["invite_token"]

            # No-login invite fetch
            fetched = await client.get(f"/api/invites/{invite_token}")
            assert fetched.status_code == 200, fetched.text
            assert fetched.json()["status"] == tv01["input"]["invite_status"]

            valid_wav = _make_clean_wav(
                duration_sec=float(tv01["input"]["duration_sec"]),
                sample_rate=int(tv01["input"]["sample_rate"]),
            )
            upload_resp = await client.post(
                f"/api/invites/{invite_token}/upload",
                files={
                    "reference_audio": ("ref.wav", valid_wav, "audio/wav"),
                    "consent_audio": ("consent.wav", valid_wav, "audio/wav"),
                },
                data={
                    "ref_transcript": "大家好，歡迎來到系統架構課程。",
                    "consent_code": invite_data["consent_code"],
                },
            )
            assert upload_resp.status_code == 200, upload_resp.text
            up_json = upload_resp.json()
            assert up_json["outcome"] == tv01["expected"]["outcome"]
            assert up_json["voice"]["status"] == tv01["expected"]["voice_status"]
            assert abs(up_json["metrics"]["lufs"] - tv01["expected"]["normalized_lufs_target"]) <= 1.5

            pub_resp = await client.post(
                f"/api/voices/{target_voice_id}/publish",
                headers=auth,
                json={"ref_transcript": "大家好，歡迎來到系統架構課程。"},
            )
            assert pub_resp.status_code == 200, pub_resp.text
            assert pub_resp.json()["voice"]["status"] == "PUBLISHED"

            # ------------------------------------------------------------------
            # TV-02: Pure-silence / clipped WAV rejected with 422 and zero mutation
            # ------------------------------------------------------------------
            tv02 = vectors["TV-02"]
            bad_voice = await client.post(
                "/api/voices",
                headers=auth,
                json={"display_name": "Negative Gate Voice", "language_tags": ["zh-TW"]},
            )
            assert bad_voice.status_code == 201
            bad_voice_id = bad_voice.json()["voice_id"]

            bad_inv = await client.post(f"/api/voices/{bad_voice_id}/invites", headers=auth)
            assert bad_inv.status_code == 201
            bad_inv_data = bad_inv.json()

            bad_wav = _make_silent_wav(
                duration_sec=float(tv02["input"]["duration_sec"]),
                sample_rate=int(tv02["input"]["sample_rate"]),
            )
            good_consent = _make_clean_wav(
                duration_sec=2.0,
                sample_rate=int(tv02["input"]["sample_rate"]),
            )
            bad_up = await client.post(
                f"/api/invites/{bad_inv_data['invite_token']}/upload",
                files={
                    "reference_audio": ("bad_ref.wav", bad_wav, "audio/wav"),
                    "consent_audio": ("good_consent.wav", good_consent, "audio/wav"),
                },
                data={
                    "ref_transcript": "靜音",
                    "consent_code": bad_inv_data["consent_code"],
                },
            )
            assert bad_up.status_code == tv02["expected"]["http_status"], bad_up.text
            bad_json = bad_up.json()
            assert bad_json["outcome"] == tv02["expected"]["outcome"]
            assert bad_json["error_code"] == tv02["expected"]["error_code"]

            clipped_wav = _make_clipped_wav(
                duration_sec=6.0,
                sample_rate=int(tv02["input"]["sample_rate"]),
            )
            clipped_up = await client.post(
                f"/api/invites/{bad_inv_data['invite_token']}/upload",
                files={
                    "reference_audio": ("clipped_ref.wav", clipped_wav, "audio/wav"),
                    "consent_audio": ("clipped_consent.wav", clipped_wav, "audio/wav"),
                },
                data={
                    "ref_transcript": "爆音測試",
                    "consent_code": bad_inv_data["consent_code"],
                },
            )
            assert clipped_up.status_code == 422
            assert clipped_up.json()["error_code"] == "AUDIO_CLIPPED"

            bad_voice_after = await client.get(f"/api/voices/{bad_voice_id}", headers=auth)
            assert bad_voice_after.status_code == 200
            assert bad_voice_after.json()["status"] == "DRAFT"

            # ------------------------------------------------------------------
            # TV-03: Taiwanese Mandarin normalization + dictionary + pause tag
            # ------------------------------------------------------------------
            tv03 = vectors["TV-03"]
            normalizer = TaiwanTextNormalizer()
            norm_res = normalizer.normalize(
                tv03["input"]["text"],
                voice_dict=tv03["input"]["voice_dict"],
                dict_overrides=tv03["input"]["dict_overrides"],
            )
            pause_segments = [s for s in norm_res.segments if s.pause_ms > 0]
            assert any(s.pause_ms == tv03["expected"]["contains_pause_ms"] for s in pause_segments)
            assert "二零二六年十二月九日" in norm_res.normalized_text
            for expected_token in tv03["expected"]["applies_dictionary_entries"]:
                assert expected_token in norm_res.normalized_text

            # ------------------------------------------------------------------
            # TV-04: Streamable-HTTP /mcp tts_synthesize_deck (zero Base64)
            # ------------------------------------------------------------------
            mcp_headers = {
                **auth,
                "Accept": "application/json, text/event-stream",
                "Content-Type": "application/json",
            }
            init_resp = await client.post(
                "/mcp",
                headers=mcp_headers,
                json={
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "initialize",
                    "params": {
                        "protocolVersion": "2025-03-26",
                        "capabilities": {},
                        "clientInfo": {"name": "e2e-verifier", "version": "1.0"},
                    },
                },
            )
            assert init_resp.status_code == 200, init_resp.text
            session_headers = {**mcp_headers, "mcp-session-id": init_resp.headers["mcp-session-id"]}

            notif = await client.post(
                "/mcp",
                headers=session_headers,
                json={"jsonrpc": "2.0", "method": "notifications/initialized"},
            )
            assert notif.status_code in (200, 202)

            deck_resp = await client.post(
                "/mcp",
                headers=session_headers,
                json={
                    "jsonrpc": "2.0",
                    "id": 2,
                    "method": "tools/call",
                    "params": {
                        "name": tv04["input"]["tool"],
                        "arguments": {
                            "voice_id": target_voice_id,
                            "slides": tv04["input"]["slides"],
                        },
                    },
                },
            )
            assert deck_resp.status_code == 200, deck_resp.text
            deck_rpc = deck_resp.json()["result"]
            assert not deck_rpc.get("isError", False), deck_rpc
            deck_payload = json.loads(deck_rpc["content"][0]["text"])

            _assert_no_inline_base64(deck_payload)
            assert deck_payload["outcome"] == tv04["expected"]["outcome"]
            assert len(deck_payload["items"]) == tv04["expected"]["item_count"]

            for item in deck_payload["items"]:
                for field in tv04["expected"]["every_item_has_fields"]:
                    assert field in item and item[field], (field, item)
                audio_dl = await client.get(item["audio_url"])
                assert audio_dl.status_code == 200
                assert audio_dl.content[:4] == b"RIFF"
                assert audio_dl.headers["x-blob-sha256"] == item["sha256"]

                srt_dl = await client.get(item["srt_url"])
                assert srt_dl.status_code == 200
                assert "-->" in srt_dl.text

            archive_dl = await client.get(deck_payload["archive_url"])
            assert archive_dl.status_code == 200
            with zipfile.ZipFile(io.BytesIO(archive_dl.content)) as zf:
                names = set(zf.namelist())
                assert "manifest.json" in names
                assert any(n.endswith(".wav") for n in names)
                assert any(n.endswith(".srt") for n in names)

            # ------------------------------------------------------------------
            # TV-05: Negative security checks (/mcp 401 + /blobs traversal 403)
            # ------------------------------------------------------------------
            tv05 = vectors["TV-05"]
            unauth_mcp = await client.post(
                "/mcp",
                headers={"Accept": "application/json, text/event-stream"},
                json={"jsonrpc": "2.0", "id": 99, "method": "tools/list"},
            )
            assert unauth_mcp.status_code == tv05["expected"]["mcp_http_status"]

            bad_blob = await client.get(tv05["input"]["blob_request_path"])
            assert bad_blob.status_code == tv05["expected"]["blob_http_status"], (
                bad_blob.status_code,
                bad_blob.text,
            )

            # ------------------------------------------------------------------
            # TV-06: vgpumcp-slot fail-fast (no silent fallback)
            # ------------------------------------------------------------------
            tv06 = vectors["TV-06"]
            sat_resp = await client.post(
                "/api/synthesize",
                headers=auth,
                json={
                    "voice_id": tv06["input"]["voice_id"],
                    "text": tv06["input"]["text"],
                    "provider": tv06["input"]["provider"],
                },
            )
            assert sat_resp.status_code == 501, sat_resp.text
            sat_json = sat_resp.json()
            assert sat_json["outcome"] == tv06["expected"]["outcome"]
            assert sat_json["error_code"] == tv06["expected"]["error_code"]
            assert sat_json.get("details", {}).get("fallback_occurred", False) is False


@pytest.mark.asyncio
async def test_open_mode_default_no_bearer_required(tmp_path: Path) -> None:
    """Verify default open mode (RAWTTS_API_TOKEN='') allows /api, /v1, /mcp without Authorization."""
    cfg = StorageConfig(
        data_dir=tmp_path,
        db_backend="sqlite",
        sqlite_path=tmp_path / "rawtts_open_e2e.sqlite",
        blob_backend="local",
        signing_secret="open-e2e-hmac-secret",
    )
    app = create_app(
        storage_config=cfg,
        api_token="",
        default_provider=ProviderName.MOCK,
    )
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://testserver",
        ) as client:
            assert (await client.get("/api/voices")).status_code == 200
            assert (await client.get("/api/events?once=true")).status_code == 200
            mcp_init = await client.post(
                "/mcp",
                headers={
                    "Accept": "application/json, text/event-stream",
                    "Content-Type": "application/json",
                },
                json={
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "initialize",
                    "params": {
                        "protocolVersion": "2025-03-26",
                        "capabilities": {},
                        "clientInfo": {"name": "open-e2e", "version": "1.0"},
                    },
                },
            )
            assert mcp_init.status_code == 200, mcp_init.text
