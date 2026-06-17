"""Bridge optional headroom context compression into the request pipeline.

Converts the pydantic :class:`MessagesRequest` to/from the Anthropic-format
dicts that :func:`core.anthropic.compress_messages` expects, gates on settings,
and emits a trace event with the realized token savings. Every failure path is
fail-open: the original request is returned unchanged so compression can never
break a proxied call.
"""

from __future__ import annotations

from loguru import logger

from config.settings import Settings
from core.anthropic import compress_messages
from core.trace import trace_event

from .models.anthropic import Message, MessagesRequest


def compress_request(request: MessagesRequest, settings: Settings) -> MessagesRequest:
    """Return ``request`` with its messages compressed, or unchanged.

    No-op (returns the same object) when compression is disabled, the optional
    ``headroom-ai`` dependency is missing, nothing was compressed, or the
    compressed output cannot be re-validated into the request model.
    """
    if not settings.enable_context_compression:
        return request

    try:
        raw_messages = [m.model_dump(exclude_none=True) for m in request.messages]
    except Exception as exc:
        logger.warning(
            "Context compression skipped: could not serialize messages ({})",
            type(exc).__name__,
        )
        return request

    target_ratio = settings.context_compression_target_ratio or None
    outcome = compress_messages(
        raw_messages,
        model=request.model,
        protect_recent=settings.context_compression_protect_recent,
        min_tokens_to_compress=settings.context_compression_min_tokens,
        target_ratio=target_ratio,
    )
    if not outcome.applied:
        return request

    try:
        rebuilt = [Message.model_validate(m) for m in outcome.messages]
    except Exception as exc:
        # The compressed payload didn't round-trip back into our model; rather
        # than forward something we can't validate, keep the original.
        logger.warning(
            "Context compression output rejected ({}); using original messages",
            type(exc).__name__,
        )
        return request

    trace_event(
        stage="routing",
        event="api.optimization.context_compressed",
        source="api",
        model=request.model,
        tokens_before=outcome.tokens_before,
        tokens_after=outcome.tokens_after,
        tokens_saved=outcome.tokens_saved,
    )
    logger.debug(
        "Context compression: {} -> {} tokens (saved {})",
        outcome.tokens_before,
        outcome.tokens_after,
        outcome.tokens_saved,
    )
    return request.model_copy(update={"messages": rebuilt})
