"""cmsgw ext (a2c) Ed25519/Track-B E2EE client and deterministic MockSlideAgentProvider (A32 leaf)."""

from __future__ import annotations

import base64
import hashlib
import html
import json
import os
import secrets
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, Protocol, runtime_checkable

import httpx
from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey, X25519PublicKey
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.hashes import SHA256
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat, load_pem_private_key
from pydantic import BaseModel, Field

from app.errors import ErrorCode, OutcomeClass, RawTTSError
from app.meeting.coalescer import CoalescedBatch, build_slide_agent_prompt
from app.storage.meeting_repo import SlideRecord

_HKDF_INFO_REQ = b"cmsai-ext-e2ee-v1-req"
_HKDF_INFO_RESP = b"cmsai-ext-e2ee-v1-resp"


def b64u_encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def b64u_decode(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * ((4 - len(text) % 4) % 4))


def build_plaintext_canonical(*, method: str, path: str, ts: str, nonce: str, body: bytes) -> str:
    """Build exact 5-line cmsgw Ed25519 canonical signing string."""
    return f"{method.upper()}\n{path}\n{ts}\n{nonce}\n{hashlib.sha256(body).hexdigest()}"


def build_e2ee_canonical(
    *, method: str, path: str, ts: str, nonce: str, ciphertext: bytes, kid: str, epk: str, iv: str, tag: str
) -> str:
    """Build exact 6-line cmsgw Track B E2EE Ed25519 canonical signing string."""
    return f"{method.upper()}\n{path}\n{ts}\n{nonce}\n{hashlib.sha256(ciphertext).hexdigest()}\nv1|{kid}|{epk}|{iv}|{tag}"


def _derive_shared_secret(private_key: X25519PrivateKey, peer_public_key: X25519PublicKey) -> bytes:
    try:
        shared = private_key.exchange(peer_public_key)
    except ValueError as exc:
        raise RawTTSError(
            ErrorCode.CMSGW_AUTH_OR_E2EE_FAILED,
            f"Rejected invalid or low-order X25519 peer key: {exc}",
        ) from exc
    if not any(shared):
        raise RawTTSError(ErrorCode.CMSGW_AUTH_OR_E2EE_FAILED, "Rejected all-zero X25519 shared secret.")
    return shared


def encrypt_e2ee_request(
    *,
    client_id: str,
    method: str,
    path: str,
    ts: str,
    nonce: str,
    server_kid: str,
    server_pub_b64u: str,
    plaintext: bytes,
    eph_priv: X25519PrivateKey | None = None,
    iv_raw: bytes | None = None,
) -> tuple[bytes, dict[str, str], X25519PrivateKey]:
    """Encrypt request bytes using cmsgw Track B X25519 + HKDF-SHA256 + AES-256-GCM."""
    try:
        kid_raw = b64u_decode(server_kid)
        srv_pub = X25519PublicKey.from_public_bytes(b64u_decode(server_pub_b64u))
    except Exception as exc:
        raise RawTTSError(ErrorCode.CMSGW_UNCONFIGURED, f"Invalid pinned cmsgw X25519 server key/kid: {exc}") from exc

    ephemeral = eph_priv if eph_priv is not None else X25519PrivateKey.generate()
    epk = b64u_encode(ephemeral.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw))
    nonce_iv = iv_raw if iv_raw is not None else os.urandom(12)
    iv = b64u_encode(nonce_iv)
    shared = _derive_shared_secret(ephemeral, srv_pub)
    k_req = HKDF(SHA256(), 32, kid_raw + nonce.encode("utf-8"), _HKDF_INFO_REQ).derive(shared)
    aad = f"v1|{client_id}|{method.upper()}|{path}|{ts}|{nonce}|{server_kid}|{epk}|{iv}".encode("utf-8")
    ct_tag = AESGCM(k_req).encrypt(nonce_iv, plaintext, aad)
    ct, tag = ct_tag[:-16], b64u_encode(ct_tag[-16:])
    hdrs = {"X-Ext-Enc": "v1", "X-Ext-Kid": server_kid, "X-Ext-Epk": epk, "X-Ext-Iv": iv, "X-Ext-Tag": tag}
    return ct, hdrs, ephemeral


