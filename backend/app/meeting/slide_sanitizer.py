"""Strict SlidePatchBatch validator, HTML/SVG allowlist sanitizer, and deck reducer (A33 leaf)."""

from __future__ import annotations

import html
import json
import re
from collections.abc import Sequence
from dataclasses import dataclass
from html.parser import HTMLParser
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from app.errors import ErrorCode, OutcomeClass, RawTTSError
from app.storage.meeting_repo import SlideRecord, utcnow

MAX_SLIDES_PER_MEETING = 60
MAX_SLIDE_BODY_HTML_BYTES = 65536
_SLIDE_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{1,47}$")
_SAFE_DOM_ID_RE = re.compile(r"^slide-[a-zA-Z0-9_-]{1,64}$")
_SAFE_SVG_FRAGMENT_URL_RE = re.compile(r"^url\(#[a-zA-Z0-9_-]{1,64}\)$")
_FENCED_JSON_RE = re.compile(r"```(?:json)?\s*(\{.*?\})\s*```", re.DOTALL | re.IGNORECASE)
_FORBIDDEN_VALUE_RE = re.compile(
    r"(?i)(javascript\s*:|vbscript\s*:|data\s*:|https?\s*:|//|expression\s*\(|@import|behavior\s*:)"
)

_ALLOWED_HTML_TAGS = frozenset({
    "div", "section", "header", "footer", "main", "article", "aside",
    "h1", "h2", "h3", "h4", "p", "span", "strong", "em",
    "ul", "ol", "li", "dl", "dt", "dd", "table", "thead", "tbody",
    "tr", "th", "td", "blockquote", "pre", "code", "hr", "br",
    "figure", "figcaption", "badge",
})
_VOID_HTML_TAGS = frozenset({"hr", "br"})
_ALLOWED_SVG_TAGS = {
    "svg": "svg", "g": "g", "path": "path", "rect": "rect", "circle": "circle",
    "ellipse": "ellipse", "line": "line", "polyline": "polyline", "polygon": "polygon",
    "text": "text", "tspan": "tspan", "defs": "defs", "lineargradient": "linearGradient",
    "radialgradient": "radialGradient", "stop": "stop", "marker": "marker",
    "clippath": "clipPath", "title": "title", "desc": "desc",
}
_DROP_CONTENT_TAGS = frozenset({
    "script", "style", "iframe", "frame", "frameset", "object", "embed",
    "applet", "form", "input", "button", "textarea", "select", "link",
    "meta", "base", "audio", "video", "foreignobject",
})
_ALLOWED_ATTRS = {
    "class": "class", "id": "id", "colspan": "colspan", "rowspan": "rowspan",
    "aria-label": "aria-label", "role": "role", "viewbox": "viewBox",
    "width": "width", "height": "height", "x": "x", "y": "y", "x1": "x1",
    "y1": "y1", "x2": "x2", "y2": "y2", "cx": "cx", "cy": "cy", "r": "r",
    "rx": "rx", "ry": "ry", "d": "d", "points": "points", "fill": "fill",
    "stroke": "stroke", "stroke-width": "stroke-width", "stroke-dasharray": "stroke-dasharray",
    "stroke-linecap": "stroke-linecap", "stroke-linejoin": "stroke-linejoin",
    "opacity": "opacity", "transform": "transform", "text-anchor": "text-anchor",
    "dominant-baseline": "dominant-baseline", "font-size": "font-size",
    "font-weight": "font-weight", "offset": "offset", "stop-color": "stop-color",
    "stop-opacity": "stop-opacity", "marker-end": "marker-end",
}
_SVG_URL_FRAGMENT_ATTRS = frozenset({"fill", "stroke", "marker-end"})


