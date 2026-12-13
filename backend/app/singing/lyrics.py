"""Lyrics, style prompt, duration, mode, and voice-consent validator for Phase 3B songs (A31 leaf)."""

from __future__ import annotations

import re
from dataclasses import dataclass

from app.errors import ErrorCode, OutcomeClass, RawTTSError
from app.models import VoiceProfile
from app.singing.validator import SingingRequestValidator
from app.storage.blob_store import BlobStore
from app.storage.repository import VoiceRepository
from app.storage.training_repo import TrainingRepository

MIN_LYRICS_LEN = 4
MAX_LYRICS_LEN = 4000
MIN_STYLE_LEN = 3
MAX_STYLE_LEN = 500
MIN_DURATION_SEC = 15
MAX_DURATION_SEC = 240

ALLOWED_SONG_LANGUAGES = frozenset({"zh-TW", "zh", "en", "zh-en"})
ALLOWED_SONG_MODES = frozenset({"voice_cloned", "base_only"})
ALLOWED_COMPOSER_TIERS = frozenset({"2b-turbo", "xl-4b"})

_SECTION_TAG_RE = re.compile(r"\[[^\]]*\]")
_DISALLOWED_CTRL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


@dataclass(frozen=True, slots=True)
class ValidatedSongInput:
    """Preflight-verified Phase 3B song generation input ready for ACE-Step & optional voice swap."""

    voice: VoiceProfile
    lyrics: str
    style_prompt: str
    language: str
    duration_sec: int
    mode: str
    composer_tier: str
    seed: int | None
    reference_audio_key: str | None
    reference_sample_id: str | None
    checkpoint_id: str | None
    checkpoint_engine: str | None
    pitch_shift_mode: str
    semi_tone_shift: int
    vocal_gain_db: float
    instrumental_gain_db: float


def _reject(code: ErrorCode, message: str, *, http_status: int | None = None) -> RawTTSError:
    return RawTTSError(code, message, http_status=http_status, outcome=OutcomeClass.NOT_RUN)


def _normalize_lyrics(raw: str) -> str:
    if not isinstance(raw, str):
        raise _reject(ErrorCode.INVALID_LYRICS_PROMPT, "lyrics must be a string")
    cleaned = _DISALLOWED_CTRL_RE.sub("", raw.replace("\r\n", "\n").replace("\r", "\n")).strip()
    if len(cleaned) < MIN_LYRICS_LEN or len(cleaned) > MAX_LYRICS_LEN:
        raise _reject(
            ErrorCode.INVALID_LYRICS_PROMPT,
            f"lyrics length must be between {MIN_LYRICS_LEN} and {MAX_LYRICS_LEN} chars (got {len(cleaned)})",
        )
    # Strip structural section tags ([verse]/[chorus]/[bridge]) to verify substantive lyrics exist.
    substantive = _SECTION_TAG_RE.sub("", cleaned).strip()
    if len(substantive) < MIN_LYRICS_LEN:
        raise _reject(
            ErrorCode.INVALID_LYRICS_PROMPT,
            "lyrics must contain at least 4 characters of singable text outside section tags",
        )
    return cleaned


def _normalize_style_prompt(raw: str) -> str:
    if not isinstance(raw, str):
        raise _reject(ErrorCode.INVALID_LYRICS_PROMPT, "style_prompt must be a string")
    cleaned = _DISALLOWED_CTRL_RE.sub("", raw).strip()
    if len(cleaned) < MIN_STYLE_LEN or len(cleaned) > MAX_STYLE_LEN:
        raise _reject(
            ErrorCode.INVALID_LYRICS_PROMPT,
            f"style_prompt length must be between {MIN_STYLE_LEN} and {MAX_STYLE_LEN} chars (got {len(cleaned)})",
        )
    return cleaned