def decrypt_e2ee_response(
    *,
    client_id: str,
    status_code: int,
    req_nonce: str,
    expected_kid: str,
    eph_priv: X25519PrivateKey,
    response_headers: Mapping[str, str],
    response_ciphertext: bytes,
) -> bytes:
    """Decrypt a cmsgw Track B E2EE response payload using the request ephemeral key."""
    hdrs = {k.lower(): v for k, v in response_headers.items()}
    if hdrs.get("x-ext-enc") != "v1":
        raise RawTTSError(ErrorCode.CMSGW_AUTH_OR_E2EE_FAILED, "Expected X-Ext-Enc: v1 on encrypted cmsgw response.")
    resp_kid, resp_epk, resp_iv, resp_tag = (
        hdrs.get("x-ext-kid", ""), hdrs.get("x-ext-epk", ""), hdrs.get("x-ext-iv", ""), hdrs.get("x-ext-tag", "")
    )
    if not (resp_kid and resp_epk and resp_iv and resp_tag):
        raise RawTTSError(ErrorCode.CMSGW_AUTH_OR_E2EE_FAILED, "Incomplete E2EE response headers from cmsgw.")
    if resp_kid != expected_kid:
        raise RawTTSError(ErrorCode.CMSGW_AUTH_OR_E2EE_FAILED, f"Mismatched X-Ext-Kid (expected {expected_kid!r}).")
    try:
        kid_raw = b64u_decode(resp_kid)
        server_resp_pub = X25519PublicKey.from_public_bytes(b64u_decode(resp_epk))
        iv_raw, tag_raw = b64u_decode(resp_iv), b64u_decode(resp_tag)
    except Exception as exc:
        raise RawTTSError(ErrorCode.CMSGW_AUTH_OR_E2EE_FAILED, f"Malformed E2EE response headers: {exc}") from exc

    resp_shared = _derive_shared_secret(eph_priv, server_resp_pub)
    k_resp = HKDF(SHA256(), 32, kid_raw + req_nonce.encode("utf-8"), _HKDF_INFO_RESP).derive(resp_shared)
    resp_aad = f"v1-resp|{client_id}|{status_code}|{req_nonce}|{resp_kid}|{resp_epk}|{resp_iv}".encode("utf-8")
    try:
        return AESGCM(k_resp).decrypt(iv_raw, response_ciphertext + tag_raw, resp_aad)
    except InvalidTag as exc:
        raise RawTTSError(ErrorCode.CMSGW_AUTH_OR_E2EE_FAILED, "AES-256-GCM decryption failed on cmsgw response.") from exc


class CmsgwExtConfig(BaseModel):
    """Configuration for CmsgwExtAgentClient (data-schema.json CmsgwExtConfig)."""

    base_url: str = ""
    client_id: str = ""
    ed25519_key_path: str = ""
    e2ee_mode: Literal["off", "v1"] = "v1"
    server_x25519_kid: str | None = None
    server_x25519_pub_b64u: str | None = None
    opencode_directory: str | None = None
    turn_timeout_sec: float = Field(default=120.0, ge=10.0, le=880.0)

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> CmsgwExtConfig:
        src = env if env is not None else os.environ
        mode: Literal["off", "v1"] = "off" if src.get("RAWTTS_CMSGW_E2EE_MODE", "v1").strip().lower() == "off" else "v1"
        timeout = 120.0
        raw_t = src.get("RAWTTS_CMSGW_TURN_TIMEOUT_SEC", "").strip()
        if raw_t:
            try:
                timeout = min(880.0, max(10.0, float(raw_t)))
            except ValueError:
                pass
        return cls(
            base_url=src.get("RAWTTS_CMSGW_BASE_URL", "").strip().rstrip("/"),
            client_id=src.get("RAWTTS_CMSGW_CLIENT_ID", "").strip(),
            ed25519_key_path=src.get("RAWTTS_CMSGW_ED25519_KEY_PATH", "").strip(),
            e2ee_mode=mode,
            server_x25519_kid=src.get("RAWTTS_CMSGW_SERVER_KID", "").strip() or None,
            server_x25519_pub_b64u=src.get("RAWTTS_CMSGW_SERVER_X25519_PUB", "").strip() or None,
            opencode_directory=src.get("RAWTTS_CMSGW_OPENCODE_DIR", "").strip() or None,
            turn_timeout_sec=timeout,
        )


@dataclass(frozen=True, slots=True)
class AgentTurnResult:
    raw_response_text: str
    cmsgw_session_id: str | None = None
    outcome: OutcomeClass = OutcomeClass.OK