class SlidePatchOp(BaseModel):
    """Single slide mutation operation matching data-schema.json SlidePatchOp."""

    model_config = ConfigDict(extra="forbid")

    slide_id: str = Field(pattern=r"^[a-z0-9][a-z0-9_-]{1,47}$")
    action: Literal["upsert", "reorder", "delete"]
    order_index: int | None = Field(default=None, ge=0, le=59)
    title: str | None = Field(default=None, min_length=1, max_length=120)
    body_html: str | None = Field(default=None, max_length=MAX_SLIDE_BODY_HTML_BYTES)
    speaker_notes: str = Field(default="", max_length=4000)
    layout_hint: Literal[
        "title", "agenda", "two_column", "diagram", "metrics", "table", "timeline", "summary"
    ] = "two_column"
    source_utterance_ids: list[str] = Field(default_factory=list, max_length=64)

    @model_validator(mode="after")
    def _validate_action_fields(self) -> SlidePatchOp:
        for uid in self.source_utterance_ids:
            if not re.match(r"^utt_[a-f0-9]{16}$", uid):
                raise ValueError(f"Invalid source_utterance_id: {uid!r}")
        if self.action == "upsert":
            if not self.title or not self.title.strip():
                raise ValueError("upsert patch requires non-empty title")
            if self.body_html is None:
                raise ValueError("upsert patch requires body_html")
            if len(self.body_html.encode("utf-8")) > MAX_SLIDE_BODY_HTML_BYTES:
                raise ValueError("body_html exceeds 64 KiB byte limit")
        elif self.action == "reorder" and self.order_index is None:
            raise ValueError("reorder patch requires order_index")
        return self


class SlidePatchBatch(BaseModel):
    """Structured batch of slide patches returned by one agent turn."""

    model_config = ConfigDict(extra="forbid")

    schema_version: Literal[1] = 1
    summary_note: str | None = Field(default=None, max_length=400)
    patches: list[SlidePatchOp] = Field(default_factory=list, max_length=12)


@dataclass(frozen=True, slots=True)
class SanitizedMarkupResult:
    """Sanitized HTML/SVG string plus structured audit warnings."""

    html: str
    warnings: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class DeckApplyResult:
    """Result of applying a validated SlidePatchBatch onto a meeting deck."""

    slides: list[SlideRecord]
    changed_slides: list[SlideRecord]
    deleted_slide_ids: list[str]
    patches_applied: int
    warnings: list[str]


