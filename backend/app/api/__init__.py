"""A4.1 REST API, Bearer auth, SSE event bus, and OpenAI-compatible speech adapter."""

from app.api.rest import (
    BearerAuthMiddleware,
    EventBus,
    MetricsRegistry,
    api_router,
    create_rest_router,
    verify_bearer_token,
)

__all__ = [
    "BearerAuthMiddleware",
    "EventBus",
    "MetricsRegistry",
    "api_router",
    "create_rest_router",
    "verify_bearer_token",
]
