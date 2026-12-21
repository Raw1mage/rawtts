"""Non-fallback StreamingAsrRouter facade (A2 facade)."""

from __future__ import annotations

import os
from collections.abc import Mapping
from typing import Any

from app.errors import ErrorCode, OutcomeClass, RawTTSError
from app.meeting.asr_protocol import (
    MockStreamingAsrProvider,
    StreamingAsrProvider,
    StreamingAsrProviderName,
    StreamingAsrSession,
    StreamingAsrSessionConfig,
)


def _cloud_unconfigured_reason(
    provider: StreamingAsrProviderName, env: Mapping[str, str]
) -> str:
    if provider in (
        StreamingAsrProviderName.VERTEX_STT_V2,
        StreamingAsrProviderName.GEMINI_LIVE,
    ):
        sa_path = env.get("GOOGLE_APPLICATION_CREDENTIALS", "").strip()
        project = env.get("RAWTTS_GCP_PROJECT", "").strip()
        missing: list[str] = []
        if not sa_path:
            missing.append("GOOGLE_APPLICATION_CREDENTIALS")
        elif not os.path.isfile(sa_path):
            missing.append(f"GOOGLE_APPLICATION_CREDENTIALS (file missing: {sa_path})")
        if not project:
            missing.append("RAWTTS_GCP_PROJECT")
        if missing:
            return (
                f"Streaming ASR provider '{provider.value}' requires container-isolated GCP "
                f"configuration ({', '.join(missing)}); silent fallback to mock is disabled."
            )
        return (
            f"Streaming ASR adapter '{provider.value}' is not yet registered in this build "
            "(Milestone 2 adapter pending); silent fallback to mock is disabled."
        )
    if provider == StreamingAsrProviderName.OPENAI_REALTIME:
        api_key = env.get("RAWTTS_OPENAI_API_KEY", "").strip()
        if not api_key:
            return (
                "Streaming ASR provider 'openai-realtime' requires RAWTTS_OPENAI_API_KEY; "
                "silent fallback to mock is disabled."
            )
        return (
            "Streaming ASR adapter 'openai-realtime' is not yet registered in this build "
            "(Milestone 2 adapter pending); silent fallback to mock is disabled."
        )
    return f"Streaming ASR provider '{provider.value}' is not configured."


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
                _cloud_unconfigured_reason(target, self._env),
                outcome=OutcomeClass.FAILED,
                details={"provider": target.value, "fallback_used": False},
            )
        if not adapter.is_configured():
            reason = adapter.unconfigured_reason() or _cloud_unconfigured_reason(target, self._env)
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
                    else _cloud_unconfigured_reason(name, self._env)
                )
                statuses.append(
                    {"provider": name.value, "configured": False, "reason": reason}
                )
        return statuses
