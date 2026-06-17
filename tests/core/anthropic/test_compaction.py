"""Tests for optional headroom-based context compression (core layer)."""

from __future__ import annotations

from typing import Any

from core.anthropic import compaction
from core.anthropic.compaction import CompressionOutcome, compress_messages


class FakeResult:
    """Mimics headroom's CompressResult duck type."""

    def __init__(self, messages, **kw):
        self.messages = messages
        self.tokens_before = kw.get("tokens_before", 0)
        self.tokens_after = kw.get("tokens_after", 0)
        self.tokens_saved = kw.get("tokens_saved", 0)
        self.transforms_applied = kw.get("transforms_applied", [])


SAMPLE_MESSAGES = [
    {"role": "user", "content": "hello"},
    {
        "role": "user",
        "content": [
            {"type": "tool_result", "tool_use_id": "t1", "content": "x" * 5000}
        ],
    },
]


def test_empty_messages_are_passthrough():
    outcome = compress_messages([], model="claude-sonnet-4-5-20250929")
    assert outcome.applied is False
    assert outcome.messages == []


def test_passthrough_when_dependency_missing(monkeypatch):
    """When headroom cannot be resolved, compression is a no-op."""
    monkeypatch.setattr(compaction, "_resolve_compress", lambda: None)

    outcome = compress_messages(SAMPLE_MESSAGES, model="m")

    assert outcome.applied is False
    assert outcome.messages is SAMPLE_MESSAGES


def test_applies_injected_compressor_and_reports_savings():
    def fake_compress(messages, **kwargs):
        compressed = [
            {"role": "user", "content": "hello"},
            {
                "role": "user",
                "content": [
                    {"type": "tool_result", "tool_use_id": "t1", "content": "x[...]"}
                ],
            },
        ]
        return FakeResult(
            compressed, tokens_before=1300, tokens_after=200, tokens_saved=1100
        )

    outcome = compress_messages(SAMPLE_MESSAGES, model="m", compress_fn=fake_compress)

    assert outcome.applied is True
    assert outcome.tokens_saved == 1100
    assert outcome.tokens_before == 1300
    assert outcome.tokens_after == 200
    assert outcome.messages[1]["content"][0]["content"] == "x[...]"


def test_forwards_config_knobs_to_compressor():
    seen: dict[str, Any] = {}

    def fake_compress(messages, **kwargs):
        seen.update(kwargs)
        return FakeResult(messages)

    compress_messages(
        SAMPLE_MESSAGES,
        model="my-model",
        protect_recent=2,
        min_tokens_to_compress=99,
        target_ratio=0.5,
        compress_fn=fake_compress,
    )

    assert seen["model"] == "my-model"
    assert seen["protect_recent"] == 2
    assert seen["min_tokens_to_compress"] == 99
    assert seen["target_ratio"] == 0.5
    # Statistical-only by default: the ML model is disabled.
    assert seen["kompress_model"] == compaction.STATISTICAL_ONLY


def test_fail_open_on_compressor_exception():
    def boom(messages, **kwargs):
        raise RuntimeError("kompress exploded")

    outcome = compress_messages(SAMPLE_MESSAGES, model="m", compress_fn=boom)

    assert outcome.applied is False
    assert outcome.messages is SAMPLE_MESSAGES


def test_empty_compressed_result_is_passthrough():
    def returns_nothing(messages, **kwargs):
        return FakeResult([])

    outcome = compress_messages(SAMPLE_MESSAGES, model="m", compress_fn=returns_nothing)

    assert outcome.applied is False
    assert outcome.messages is SAMPLE_MESSAGES


def test_outcome_is_a_frozen_dataclass():
    outcome = CompressionOutcome(messages=[], applied=False)
    assert outcome.__dataclass_params__.frozen is True
