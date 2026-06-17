"""Tests for the Z.ai provider (OpenAI-compatible Coding Plan API)."""

from contextlib import asynccontextmanager
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from providers.base import ProviderConfig
from providers.zai import ZAI_DEFAULT_BASE, ZaiProvider


class MockMessage:
    def __init__(self, role, content):
        self.role = role
        self.content = content


class MockBlock:
    def __init__(self, **kwargs):
        for key, value in kwargs.items():
            setattr(self, key, value)


class MockRequest:
    def __init__(self, **kwargs):
        self.model = "glm-4.6"
        self.messages = [MockMessage("user", "Hello")]
        self.max_tokens = 100
        self.temperature = 0.5
        self.top_p = 0.9
        self.system = "System prompt"
        self.stop_sequences = None
        self.tools = []
        self.extra_body = {}
        self.thinking = MagicMock()
        self.thinking.enabled = True
        for key, value in kwargs.items():
            setattr(self, key, value)


@pytest.fixture
def zai_config():
    return ProviderConfig(
        api_key="test_zai_key",
        base_url=ZAI_DEFAULT_BASE,
        rate_limit=10,
        rate_window=60,
        enable_thinking=True,
    )


@pytest.fixture(autouse=True)
def mock_rate_limiter():
    """Mock the global rate limiter to prevent waiting."""

    @asynccontextmanager
    async def _slot():
        yield

    with patch("providers.openai_compat.GlobalRateLimiter") as mock:
        instance = mock.get_scoped_instance.return_value

        async def _passthrough(fn, *args, **kwargs):
            return await fn(*args, **kwargs)

        instance.execute_with_retry = AsyncMock(side_effect=_passthrough)
        instance.concurrency_slot.side_effect = _slot
        yield instance


@pytest.fixture
def zai_provider(zai_config):
    return ZaiProvider(zai_config)


def test_init(zai_config):
    """Test provider initialization."""
    with patch("providers.openai_compat.AsyncOpenAI") as mock_openai:
        provider = ZaiProvider(zai_config)
        assert provider._api_key == "test_zai_key"
        assert provider._base_url == ZAI_DEFAULT_BASE
        mock_openai.assert_called_once()


def test_base_url_constant():
    """ZAI_DEFAULT_BASE points to the Z.ai Coding Plan endpoint."""
    assert ZAI_DEFAULT_BASE == "https://api.z.ai/api/coding/paas/v4"


def test_base_url_falls_back_to_default():
    """An empty config base_url falls back to ZAI_DEFAULT_BASE."""
    with patch("providers.openai_compat.AsyncOpenAI"):
        provider = ZaiProvider(
            ProviderConfig(
                api_key="test_zai_key",
                base_url=None,
                rate_limit=10,
                rate_window=60,
            )
        )
        assert provider._base_url == ZAI_DEFAULT_BASE


def test_build_request_body_basic(zai_provider):
    """Basic request body conversion works for Z.ai."""
    req = MockRequest()
    body = zai_provider._build_request_body(req)

    assert body["model"] == "glm-4.6"
    assert body["messages"][0]["role"] == "system"


def test_build_request_body_orders_system_before_user(zai_provider):
    """The system prompt is converted into a leading system message."""
    req = MockRequest()
    body = zai_provider._build_request_body(req)

    assert body["messages"][0]["role"] == "system"
    assert body["messages"][1]["role"] == "user"


@pytest.mark.asyncio
async def test_stream_response_text(zai_provider):
    """Text content deltas are emitted as text blocks."""
    req = MockRequest()

    mock_chunk = MagicMock()
    mock_chunk.choices = [
        MagicMock(
            delta=MagicMock(
                content="Hello back!",
                reasoning_content=None,
                tool_calls=None,
            ),
            finish_reason="stop",
        )
    ]
    mock_chunk.usage = MagicMock(completion_tokens=5, prompt_tokens=10)

    async def mock_stream():
        yield mock_chunk

    with patch.object(
        zai_provider._client.chat.completions, "create", new_callable=AsyncMock
    ) as mock_create:
        mock_create.return_value = mock_stream()

        events = [event async for event in zai_provider.stream_response(req)]

        assert any(
            '"text_delta"' in event and "Hello back!" in event for event in events
        )


@pytest.mark.asyncio
async def test_stream_response_reasoning_content(zai_provider):
    """reasoning_content deltas are emitted as thinking blocks."""
    req = MockRequest()

    mock_chunk = MagicMock()
    mock_chunk.choices = [
        MagicMock(
            delta=MagicMock(
                content=None,
                reasoning_content="Thinking...",
                tool_calls=None,
            ),
            finish_reason="stop",
        )
    ]
    mock_chunk.usage = MagicMock(completion_tokens=2, prompt_tokens=10)

    async def mock_stream():
        yield mock_chunk

    with patch.object(
        zai_provider._client.chat.completions, "create", new_callable=AsyncMock
    ) as mock_create:
        mock_create.return_value = mock_stream()

        events = [event async for event in zai_provider.stream_response(req)]

        assert any(
            '"thinking_delta"' in event and "Thinking..." in event for event in events
        )


@pytest.mark.asyncio
async def test_cleanup(zai_provider):
    """cleanup closes every per-key OpenAI client in the pool."""
    mock_client = AsyncMock()
    zai_provider._clients_by_key = {"test_zai_key": mock_client}

    await zai_provider.cleanup()

    mock_client.close.assert_called_once()
