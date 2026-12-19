"""provider 层 usage 提取的测试 —— 全零网络。

为什么单独测：流式下 usage 是**单独一个尾帧**，两个 provider 拿到它的方式完全不同
（OpenAI 靠 stream_options.include_usage 产生的无 choices 帧；Anthropic 靠
message_start + message_delta 两条事件拼）。以前这两处都被 `continue` 丢掉了，
成本计量等于零 —— 这类丢失是静默的，只有测试能钉住。
"""
from __future__ import annotations

import asyncio
import json
from typing import Any, AsyncGenerator, Dict, List, Optional

import pytest

from core.types import StreamChunk, Usage


# ── OpenAI 侧：usage 帧是「没有 choices、只有 usage」的那一帧 ──


class _FakeUsage:
    def __init__(self, prompt: int, completion: int):
        self.prompt_tokens = prompt
        self.completion_tokens = completion
        self.prompt_tokens_details = None


class _FakeDelta:
    def __init__(self, content: Optional[str] = None):
        self.content = content
        self.tool_calls = None
        self.reasoning_content = None
        self.reasoning = None
        self.model_extra = None


class _FakeChoice:
    def __init__(self, content: Optional[str] = None, finish: Optional[str] = None):
        self.delta = _FakeDelta(content) if content is not None or finish else None
        self.finish_reason = finish


class _FakeEvent:
    """模拟 OpenAI 流式的一帧。choices 为空 + 有 usage = usage 帧。"""

    def __init__(self, choices: Optional[List[_FakeChoice]] = None,
                 usage: Any = None, model: str = "gpt-x"):
        self.choices = choices or []
        self.usage = usage
        self.model = model


class _FakeStreamResponse:
    def __init__(self, events: List[_FakeEvent]):
        self._events = events

    def __aiter__(self):
        async def gen():
            for e in self._events:
                yield e
        return gen()


def _openai_provider_with_events(events: List[_FakeEvent]):
    """造一个 OpenAIProvider，把它的异步客户端换成回放指定事件序列的假货。"""
    from core.openai_provider import OpenAIProvider

    provider = OpenAIProvider(api_key="k", base_url="https://api.openai.com/v1",
                              model="gpt-x")

    class _FakeCompletions:
        async def create(self, **kwargs):
            return _FakeStreamResponse(events)

    class _FakeChat:
        completions = _FakeCompletions()

    class _FakeAsyncClient:
        chat = _FakeChat()

    provider._async_client = _FakeAsyncClient()   # type: ignore[assignment]
    return provider


async def _collect(provider, **kwargs) -> List[StreamChunk]:
    return [c async for c in provider.stream([{"role": "user", "content": "hi"}], **kwargs)]


def test_openai_stream_emits_usage_tail_frame():
    """usage 帧以前被 `if choice is None: continue` 丢掉 —— 现在必须带出来。"""
    events = [
        _FakeEvent(choices=[_FakeChoice(content="你")]),
        _FakeEvent(choices=[_FakeChoice(finish="stop")]),
        _FakeEvent(usage=_FakeUsage(1234, 56)),          # 尾帧：没有 choices
    ]
    provider = _openai_provider_with_events(events)
    chunks = asyncio.run(_collect(provider))

    with_usage = [c for c in chunks if c.usage is not None]
    assert len(with_usage) == 1
    assert with_usage[0].usage.prompt_tokens == 1234
    assert with_usage[0].usage.completion_tokens == 56


def test_openai_stream_without_usage_frame_yields_none():
    """端点没开 include_usage → 不发 usage 帧（上层按"没拿到"处理）。"""
    events = [
        _FakeEvent(choices=[_FakeChoice(content="你")]),
        _FakeEvent(choices=[_FakeChoice(finish="stop")]),
    ]
    provider = _openai_provider_with_events(events)
    chunks = asyncio.run(_collect(provider))
    assert all(c.usage is None for c in chunks)


def test_openai_usage_frame_does_not_swallow_content():
    """加了 usage 分支不能把正常内容帧吞掉。"""
    events = [
        _FakeEvent(choices=[_FakeChoice(content="你好")]),
        _FakeEvent(usage=_FakeUsage(10, 2)),
        _FakeEvent(choices=[_FakeChoice(finish="stop")]),
    ]
    provider = _openai_provider_with_events(events)
    chunks = asyncio.run(_collect(provider))
    assert "".join(c.content for c in chunks) == "你好"
    assert any(c.usage is not None for c in chunks)


def test_openai_usage_attached_to_choices_frame_is_captured():
    """DeepSeek 实测：usage 挂在 finish_reason 那一帧上（choices 非空），不是独立尾帧。

    以前只在 `not event.choices` 时取 usage，这类端点整帧被漏掉 → 账本一条都没有。
    """
    events = [
        _FakeEvent(choices=[_FakeChoice(content="好")]),
        _FakeEvent(choices=[_FakeChoice(finish="stop")], usage=_FakeUsage(35, 2)),
    ]
    provider = _openai_provider_with_events(events)
    chunks = asyncio.run(_collect(provider))

    assert "".join(c.content for c in chunks) == "好"
    assert any(c.finish_reason == "stop" for c in chunks)   # finish 帧没被吞
    with_usage = [c for c in chunks if c.usage is not None]
    assert len(with_usage) == 1
    assert with_usage[0].usage.prompt_tokens == 35
    assert with_usage[0].usage.completion_tokens == 2