class _AllowlistMarkupSanitizer(HTMLParser):
    """Tree-based HTML/SVG allowlist sanitizer stripping scripts, event handlers, and external URLs."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._out: list[str] = []
        self._warnings: list[str] = []
        self._drop_stack: list[str] = []
        self._open_stack: list[str] = []

    def _canonical_tag(self, raw_tag: str) -> str | None:
        lower = raw_tag.lower()
        return lower if lower in _ALLOWED_HTML_TAGS else _ALLOWED_SVG_TAGS.get(lower)

    def _sanitize_attrs(self, tag: str, attrs: list[tuple[str, str | None]]) -> list[tuple[str, str]]:
        cleaned: list[tuple[str, str]] = []
        for raw_name, raw_val in attrs:
            if not raw_name:
                continue
            lower = raw_name.lower().strip()
            val = "" if raw_val is None else raw_val.strip()
            if lower.startswith("on") or lower in ("style", "src", "href", "xlink:href"):
                self._warnings.append(f"SLIDE_MARKUP_SANITIZED: stripped forbidden attr '{lower}' on <{tag}>")
                continue
            canonical = _ALLOWED_ATTRS.get(lower)
            if canonical is None:
                self._warnings.append(f"SLIDE_MARKUP_SANITIZED: stripped disallowed attr '{lower}' on <{tag}>")
                continue
            if canonical == "id" and not _SAFE_DOM_ID_RE.match(val):
                self._warnings.append(f"SLIDE_MARKUP_SANITIZED: stripped non-prefixed id '{val}' on <{tag}>")
                continue
            if "url(" in val.lower() and not (
                canonical in _SVG_URL_FRAGMENT_ATTRS and _SAFE_SVG_FRAGMENT_URL_RE.match(val)
            ):
                self._warnings.append(f"SLIDE_MARKUP_SANITIZED: stripped unsafe url() in '{canonical}' on <{tag}>")
                continue
            if _FORBIDDEN_VALUE_RE.search(val):
                self._warnings.append(f"SLIDE_MARKUP_SANITIZED: stripped forbidden URI in '{canonical}' on <{tag}>")
                continue
            cleaned.append((canonical, val))
        return cleaned

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        lower = tag.lower()
        if self._drop_stack:
            if lower in _DROP_CONTENT_TAGS:
                self._drop_stack.append(lower)
            return
        if lower in _DROP_CONTENT_TAGS:
            self._drop_stack.append(lower)
            self._warnings.append(f"SLIDE_MARKUP_SANITIZED: dropped forbidden tag <{lower}>")
            return
        canonical = self._canonical_tag(lower)
        if canonical is None:
            self._warnings.append(f"SLIDE_MARKUP_SANITIZED: stripped disallowed tag <{lower}>")
            return
        attr_str = "".join(f' {k}="{html.escape(v, quote=True)}"' for k, v in self._sanitize_attrs(canonical, attrs))
        self._out.append(f"<{canonical}{attr_str}>")
        if canonical not in _VOID_HTML_TAGS:
            self._open_stack.append(canonical)

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        lower = tag.lower()
        if self._drop_stack:
            return
        if lower in _DROP_CONTENT_TAGS:
            self._warnings.append(f"SLIDE_MARKUP_SANITIZED: dropped forbidden tag <{lower}/>")
            return
        canonical = self._canonical_tag(lower)
        if canonical is None:
            self._warnings.append(f"SLIDE_MARKUP_SANITIZED: stripped disallowed tag <{lower}/>")
            return
        attr_str = "".join(f' {k}="{html.escape(v, quote=True)}"' for k, v in self._sanitize_attrs(canonical, attrs))
        self._out.append(f"<{canonical}{attr_str}>" if canonical in _VOID_HTML_TAGS else f"<{canonical}{attr_str}></{canonical}>")

    def handle_endtag(self, tag: str) -> None:
        lower = tag.lower()
        if self._drop_stack:
            if lower in self._drop_stack:
                while self._drop_stack and self._drop_stack.pop() != lower:
                    pass
            return
        canonical = self._canonical_tag(lower)
        if canonical is None or canonical in _VOID_HTML_TAGS or canonical not in self._open_stack:
            return
        while self._open_stack:
            popped = self._open_stack.pop()
            self._out.append(f"</{popped}>")
            if popped == canonical:
                break

    def handle_data(self, data: str) -> None:
        if not self._drop_stack:
            self._out.append(html.escape(data, quote=False))

    def handle_comment(self, data: str) -> None:
        self._warnings.append("SLIDE_MARKUP_SANITIZED: stripped HTML comment")

    def finalize(self) -> SanitizedMarkupResult:
        while self._open_stack:
            self._out.append(f"</{self._open_stack.pop()}>")
        return SanitizedMarkupResult(html="".join(self._out).strip(), warnings=tuple(self._warnings))


def sanitize_slide_markup(raw_html: str) -> SanitizedMarkupResult:
    """Sanitize declarative slide HTML/SVG strictly against the DD-5 allowlist."""
    parser = _AllowlistMarkupSanitizer()
    parser.feed(raw_html)
    parser.close()
    return parser.finalize()


def parse_patch_batch(raw_text: str) -> SlidePatchBatch:
    """Extract and validate a SlidePatchBatch JSON payload from raw agent output."""
    text = (raw_text or "").strip()
    if not text:
        raise RawTTSError(ErrorCode.SLIDE_PATCH_SCHEMA_INVALID, "Agent returned empty SlidePatchBatch response.")
    fenced = _FENCED_JSON_RE.search(text)
    candidate = fenced.group(1).strip() if fenced else (text if text.startswith("{") else None)
    if candidate is None:
        brace_idx = text.find("{")
        if brace_idx != -1:
            try:
                parsed_obj, _ = json.JSONDecoder().raw_decode(text[brace_idx:])
                if isinstance(parsed_obj, dict):
                    return _validate_batch_dict(parsed_obj)
            except json.JSONDecodeError:
                pass
        raise RawTTSError(ErrorCode.SLIDE_PATCH_SCHEMA_INVALID, "Agent response did not contain a valid JSON object.")
    try:
        parsed = json.loads(candidate)
    except json.JSONDecodeError as exc:
        raise RawTTSError(ErrorCode.SLIDE_PATCH_SCHEMA_INVALID, f"Agent returned malformed JSON: {exc}") from exc
    if not isinstance(parsed, dict):
        raise RawTTSError(ErrorCode.SLIDE_PATCH_SCHEMA_INVALID, "SlidePatchBatch root must be a JSON object.")
    return _validate_batch_dict(parsed)


def _validate_batch_dict(data: dict[str, object]) -> SlidePatchBatch:
    try:
        return SlidePatchBatch.model_validate(data)
    except ValidationError as exc:
        raise RawTTSError(
            ErrorCode.SLIDE_PATCH_SCHEMA_INVALID,
            f"SlidePatchBatch schema validation failed: {exc.error_count()} error(s).",
            outcome=OutcomeClass.FAILED,
            details={"errors": exc.errors(include_url=False)[:5]},
        ) from exc


def apply_slide_patches(
    *,
    meeting_id: str,
    tenant_id: str,
    existing_slides: Sequence[SlideRecord],
    batch: SlidePatchBatch,
    max_slides: int = MAX_SLIDES_PER_MEETING,
) -> DeckApplyResult:
    """Deterministically apply sanitized SlidePatchOps onto an existing slide deck."""
    slides_by_id = {s.slide_id: s.model_copy(deep=True) for s in existing_slides}
    changed_ids: set[str] = set()
    deleted_ids: list[str] = []
    warnings: list[str] = []
    patches_applied = 0
    now = utcnow()

    for op in batch.patches:
        if not _SLIDE_ID_RE.match(op.slide_id):
            raise RawTTSError(ErrorCode.SLIDE_PATCH_SCHEMA_INVALID, f"Invalid slide_id: {op.slide_id!r}")
        existing = slides_by_id.get(op.slide_id)
        if op.action == "upsert":
            active_count = sum(1 for s in slides_by_id.values() if not s.deleted)
            if (existing is None or existing.deleted) and active_count >= max_slides:
                raise RawTTSError(ErrorCode.SLIDE_PATCH_SCHEMA_INVALID, f"Slide limit ({max_slides}) exceeded.")
            sanitized = sanitize_slide_markup(op.body_html or "")
            warnings.extend(sanitized.warnings)
            order_idx = op.order_index if op.order_index is not None else (
                existing.order_index if existing is not None else active_count
            )
            slides_by_id[op.slide_id] = SlideRecord(
                meeting_id=meeting_id, slide_id=op.slide_id, tenant_id=tenant_id,
                order_index=order_idx, title=(op.title or "").strip(), body_html=sanitized.html,
                speaker_notes=op.speaker_notes, layout_hint=op.layout_hint,
                source_utterance_ids=list(op.source_utterance_ids),
                revision=(existing.revision + 1) if existing is not None else 1,
                deleted=False, updated_at=now,
            )
            changed_ids.add(op.slide_id)
            patches_applied += 1
        elif op.action == "reorder" and existing is not None and not existing.deleted and op.order_index is not None:
            existing.order_index = op.order_index
            existing.revision += 1
            existing.updated_at = now
            changed_ids.add(op.slide_id)
            patches_applied += 1
        elif op.action == "delete" and existing is not None and not existing.deleted:
            existing.deleted = True
            existing.revision += 1
            existing.updated_at = now
            changed_ids.add(op.slide_id)
            deleted_ids.append(op.slide_id)
            patches_applied += 1

    active_slides = sorted(
        (s for s in slides_by_id.values() if not s.deleted),
        key=lambda item: (item.order_index, item.slide_id),
    )
    return DeckApplyResult(
        slides=active_slides,
        changed_slides=[slides_by_id[sid] for sid in changed_ids],
        deleted_slide_ids=deleted_ids,
        patches_applied=patches_applied,
        warnings=warnings,
    )
