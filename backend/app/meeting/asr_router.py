"""Non-fallback StreamingAsrRouter facade (A2 facade)."""

from __future__ import annotations

import os
from collections.abc import Mapping
from typing import Any

from app.errors import ErrorCode, OutcomeClass, RawTTSError
from app.meeting.asr_openai import OpenAIRealtimeAsrProvider
from app.meeting.asr_protocol import (
    MockStreamingAsrProvider,
    StreamingAsrProvider,
    StreamingAsrProviderName,
    StreamingAsrSession,
    StreamingAsrSessionConfig,
)
from app.meeting.asr_vertex import GeminiLiveAsrProvider, VertexSttV2StreamingProvider


class StreamingAsrRouter:
    """Strict non-fallback router resolving configured StreamingAsrProvider adapters."""

    def __init__(
        self,
        *,
        providers: Mapping[StreamingAsrProviderName, StreamingAsrProvider] | None = None,
        default_provider: StreamingAsrProviderName | str | None = None,
        env: Mapping[str, str] | None = None,
    ) -> None:
        self._env: Mapping[str, str] = env if env is not None else os.environ
        self._providers: dict[StreamingAsrProviderName, StreamingAsrProvider] = {
            StreamingAsrProviderName.MOCK: MockStreamingAsrProvider(),
            StreamingAsrProviderName.VERTEX_STT_V2: VertexSttV2StreamingProvider.from_env(self._env),
            StreamingAsrProviderName.GEMINI_LIVE: GeminiLiveAsrProvider.from_env(self._env),
            StreamingAsrProviderName.OPENAI_REALTIME: OpenAIRealtimeAsrProvider.from_env(self._env),
        }
        if providers:
            self._providers.update(providers)
        raw_default = (
            default_provider.value
            if isinstance(default_provider, StreamingAsrProviderName)
            else (
                default_provider
                if default_provider is not None
                else self._env.get(
                    "RAWTTS_MEETING_ASR_PROVIDER",
                    StreamingAsrProviderName.MOCK.value,
                )
            )
        )
        self._default_provider = self._parse_provider_name(raw_default)

    @property
    def default_provider(self) -> StreamingAsrProviderName:
        return self._default_provider

    def _parse_provider_name(
        self, value: StreamingAsrProviderName | str | None
    ) -> StreamingAsrProviderName:
        if value is None:
            return self._default_provider
        if isinstance(value, StreamingAsrProviderName):
            return value
        normalized = str(value).strip().lower()
        try:
            return StreamingAsrProviderName(normalized)
        except ValueError as exc:
            raise RawTTSError(
                ErrorCode.MEETING_ASR_UNCONFIGURED,
                f"Unsupported streaming ASR provider '{value}'.",
                outcome=OutcomeClass.FAILED,
                details={"provider": str(value), "fallback_used": False},
            ) from exc

    def resolve_provider(
        self, provider_name: StreamingAsrProviderName | str | None = None
    ) -> StreamingAsrProvider:
        """Resolve a configured provider or fail loud with MEETING_ASR_UNCONFIGURED (never fallback)."""
        target = self._parse_provider_name(provider_name)
        adapter = self._providers.get(target)
        if adapter is None:
            raise RawTTSError(
                ErrorCode.MEETING_ASR_UNCONFIGURED,
                f"Streaming ASR provider '{target.value}' is not registered; silent fallback to mock is disabled.",
                outcome=OutcomeClass.FAILED,
                details={"provider": target.value, "fallback_used": False},
            )
        if not adapter.is_configured():
            reason = (
                adapter.unconfigured_reason()
                or f"Streaming ASR provider '{target.value}' is not configured; silent fallback to mock is disabled."
            )
            raise RawTTSError(
                ErrorCode.MEETING_ASR_UNCONFIGURED,
                reason,
                outcome=OutcomeClass.FAILED,
                details={"provider": target.value, "fallback_used": False},
            )
        return adapter

    async def open_session(
        self,
        config: StreamingAsrSessionConfig,
        *,
        provider_name: StreamingAsrProviderName | str | None = None,
    ) -> StreamingAsrSession:
        """Open a live streaming ASR session for the requested provider without fallback."""
        adapter = self.resolve_provider(provider_name)
        return await adapter.open_session(config)

    def provider_status(self) -> list[dict[str, Any]]:
        """Report runtime configuration truth for every known streaming ASR provider."""
        statuses: list[dict[str, Any]] = []
        for name in StreamingAsrProviderName:
            adapter = self._providers.get(name)
            if adapter is not None and adapter.is_configured():
                statuses.append(
                    {"provider": name.value, "configured": True, "reason": None}
                )
            else:
                reason = (
                    adapter.unconfigured_reason()
                    if adapter is not None
                    else f"Streaming ASR provider '{name.value}' is not registered."
                )
                statuses.append(
                    {"provider": name.value, "configured": False, "reason": reason}
                )
        return statuses

    def provider_summary(self) -> dict[str, Any]:
        """Return structured provider summary including default provider and per-provider status."""
        return {
            "default_provider": self._default_provider.value,
            "providers": self.provider_status(),
        }