# ── Anthropic 侧：usage 分在 message_start 与 message_delta 两处 ──


def _anthropic_provider_with_events(events: List[Dict[str, Any]]):
    from core.anthropic_provider import AnthropicProvider

    provider = AnthropicProvider(api_key="k", base_url="https://api.anthropic.com",
                                model="claude-sonnet-4-5")

    async def fake_events(body: dict) -> AsyncGenerator[Dict[str, Any], None]:
        for e in events:
            yield e

    provider._events = fake_events          # type: ignore[assignment]
    return provider


def test_anthropic_stream_merges_input_and_output_tokens():
    """input_tokens 在 message_start，output_tokens 在 message_delta —— 要合成一个。"""
    events = [
        {"type": "message_start",
         "message": {"model": "claude-sonnet-4-5",
                     "usage": {"input_tokens": 800, "cache_read_input_tokens": 200}}},
        {"type": "content_block_delta",
         "index": 0, "delta": {"type": "text_delta", "text": "好"}},
        {"type": "message_delta",
         "delta": {"stop_reason": "end_turn"},
         "usage": {"output_tokens": 42}},
    ]
    provider = _anthropic_provider_with_events(events)
    chunks = asyncio.run(_collect(provider))

    with_usage = [c for c in chunks if c.usage is not None]
    assert len(with_usage) == 1
    u = with_usage[0].usage
    assert u.prompt_tokens == 800
    assert u.completion_tokens == 42
    assert u.cache_read_tokens == 200


def test_anthropic_stream_without_usage_yields_none():
    events = [
        {"type": "message_start", "message": {"model": "claude-x"}},
        {"type": "content_block_delta",
         "index": 0, "delta": {"type": "text_delta", "text": "嗯"}},
        {"type": "message_delta", "delta": {"stop_reason": "end_turn"}},
    ]
    provider = _anthropic_provider_with_events(events)
    chunks = asyncio.run(_collect(provider))
    assert all(c.usage is None for c in chunks)


def test_anthropic_later_message_delta_wins():
    """output_tokens 是累计值 —— 最后一次 message_delta 才是终值。"""
    events = [
        {"type": "message_start",
         "message": {"model": "claude-x", "usage": {"input_tokens": 10}}},
        {"type": "message_delta", "delta": {}, "usage": {"output_tokens": 5}},
        {"type": "message_delta", "delta": {"stop_reason": "end_turn"},
         "usage": {"output_tokens": 99}},
    ]
    provider = _anthropic_provider_with_events(events)
    chunks = asyncio.run(_collect(provider))
    u = [c for c in chunks if c.usage is not None][0].usage
    assert u.completion_tokens == 99


def test_anthropic_content_not_swallowed_by_usage_tracking():
    events = [
        {"type": "message_start",
         "message": {"model": "claude-x", "usage": {"input_tokens": 1}}},
        {"type": "content_block_delta",
         "index": 0, "delta": {"type": "text_delta", "text": "甲"}},
        {"type": "content_block_delta",
         "index": 0, "delta": {"type": "text_delta", "text": "乙"}},
        {"type": "message_delta", "delta": {"stop_reason": "end_turn"},
         "usage": {"output_tokens": 2}},
    ]
    provider = _anthropic_provider_with_events(events)
    chunks = asyncio.run(_collect(provider))
    assert "".join(c.content for c in chunks) == "甲乙"


# ── base.usage_of：非流式归一 ───────────────────────────────


def test_usage_of_normalizes_non_stream_response():
    from core.base import ProviderProtocol
    from core.types import LLMResponse

    class P(ProviderProtocol):
        @property
        def model_name(self) -> str:
            return "m"

        def chat(self, messages, tools=None, tool_choice="auto", temperature=None,
                 max_tokens=None, response_format=None, reasoning_effort=None):
            raise NotImplementedError

        def stream(self, messages, tools=None, tool_choice="auto", temperature=None,
                   max_tokens=None, reasoning_effort=None):
            raise NotImplementedError

    resp = LLMResponse(content="", tool_calls=[], finish_reason="stop",
                       model="m", usage={"prompt_tokens": 3, "completion_tokens": 4})
    assert P().usage_of(resp).total_tokens == 7


def test_usage_of_handles_missing_usage():
    """resp 没有 usage 属性 / usage 是 None → 全 0，不抛。"""
    from core.base import ProviderProtocol
    from core.types import LLMResponse

    class P(ProviderProtocol):
        @property
        def model_name(self) -> str:
            return "m"

        def chat(self, messages, tools=None, tool_choice="auto", temperature=None,
                 max_tokens=None, response_format=None, reasoning_effort=None):
            raise NotImplementedError

        def stream(self, messages, tools=None, tool_choice="auto", temperature=None,
                   max_tokens=None, reasoning_effort=None):
            raise NotImplementedError

    resp = LLMResponse(content="", tool_calls=[], finish_reason="stop",
                       model="m", usage=None)
    assert P().usage_of(resp).total_tokens == 0