class LyricsPromptValidator:
    """Enforces lyrics/style/duration bounds, mode policy, and spoken-consent hard gate (A31)."""

    def __init__(
        self,
        *,
        voice_repo: VoiceRepository,
        blob_store: BlobStore,
        training_repo: TrainingRepository | None = None,
        singing_validator: SingingRequestValidator | None = None,
    ) -> None:
        self._voices = voice_repo
        self._singing_validator = (
            singing_validator
            if singing_validator is not None
            else SingingRequestValidator(
                voice_repo=voice_repo,
                blob_store=blob_store,
                training_repo=training_repo,
            )
        )

    async def validate(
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
    ) -> ValidatedSongInput:
        """Run all Phase 3B preflight gates before creating DB rows or invoking GPU."""
        clean_lyrics = _normalize_lyrics(lyrics)
        clean_style = _normalize_style_prompt(style_prompt)

        clean_lang = (language or "").strip()
        if clean_lang not in ALLOWED_SONG_LANGUAGES:
            raise _reject(
                ErrorCode.INVALID_LYRICS_PROMPT,
                f"language must be one of {sorted(ALLOWED_SONG_LANGUAGES)}, got {language!r}",
            )

        if isinstance(duration_sec, bool) or not isinstance(duration_sec, int):
            raise _reject(ErrorCode.SINGING_DURATION_OUT_OF_RANGE, "duration_sec must be an integer")
        if not (MIN_DURATION_SEC <= duration_sec <= MAX_DURATION_SEC):
            raise _reject(
                ErrorCode.SINGING_DURATION_OUT_OF_RANGE,
                f"duration_sec must be within [{MIN_DURATION_SEC}, {MAX_DURATION_SEC}], got {duration_sec}",
            )

        clean_mode = (mode or "").strip()
        if clean_mode not in ALLOWED_SONG_MODES:
            raise _reject(
                ErrorCode.INVALID_LYRICS_PROMPT,
                f"mode must be one of {sorted(ALLOWED_SONG_MODES)}, got {mode!r}",
            )

        clean_tier = (composer_tier or "").strip()
        if clean_tier not in ALLOWED_COMPOSER_TIERS:
            raise _reject(
                ErrorCode.INVALID_LYRICS_PROMPT,
                f"composer_tier must be one of {sorted(ALLOWED_COMPOSER_TIERS)}, got {composer_tier!r}",
            )

        if seed is not None:
            if isinstance(seed, bool) or not isinstance(seed, int) or seed < 0:
                raise _reject(ErrorCode.INVALID_LYRICS_PROMPT, f"seed must be a non-negative integer, got {seed!r}")

        self._singing_validator.validate_mix_and_pitch(
            pitch_shift_mode=pitch_shift_mode,
            semi_tone_shift=semi_tone_shift,
            vocal_gain_db=vocal_gain_db,
            instrumental_gain_db=instrumental_gain_db,
        )

        voice = await self._voices.get_voice(voice_id, tenant_id=tenant_id)
        if voice is None:
            raise _reject(ErrorCode.VOICE_NOT_FOUND, f"Voice not found: {voice_id}")

        ref_key: str | None = None
        ref_sample_id: str | None = None
        ckpt_id: str | None = None
        ckpt_engine: str | None = None

        if clean_mode == "voice_cloned":
            if voice.consent_verified_at is None:
                raise _reject(
                    ErrorCode.CONSENT_MISSING,
                    f"Voice '{voice_id}' lacks verified spoken consent required for voice_cloned singing",
                )
            ckpt_id, ckpt_engine = await self._singing_validator._resolve_checkpoint(
                tenant_id, voice_id, checkpoint_id
            )
            ref_key, ref_sample_id = await self._singing_validator._resolve_voice_reference(
                tenant_id, voice, sample_id
            )
        elif checkpoint_id and checkpoint_id.strip():
            # Reject unimplemented Phase 3C engines even if caller supplied checkpoint_id on base_only.
            ckpt_id, ckpt_engine = await self._singing_validator._resolve_checkpoint(
                tenant_id, voice_id, checkpoint_id
            )

        return ValidatedSongInput(
            voice=voice,
            lyrics=clean_lyrics,
            style_prompt=clean_style,
            language=clean_lang,
            duration_sec=duration_sec,
            mode=clean_mode,
            composer_tier=clean_tier,
            seed=seed,
            reference_audio_key=ref_key,
            reference_sample_id=ref_sample_id,
            checkpoint_id=ckpt_id,
            checkpoint_engine=ckpt_engine,
            pitch_shift_mode=pitch_shift_mode,
            semi_tone_shift=semi_tone_shift,
            vocal_gain_db=vocal_gain_db,
            instrumental_gain_db=instrumental_gain_db,
        )