@runtime_checkable
class AgentSlideProvider(Protocol):
    @property
    def name(self) -> str: ...
    def is_configured(self) -> bool: ...
    async def generate_slide_patches(
        self,
        *,
        meeting_id: str,
        meeting_title: str,
        batch: CoalescedBatch,
        slides: Sequence[SlideRecord],
        session_id: str | None = None,
    ) -> AgentTurnResult: ...
    async def abort_turn(self, *, session_id: str | None) -> bool: ...


def _extract_assistant_text(payload: Any) -> str:
    if isinstance(payload, str):
        return payload
    if isinstance(payload, dict):
        if isinstance(payload.get("parts"), list):
            chunks = [str(p["text"]) for p in payload["parts"] if isinstance(p, dict) and p.get("type") == "text" and p.get("text")]
            if chunks:
                return "\n".join(chunks)
        for key in ("text", "content", "output"):
            if isinstance(payload.get(key), str) and payload[key].strip():
                return str(payload[key])
    if isinstance(payload, list):
        for item in reversed(payload):
            if isinstance(item, dict):
                info = item.get("info")
                role = info.get("role") if isinstance(info, dict) else item.get("role")
                if role == "assistant":
                    extracted = _extract_assistant_text(item)
                    if extracted.strip():
                        return extracted
    return ""


