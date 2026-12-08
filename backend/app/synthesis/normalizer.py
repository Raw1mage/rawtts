"""Taiwanese Mandarin and code-switching text normalizer (A21)."""

from __future__ import annotations

import re
from dataclasses import dataclass

from app.errors import OutcomeClass

_DIGITS = ["零", "一", "二", "三", "四", "五", "六", "七", "八", "九"]
_UNITS = ["", "十", "百", "千"]
_BIG_UNITS = ["", "萬", "億", "兆"]

_PAUSE_TAG_RE = re.compile(r"\[(\d+(?:\.\d+)?)s\]")
_DATE_RE = re.compile(r"\b(\d{4})[/-](\d{1,2})[/-](\d{1,2})\b")
_ROC_YEAR_RE = re.compile(r"(\d{2,3})年")
_CURRENCY_RE = re.compile(r"(?:NT\$|\$)(\d[\d,]*(?:\.\d+)?)")
_PERCENT_RE = re.compile(r"(\d+(?:\.\d+)?)%")
_MS_UNIT_RE = re.compile(r"(\d+(?:\.\d+)?)\s*ms\b", re.IGNORECASE)
_NUMBER_RE = re.compile(r"\b(\d{1,3}(?:,\d{3})+|\d+)(?:\.(\d+))?\b")

# Taiwanese Mandarin defaults (zero Mainland vocabulary substitution)
_TW_LEXICON_DEFAULTS: dict[str, str] = {
    "垃圾": "勒瑟",
    "和": "漢",
    "誰": "誰",
}

MAX_PAUSE_MS = 5000


@dataclass(frozen=True, slots=True)
class SpeechSegment:
    """Ordered speech or silence segment produced by TaiwanTextNormalizer."""

    kind: str  # "text" | "pause"
    text: str = ""
    pause_ms: int = 0


@dataclass(frozen=True, slots=True)
class NormalizedResult:
    """Normalization output with outcome codomain and total pause duration."""

    outcome: OutcomeClass
    segments: list[SpeechSegment]
    normalized_text: str
    total_pause_ms: int


def _int_to_tw(n: int) -> str:
    """Convert a non-negative integer into Taiwanese Mandarin reading."""
    if n == 0:
        return _DIGITS[0]
    if n < 0:
        return "負" + _int_to_tw(-n)

    groups: list[str] = []
    group_idx = 0
    while n > 0:
        chunk = n % 10000
        if chunk > 0:
            chunk_str = _four_digits_to_tw(chunk)
            # In standard Mandarin, 10..19 at the top of a number omits leading 一
            if group_idx == 0 and not groups and 10 <= chunk < 20 and n == chunk:
                chunk_str = chunk_str[1:]
            groups.append(chunk_str + _BIG_UNITS[group_idx])
        elif groups and not groups[-1].startswith("零"):
            groups.append("零")
        n //= 10000
        group_idx += 1
    return "".join(reversed(groups)).rstrip("零")


