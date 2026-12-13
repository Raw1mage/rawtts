"""SingingConversionFacade & non-fallback SingingProviderRouter (A2 facade)."""

from __future__ import annotations

from pathlib import Path

from app.errors import ErrorCode, OutcomeClass, RawTTSError
from app.models import ProviderName
from app.singing.mixer import MasteredSongBundle, RemixSpec, StemRemixMaster
from app.singing.providers.soulx_client import LlmserverSoulXSvcProvider
from app.singing.providers.svc import (
    MockSingingProvider,
    SingingConversionRequest,
    SingingConversionResult,
    SingingProvider,
    enforce_supported_svc_engine,
)


class SingingProviderRouter:
    """Strict non-fallback router across SingingProvider adapters (A21)."""

    def __init__(
        self,
        *,
        default_provider: ProviderName = ProviderName.MOCK,
        providers: dict[ProviderName, SingingProvider] | None = None,
    ) -> None:
        self._default_provider = default_provider
        self._providers: dict[ProviderName, SingingProvider] = (
            dict(providers)
            if providers is not None
            else {
                ProviderName.MOCK: MockSingingProvider(),
                ProviderName.HTTP_WORKER: LlmserverSoulXSvcProvider(),
            }
        )

    @property
    def default_provider(self) -> ProviderName:
        return self._default_provider

    def resolve(
        self,
        provider: ProviderName | None = None,
        *,
        checkpoint_engine: str | None = None,
    ) -> SingingProvider:
        enforce_supported_svc_engine(checkpoint_engine)
        target = provider or self._default_provider
        adapter = self._providers.get(target)
        if adapter is None:
            raise RawTTSError(
                ErrorCode.SINGING_PROVIDER_UNCONFIGURED,
                f"Singing provider '{target.value}' is not configured (zero silent fallback)",
                outcome=OutcomeClass.NOT_RUN,
            )
        return adapter

    async def convert(
        self,
        request: SingingConversionRequest,
        *,
        provider: ProviderName | None = None,
    ) -> SingingConversionResult:
        adapter = self.resolve(provider, checkpoint_engine=request.checkpoint_engine)
        return await adapter.convert(request)


class SingingConversionFacade:
    """Coordinates A21/A22 singing voice conversion and A23 ffmpeg stem mastering (A2)."""

    def __init__(
        self,
        *,
        router: SingingProviderRouter,
        mixer: StemRemixMaster,
    ) -> None:
        self._router = router
        self._mixer = mixer

    async def convert_vocal(
        self,
        request: SingingConversionRequest,
        *,
        provider: ProviderName | None = None,
    ) -> SingingConversionResult:
        return await self._router.convert(request, provider=provider)

    async def master_mix(
        self,
        *,
        converted_vocals_path: Path,
        instrumental_path: Path,
        output_mix_path: Path,
        spec: RemixSpec,
    ) -> MasteredSongBundle:
        return await self._mixer.master(
            converted_vocals_path=converted_vocals_path,
            instrumental_path=instrumental_path,
            output_mix_path=output_mix_path,
            spec=spec,
        )
