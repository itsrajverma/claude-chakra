"""Optional context compression for Anthropic-format message lists.

Claude Code re-sends the entire conversation on every turn, so stale tool
outputs (file reads, bash output, search results) dominate the upstream token
bill. This module shrinks those payloads *before* they are forwarded to a
provider by delegating to the optional `headroom-ai`_ package's statistical
compression pipeline (SmartCrusher + CacheAligner, ML text compression
disabled).

`headroom-ai` is an **optional** dependency. When it is not installed — or if a
compression call raises for any reason — the original messages are returned
unchanged. Compression is a token-saving optimization and must never break a
request, so every failure path is fail-open.

This module is provider-neutral: it operates on plain Anthropic-format message
dicts and knows nothing about pydantic request models or settings. The API
layer owns the model<->dict bridge and reads configuration.

.. _headroom-ai: https://pypi.org/project/headroom-ai/
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from loguru import logger

CompressFn = Callable[..., Any]

# Anthropic's standard context window; used only for headroom's internal token
# budgeting, not as a hard limit on what we forward.
DEFAULT_MODEL_LIMIT = 200_000

# "disabled" keeps headroom to its statistical compressors (SmartCrusher for
# JSON/array tool outputs, CacheAligner) and skips the Kompress ML model, so
# there is no model download, lower latency, and safer fidelity.
STATISTICAL_ONLY = "disabled"

# Resolution of the optional dependency is cached across calls.
_resolved_compress: CompressFn | None = None
_resolution_attempted = False
_unavailable_warned = False


@dataclass(frozen=True)
class CompressionOutcome:
    """Result of attempting to compress a message list.

    ``applied`` is ``True`` only when compression actually ran and produced a
    usable message list. When ``False``, ``messages`` is the unchanged input.
    """

    messages: list[dict[str, Any]]
    applied: bool = False
    tokens_before: int = 0
    tokens_after: int = 0
    tokens_saved: int = 0
    transforms_applied: list[str] = field(default_factory=list)


def _resolve_compress() -> CompressFn | None:
    """Import and cache ``headroom.compress``; return ``None`` if unavailable."""
    global _resolved_compress, _resolution_attempted
    if not _resolution_attempted:
        _resolution_attempted = True
        try:
            from headroom import compress
        except ImportError:
            _resolved_compress = None
        else:
            _resolved_compress = compress
    return _resolved_compress


def _warn_unavailable_once() -> None:
    global _unavailable_warned
    if not _unavailable_warned:
        logger.warning(
            "Context compression is enabled but the 'headroom-ai' package is "
            "not installed; forwarding messages uncompressed. Install it with "
            "'uv pip install headroom-ai' (or add the 'compression' extra)."
        )
        _unavailable_warned = True


def compress_messages(
    messages: list[dict[str, Any]],
    *,
    model: str,
    model_limit: int = DEFAULT_MODEL_LIMIT,
    protect_recent: int = 4,
    min_tokens_to_compress: int = 250,
    target_ratio: float | None = None,
    kompress_model: str = STATISTICAL_ONLY,
    compress_fn: CompressFn | None = None,
) -> CompressionOutcome:
    """Compress Anthropic-format ``messages`` via headroom; fail open.

    Args:
        messages: Anthropic-format message dicts (``role`` + ``content``).
        model: Model id, used for token counting/limits only.
        model_limit: Context window size passed to headroom's budgeter.
        protect_recent: Leave the last N messages untouched (active turn).
        min_tokens_to_compress: Skip messages smaller than this.
        target_ratio: Keep-ratio for text compression; ``None`` lets headroom
            decide. Has no effect while ``kompress_model`` is disabled.
        kompress_model: ML text-compression model id, or ``"disabled"`` for
            statistical-only compression (the default).
        compress_fn: Injected compression callable (for tests). Defaults to the
            lazily-resolved ``headroom.compress``.

    Returns:
        A :class:`CompressionOutcome`. When compression does not run (no
        messages, dependency missing, or any error), ``applied`` is ``False``
        and ``messages`` is the unchanged input.
    """
    if not messages:
        return CompressionOutcome(messages=messages)

    fn = compress_fn or _resolve_compress()
    if fn is None:
        _warn_unavailable_once()
        return CompressionOutcome(messages=messages)

    try:
        result = fn(
            messages,
            model=model,
            model_limit=model_limit,
            protect_recent=protect_recent,
            min_tokens_to_compress=min_tokens_to_compress,
            target_ratio=target_ratio,
            kompress_model=kompress_model,
        )
    except Exception as exc:
        # Fail-open: a compression failure must never break the proxied request.
        logger.warning(
            "Context compression failed ({}); forwarding messages uncompressed",
            type(exc).__name__,
        )
        return CompressionOutcome(messages=messages)

    compressed = getattr(result, "messages", None)
    if not compressed:
        return CompressionOutcome(messages=messages)

    return CompressionOutcome(
        messages=compressed,
        applied=True,
        tokens_before=int(getattr(result, "tokens_before", 0) or 0),
        tokens_after=int(getattr(result, "tokens_after", 0) or 0),
        tokens_saved=int(getattr(result, "tokens_saved", 0) or 0),
        transforms_applied=list(getattr(result, "transforms_applied", []) or []),
    )