class CmsgwExtAgentClient:
    """cmsgw ext (a2c) client supporting Ed25519 5-line plaintext & Track B 6-line E2EE."""

    def __init__(
        self,
        config: CmsgwExtConfig,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        ed25519_private_key: Ed25519PrivateKey | None = None,
    ) -> None:
        self._config = config
        self._transport = transport
        self._ed_key = ed25519_private_key

    @property
    def name(self) -> str:
        return "cmsgw"

    def is_configured(self) -> bool:
        if not self._config.base_url or not self._config.client_id:
            return False
        if self._ed_key is None and (not self._config.ed25519_key_path or not Path(self._config.ed25519_key_path).is_file()):
            return False
        if self._config.e2ee_mode == "v1" and (not self._config.server_x25519_kid or not self._config.server_x25519_pub_b64u):
            return False
        return True

    def _ensure_configured(self) -> Ed25519PrivateKey:
        if not self._config.base_url or not self._config.client_id:
            raise RawTTSError(ErrorCode.CMSGW_UNCONFIGURED, "cmsgw requires RAWTTS_CMSGW_BASE_URL and RAWTTS_CMSGW_CLIENT_ID.")
        if self._config.e2ee_mode == "v1" and (not self._config.server_x25519_kid or not self._config.server_x25519_pub_b64u):
            raise RawTTSError(ErrorCode.CMSGW_UNCONFIGURED, "cmsgw Track B E2EE requires SERVER_KID and SERVER_X25519_PUB.")
        if self._ed_key is not None:
            return self._ed_key
        key_path = Path(self._config.ed25519_key_path)
        if not self._config.ed25519_key_path or not key_path.is_file():
            raise RawTTSError(ErrorCode.CMSGW_UNCONFIGURED, "cmsgw Ed25519 private key missing at RAWTTS_CMSGW_ED25519_KEY_PATH.")
        try:
            loaded = load_pem_private_key(key_path.read_bytes(), password=None)
        except Exception as exc:
            raise RawTTSError(ErrorCode.CMSGW_UNCONFIGURED, f"Failed to load cmsgw Ed25519 key: {exc}") from exc
        if not isinstance(loaded, Ed25519PrivateKey):
            raise RawTTSError(ErrorCode.CMSGW_UNCONFIGURED, "Configured key is not Ed25519.")
        self._ed_key = loaded
        return loaded

    async def _signed_request(
        self,
        method: str,
        path: str,
        *,
        json_body: dict[str, Any] | None = None,
        extra_headers: Mapping[str, str] | None = None,
        timeout_sec: float | None = None,
    ) -> tuple[int, bytes]:
        ed_key = self._ensure_configured()
        method_up, ts, nonce = method.upper(), str(int(time.time())), secrets.token_hex(16)
        plain_bytes = json.dumps(json_body, ensure_ascii=False, separators=(",", ":")).encode("utf-8") if json_body is not None else b""
        headers: dict[str, str] = {"X-Ext-Client": self._config.client_id, "X-Ext-Ts": ts, "X-Ext-Nonce": nonce}
        if extra_headers:
            headers.update({k: v for k, v in extra_headers.items() if k.lower() != "cookie"})

        eph_priv: X25519PrivateKey | None = None
        if self._config.e2ee_mode == "v1":
            assert self._config.server_x25519_kid and self._config.server_x25519_pub_b64u
            wire_body, e2ee_hdrs, eph_priv = encrypt_e2ee_request(
                client_id=self._config.client_id, method=method_up, path=path, ts=ts, nonce=nonce,
                server_kid=self._config.server_x25519_kid, server_pub_b64u=self._config.server_x25519_pub_b64u,
                plaintext=plain_bytes,
            )
            canonical = build_e2ee_canonical(
                method=method_up, path=path, ts=ts, nonce=nonce, ciphertext=wire_body,
                kid=e2ee_hdrs["X-Ext-Kid"], epk=e2ee_hdrs["X-Ext-Epk"],
                iv=e2ee_hdrs["X-Ext-Iv"], tag=e2ee_hdrs["X-Ext-Tag"],
            )
            headers.update(e2ee_hdrs)
            headers["Content-Type"] = "application/octet-stream"
        else:
            wire_body = plain_bytes
            canonical = build_plaintext_canonical(method=method_up, path=path, ts=ts, nonce=nonce, body=wire_body)
            if method_up == "POST":
                headers["Content-Type"] = "application/json"

        headers["X-Ext-Sig"] = b64u_encode(ed_key.sign(canonical.encode("utf-8")))
        headers["Content-Length"] = str(len(wire_body))

        async with httpx.AsyncClient(
            base_url=self._config.base_url,
            transport=self._transport,
            timeout=timeout_sec if timeout_sec is not None else self._config.turn_timeout_sec,
            cookies=None,
        ) as client:
            req = client.build_request(
                method=method_up,
                url=path,
                headers=headers,
                content=wire_body if (method_up == "POST" or wire_body) else None,
            )
            req.headers.pop("cookie", None)
            resp = await client.send(req)

        resp_body = resp.content
        if self._config.e2ee_mode == "v1":
            if resp.headers.get("x-ext-enc") == "v1":
                assert eph_priv is not None and self._config.server_x25519_kid is not None
                resp_body = decrypt_e2ee_response(
                    client_id=self._config.client_id, status_code=resp.status_code, req_nonce=nonce,
                    expected_kid=self._config.server_x25519_kid, eph_priv=eph_priv,
                    response_headers=resp.headers, response_ciphertext=resp_body,
                )
            elif 200 <= resp.status_code < 300:
                raise RawTTSError(ErrorCode.CMSGW_AUTH_OR_E2EE_FAILED, "Expected encrypted E2EE v1 response from cmsgw.")

        if not (200 <= resp.status_code < 300):
            snippet = resp_body.decode("utf-8", errors="replace")[:240]
            code = ErrorCode.CMSGW_QUOTA_EXCEEDED if resp.status_code == 429 else ErrorCode.CMSGW_AUTH_OR_E2EE_FAILED
            raise RawTTSError(code, f"cmsgw ext error (HTTP {resp.status_code}): {snippet}")
        return resp.status_code, resp_body

    async def create_session(self, title: str) -> str:
        extra = {"x-opencode-directory": self._config.opencode_directory} if self._config.opencode_directory else None
        _, body = await self._signed_request("POST", "/api/v2/session", json_body={"title": title}, extra_headers=extra, timeout_sec=30.0)
        data = json.loads(body.decode("utf-8"))
        session_id = str(data.get("id") or data.get("sessionID") or "").strip()
        if not session_id:
            raise RawTTSError(ErrorCode.CMSGW_AUTH_OR_E2EE_FAILED, "cmsgw POST /api/v2/session omitted session id.")
        return session_id

    async def probe_messages(self, session_id: str) -> str:
        _, body = await self._signed_request("GET", f"/api/v2/session/{session_id}/message", timeout_sec=20.0)
        return _extract_assistant_text(json.loads(body.decode("utf-8")))

    async def generate_slide_patches(
        self,
        *,
        meeting_id: str,
        meeting_title: str,
        batch: CoalescedBatch,
        slides: Sequence[SlideRecord],
        session_id: str | None = None,
    ) -> AgentTurnResult:
        active_session = session_id or await self.create_session(f"RawTTS Meeting: {meeting_title}")
        prompt = build_slide_agent_prompt(meeting_title=meeting_title, batch=batch, slides=slides)
        try:
            _, body = await self._signed_request(
                "POST", f"/api/v2/session/{active_session}/message", json_body={"parts": [{"type": "text", "text": prompt}]}
            )
        except httpx.TimeoutException as exc:
            raise RawTTSError(
                ErrorCode.CMSGW_TURN_TIMEOUT_INDETERMINATE,
                f"cmsgw session {active_session} turn timed out; probe GET .../message or abort before retry.",
                outcome=OutcomeClass.INDETERMINATE,
                details={"cmsgw_session_id": active_session},
            ) from exc
        return AgentTurnResult(
            raw_response_text=_extract_assistant_text(json.loads(body.decode("utf-8"))),
            cmsgw_session_id=active_session,
            outcome=OutcomeClass.OK,
        )

    async def abort_turn(self, *, session_id: str | None) -> bool:
        if not session_id:
            return False
        await self._signed_request("POST", f"/api/v2/session/{session_id}/abort", json_body={}, timeout_sec=15.0)
        return True