def _four_digits_to_tw(chunk: int) -> str:
    parts: list[str] = []
    zero_pending = False
    for pos in range(3, -1, -1):
        digit = (chunk // (10**pos)) % 10
        if digit == 0:
            if parts:
                zero_pending = True
        else:
            if zero_pending:
                parts.append("零")
                zero_pending = False
            parts.append(_DIGITS[digit] + _UNITS[pos])
    return "".join(parts)


def _digits_sequence_to_tw(text: str) -> str:
    return "".join(_DIGITS[int(ch)] for ch in text)


def _decimal_to_tw(num_str: str) -> str:
    clean = num_str.replace(",", "")
    if "." in clean:
        whole_s, frac_s = clean.split(".", 1)
        return f"{_int_to_tw(int(whole_s))}點{_digits_sequence_to_tw(frac_s)}"
    return _int_to_tw(int(clean))


def _apply_dictionary(text: str, mapping: dict[str, str]) -> str:
    """Apply pronunciation dictionary longest-key-first, respecting ASCII word boundaries."""
    if not mapping:
        return text
    result = text
    for key in sorted(mapping.keys(), key=len, reverse=True):
        if not key:
            continue
        replacement = mapping[key]
        if key.isascii() and key[0].isalnum() and key[-1].isalnum():
            pattern = re.compile(rf"\b{re.escape(key)}\b")
            result = pattern.sub(replacement, result)
        else:
            result = result.replace(key, replacement)
    return result


class TaiwanTextNormalizer:
    """Deterministic Taiwanese Mandarin + English code-switching text normalizer."""

    def __init__(self, default_lexicon: dict[str, str] | None = None) -> None:
        self._defaults = dict(_TW_LEXICON_DEFAULTS)
        if default_lexicon:
            self._defaults.update(default_lexicon)

    def _normalize_chunk(
        self,
        chunk: str,
        merged_dict: dict[str, str],
    ) -> str:
        text = chunk.strip()
        if not text:
            return ""

        # Apply dictionary overrides before numeric expansion so acronyms like PR/API stay clean
        text = _apply_dictionary(text, merged_dict)

        # Dates: YYYY/MM/DD or YYYY-MM-DD -> 二零二六年十二月九日
        text = _DATE_RE.sub(
            lambda m: (
                f"{_digits_sequence_to_tw(m.group(1))}年"
                f"{_int_to_tw(int(m.group(2)))}月"
                f"{_int_to_tw(int(m.group(3)))}日"
            ),
            text,
        )

        # ROC years: 115年 -> 一百一十五年
        text = _ROC_YEAR_RE.sub(lambda m: f"{_int_to_tw(int(m.group(1)))}年", text)

        # Currency: NT$1,200 / $1,200 -> 新台幣一千二百元 / 一千二百元
        def _replace_currency(match: re.Match[str]) -> str:
            raw = match.group(0)
            amount = _decimal_to_tw(match.group(1))
            prefix = "新台幣" if raw.startswith("NT$") else ""
            return f"{prefix}{amount}元"

        text = _CURRENCY_RE.sub(_replace_currency, text)

        # Percentages: 35.5% -> 百分之三十五點五
        text = _PERCENT_RE.sub(lambda m: f"百分之{_decimal_to_tw(m.group(1))}", text)

        # Milliseconds: 200ms -> 二百毫秒
        text = _MS_UNIT_RE.sub(lambda m: f"{_decimal_to_tw(m.group(1))}毫秒", text)

        # Remaining integers and decimals (including comma-grouped 1,200)
        text = _NUMBER_RE.sub(lambda m: _decimal_to_tw(m.group(0)), text)

        return re.sub(r"\s+", " ", text).strip()

    def normalize(
        self,
        text: str,
        *,
        voice_dict: dict[str, str] | None = None,
        dict_overrides: dict[str, str] | None = None,
    ) -> NormalizedResult:
        """Normalize text into ordered speech and pause segments."""
        merged_dict = dict(self._defaults)
        if voice_dict:
            merged_dict.update(voice_dict)
        if dict_overrides:
            merged_dict.update(dict_overrides)

        segments: list[SpeechSegment] = []
        total_pause_ms = 0
        pos = 0
        for match in _PAUSE_TAG_RE.finditer(text):
            before = text[pos : match.start()]
            norm_before = self._normalize_chunk(before, merged_dict)
            if norm_before:
                segments.append(SpeechSegment(kind="text", text=norm_before))

            raw_sec = float(match.group(1))
            pause_ms = max(0, min(MAX_PAUSE_MS, int(round(raw_sec * 1000))))
            if pause_ms > 0:
                segments.append(SpeechSegment(kind="pause", pause_ms=pause_ms))
                total_pause_ms += pause_ms
            pos = match.end()

        tail = self._normalize_chunk(text[pos:], merged_dict)
        if tail:
            segments.append(SpeechSegment(kind="text", text=tail))

        speakable = [seg.text for seg in segments if seg.kind == "text" and seg.text]
        if not speakable:
            return NormalizedResult(
                outcome=OutcomeClass.EMPTY,
                segments=[],
                normalized_text="",
                total_pause_ms=total_pause_ms,
            )

        return NormalizedResult(
            outcome=OutcomeClass.OK,
            segments=segments,
            normalized_text=" ".join(speakable),
            total_pause_ms=total_pause_ms,
        )
