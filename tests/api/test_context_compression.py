"""Tests for the API-layer context-compression bridge."""

from __future__ import annotations

from types import SimpleNamespace

from api.context_compression import compress_request
from api.models.anthropic import (
    ContentBlockToolResult,
    Message,
    MessagesRequest,
)
from config.settings import Settings
from core.anthropic import compaction


def _settings(monkeypatch, **env: str) -> Settings:
    """Build Settings from env vars (the alias-backed config path)."""
    monkeypatch.setitem(Settings.model_config, "env_file", ())
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    return Settings()


def _request() -> MessagesRequest:
    return MessagesRequest(
        model="claude-sonnet-4-5-20250929",
        max_tokens=100,
        messages=[
            Message(role="user", content="please analyze the repo"),
            Message(
                role="user",
                content=[
                    ContentBlockToolResult(
                        type="tool_result",
                        tool_use_id="t1",
                        content="LINE\n" * 2000,
                    )
                ],
            ),
        ],
    )


def test_disabled_returns_same_object(monkeypatch):
    settings = _settings(monkeypatch, ENABLE_CONTEXT_COMPRESSION="false")
    req = _request()
    assert compress_request(req, settings) is req


def test_enabled_compresses_and_rebuilds(monkeypatch):
    def fake_compress(messages, **kwargs):
        out = [dict(m) for m in messages]
        # Shrink the tool_result block's content.
        out[1]["content"][0]["content"] = "LINE[...]"
        return SimpleNamespace(
            messages=out,
            tokens_before=4100,
            tokens_after=300,
            tokens_saved=3800,
            transforms_applied=["smartcrusher"],
        )

    monkeypatch.setattr(compaction, "_resolve_compress", lambda: fake_compress)

    settings = _settings(monkeypatch, ENABLE_CONTEXT_COMPRESSION="true")
    req = _request()
    result = compress_request(req, settings)

    assert result is not req
    block = result.messages[1].content[0]
    assert isinstance(block, ContentBlockToolResult)
    assert block.content == "LINE[...]"
    # The user's typed prompt is untouched.
    assert result.messages[0].content == "please analyze the repo"


def test_enabled_but_dependency_missing_is_noop(monkeypatch):
    monkeypatch.setattr(compaction, "_resolve_compress", lambda: None)
    settings = _settings(monkeypatch, ENABLE_CONTEXT_COMPRESSION="true")
    req = _request()
    assert compress_request(req, settings) is req


def test_invalid_compressed_output_falls_back(monkeypatch):
    def fake_compress(messages, **kwargs):
        # A role that our Message model rejects -> validation fails.
        return SimpleNamespace(
            messages=[{"role": "banana", "content": "nope"}],
            tokens_before=10,
            tokens_after=5,
            tokens_saved=5,
            transforms_applied=[],
        )

    monkeypatch.setattr(compaction, "_resolve_compress", lambda: fake_compress)
    settings = _settings(monkeypatch, ENABLE_CONTEXT_COMPRESSION="true")
    req = _request()
    # Fail-open: invalid output is rejected, original request is kept.
    assert compress_request(req, settings) is req


def test_target_ratio_zero_passed_as_none(monkeypatch):
    seen: dict = {}

    def fake_compress(messages, **kwargs):
        seen.update(kwargs)
        return SimpleNamespace(
            messages=list(messages),
            tokens_before=1,
            tokens_after=1,
            tokens_saved=0,
            transforms_applied=[],
        )

    monkeypatch.setattr(compaction, "_resolve_compress", lambda: fake_compress)
    settings = _settings(
        monkeypatch,
        ENABLE_CONTEXT_COMPRESSION="true",
        CONTEXT_COMPRESSION_TARGET_RATIO="0.0",
    )
    compress_request(_request(), settings)
    assert seen["target_ratio"] is None
