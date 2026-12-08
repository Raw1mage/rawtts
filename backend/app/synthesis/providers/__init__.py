"""GPU satellite inference providers (A22)."""

from app.synthesis.providers.router import (
    DginfraBatchProvider,
    HttpWorkerProvider,
    InferenceProvider,
    InferenceRouter,
    MockInferenceProvider,
    ProviderHealthResult,
    SynthesisAudioResult,
    VgpumcpSlotProvider,
)

__all__ = [
    "DginfraBatchProvider",
    "HttpWorkerProvider",
    "InferenceProvider",
    "InferenceRouter",
    "MockInferenceProvider",
    "ProviderHealthResult",
    "SynthesisAudioResult",
    "VgpumcpSlotProvider",
]
