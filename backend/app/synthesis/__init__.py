"""Taiwanese Mandarin normalization and GPU satellite synthesis domain (A2)."""

from app.synthesis.deck_batch import DeckBatchResult, DeckBatchService, SlideInput
from app.synthesis.normalizer import NormalizedResult, SpeechSegment, TaiwanTextNormalizer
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
from app.synthesis.service import SingleSynthesisResult, SynthesisFacade, SynthesisService

__all__ = [
    "DeckBatchResult",
    "DeckBatchService",
    "DginfraBatchProvider",
    "HttpWorkerProvider",
    "InferenceProvider",
    "InferenceRouter",
    "MockInferenceProvider",
    "NormalizedResult",
    "ProviderHealthResult",
    "SingleSynthesisResult",
    "SlideInput",
    "SpeechSegment",
    "SynthesisAudioResult",
    "SynthesisFacade",
    "SynthesisService",
    "TaiwanTextNormalizer",
    "VgpumcpSlotProvider",
]