class MockSlideAgentProvider:
    """Deterministic offline slide patch agent for Milestone 1 Thin Slice and CI tests."""

    @property
    def name(self) -> str:
        return "mock"

    def is_configured(self) -> bool:
        return True

    async def generate_slide_patches(
        self,
        *,
        meeting_id: str,
        meeting_title: str,
        batch: CoalescedBatch,
        slides: Sequence[SlideRecord],
        session_id: str | None = None,
    ) -> AgentTurnResult:
        next_idx = sum(1 for s in slides if not s.deleted)
        slide_id = f"s{next_idx + 1}"
        safe_title = html.escape(meeting_title, quote=True)
        bullets = "".join(
            f"<li class='text-base leading-relaxed'><strong class='text-sky-300'>"
            f"{html.escape(u.speaker_label)}:</strong> {html.escape(u.text)}</li>"
            for u in batch.utterances
        )
        layout = "title" if next_idx == 0 else ("diagram" if next_idx == 1 else "two_column")
        heading = f"{meeting_title} — 會議重點 #{next_idx + 1}" if next_idx > 0 else f"{meeting_title} — 即時摘要"
        svg_visual = (
            "<svg viewBox='0 0 360 120' width='360' height='120' role='img' aria-label='Meeting flow'>"
            "<rect x='8' y='28' width='96' height='56' rx='8' fill='#1e293b' stroke='#38bdf8' stroke-width='2'/>"
            "<text x='56' y='61' text-anchor='middle' fill='#f8fafc' font-size='13'>Live ASR</text>"
            "<line x1='104' y1='56' x2='132' y2='56' stroke='#38bdf8' stroke-width='2'/>"
            "<rect x='132' y='28' width='96' height='56' rx='8' fill='#1e293b' stroke='#818cf8' stroke-width='2'/>"
            "<text x='180' y='61' text-anchor='middle' fill='#f8fafc' font-size='13'>cmsgw a2c</text>"
            "<line x1='228' y1='56' x2='256' y2='56' stroke='#818cf8' stroke-width='2'/>"
            "<rect x='256' y='28' width='96' height='56' rx='8' fill='#1e293b' stroke='#34d399' stroke-width='2'/>"
            "<text x='304' y='61' text-anchor='middle' fill='#f8fafc' font-size='13'>Live Slides</text>"
            "</svg>"
        )
        body_html = (
            f"<section class='p-10 flex flex-col gap-6 bg-slate-950 text-slate-100'>"
            f"<header class='border-b border-slate-800 pb-4'>"
            f"<p class='text-xs uppercase tracking-widest text-sky-400'>{safe_title}</p>"
            f"<h1 class='text-3xl font-bold mt-1'>{html.escape(heading)}</h1></header>"
            f"<div class='grid grid-cols-2 gap-6 items-start'>"
            f"<ul class='list-disc pl-6 space-y-3'>{bullets}</ul>"
            f"<figure class='p-4 rounded-xl bg-slate-900 border border-slate-800'>{svg_visual}</figure>"
            f"</div></section>"
        )
        patch_payload = {
            "schema_version": 1,
            "summary_note": f"Synthesized slide {slide_id} from {len(batch.utterances)} utterance(s).",
            "patches": [{
                "slide_id": slide_id, "action": "upsert", "order_index": next_idx,
                "title": heading[:120], "body_html": body_html,
                "speaker_notes": " ".join(u.text for u in batch.utterances)[:4000],
                "layout_hint": layout, "source_utterance_ids": batch.utterance_ids,
            }],
        }
        return AgentTurnResult(
            raw_response_text=json.dumps(patch_payload, ensure_ascii=False),
            cmsgw_session_id=session_id,
            outcome=OutcomeClass.OK,
        )

    async def abort_turn(self, *, session_id: str | None) -> bool:
        return True
