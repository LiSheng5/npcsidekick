"""Prompt 缓存（prompt caching）契约测试 —— 全零网络。

背景与三个关键约束：
  1. Anthropic 的 system 要挂 cache_control 必须先变成 **block 数组**（字符串挂不了）。
  2. 断点打在 system 与 tools 末尾 —— 这两处**不受思考模式切换影响**，而我们的三段式
     （快回复关思考 / 主循环开思考）每次都会让消息缓存失效。
  3. 显式断点最多 4 个；我们用 3 个（system + tools 末尾 + 顶层自动缓存），留 1 个余量。
  4. 不认 cache_control 的端点（自建代理）会 400 —— 必须能自动降级重发，
     否则用户得手动关开关。
"""
from __future__ import annotations

import asyncio
import json
from typing import Any, Dict, List, Optional

import pytest

from core.anthropic_provider import (
    AnthropicError,
    AnthropicProvider,
    _cache_rejected,
    _has_cache_marks,
    _strip_cache_marks,
)
from core.openai_provider import OpenAIProvider


def _anthropic(model: str = "claude-sonnet-4-5") -> AnthropicProvider:
    return AnthropicProvider(api_key="k", base_url="https://api.anthropic.com",
                             model=model)


def _msgs(system: str = "你是老猎手。") -> List[Dict[str, Any]]:
    return [{"role": "system", "content": system},
            {"role": "user", "content": "你好"}]


_TOOLS = [
    {"type": "function", "function": {"name": "remember", "description": "记一件事",
                                      "parameters": {"type": "object", "properties": {}}}},
    {"type": "function", "function": {"name": "recall", "description": "查记忆",
                                      "parameters": {"type": "object", "properties": {}}}},
]


# ── Anthropic：system 变 block 数组并挂断点 ─────────────────


def test_system_becomes_block_array_with_breakpoint():
    body = _anthropic()._payload(_msgs(), _TOOLS, "auto", None, 4096, None, False)
    system = body["system"]
    assert isinstance(system, list), "挂 cache_control 必须先变 block 数组"
    assert system[0]["type"] == "text"
    assert system[0]["text"] == "你是老猎手。"
    assert system[0]["cache_control"] == {"type": "ephemeral"}


def test_tools_breakpoint_on_last_tool_only():
    """断点打在**最后一个**工具上 —— 缓存的是整个 tools 前缀。"""
    body = _anthropic()._payload(_msgs(), _TOOLS, "auto", None, 4096, None, False)
    tools = body["tools"]
    assert "cache_control" not in tools[0]
    assert tools[-1]["cache_control"] == {"type": "ephemeral"}


def test_top_level_cache_control_enables_auto_caching():
    """顶层 cache_control = 自动缓存，断点自己跟着对话往前走。"""
    body = _anthropic()._payload(_msgs(), _TOOLS, "auto", None, 4096, None, False)
    assert body["cache_control"] == {"type": "ephemeral"}


def test_breakpoint_count_within_limit():
    """显式断点上限 4 个 —— 我们用 3 个，留 1 个余量给自动缓存扩展。"""
    body = _anthropic()._payload(_msgs(), _TOOLS, "auto", None, 4096, None, False)
    count = (sum(1 for b in body["system"] if "cache_control" in b)
             + sum(1 for t in body["tools"] if "cache_control" in t)
             + (1 if "cache_control" in body else 0))
    assert count == 3
    assert count <= 4


def test_thinking_mode_switch_keeps_system_and_tools_marks():
    """三段式的关键：思考开关变化时，system / tools 的断点必须还在。

    思考参数一变消息缓存就失效，但 system / tools 不受影响 —— 这正是
    我们把显式断点打在这两处的原因（只靠顶层自动缓存会被快回复段打掉）。
    """
    provider = _anthropic()
    thinking_on = provider._payload(_msgs(), _TOOLS, "auto", None, 8192, "high", False)
    thinking_off = provider._payload(_msgs(), _TOOLS, "auto", None, 8192, "off", False)

    for body in (thinking_on, thinking_off):
        assert body["system"][0]["cache_control"] == {"type": "ephemeral"}
        assert body["tools"][-1]["cache_control"] == {"type": "ephemeral"}


# ── 开关与 TTL ──────────────────────────────────────────────


def test_cache_disabled_by_env(monkeypatch):
    """NPC_PROMPT_CACHE=0 → 一个标记都不发，system 退回字符串。"""
    monkeypatch.setenv("NPC_PROMPT_CACHE", "0")
    body = _anthropic()._payload(_msgs(), _TOOLS, "auto", None, 4096, None, False)
    assert isinstance(body["system"], str), "关掉缓存时 system 应保持字符串"
    assert "cache_control" not in body
    assert all("cache_control" not in t for t in body["tools"])


def test_cache_enabled_by_default(monkeypatch):
    monkeypatch.delenv("NPC_PROMPT_CACHE", raising=False)
    body = _anthropic()._payload(_msgs(), _TOOLS, "auto", None, 4096, None, False)
    assert "cache_control" in body


def test_ttl_1h_when_requested(monkeypatch):
    monkeypatch.setenv("NPC_PROMPT_CACHE_TTL", "1h")
    body = _anthropic()._payload(_msgs(), _TOOLS, "auto", None, 4096, None, False)
    assert body["cache_control"] == {"type": "ephemeral", "ttl": "1h"}
    assert body["system"][0]["cache_control"]["ttl"] == "1h"


def test_ttl_defaults_to_5min_no_field(monkeypatch):
    """默认 5 分钟 —— 不写 ttl 字段（写错值会 400）。"""
    monkeypatch.delenv("NPC_PROMPT_CACHE_TTL", raising=False)
    body = _anthropic()._payload(_msgs(), _TOOLS, "auto", None, 4096, None, False)
    assert "ttl" not in body["cache_control"]


def test_ttl_garbage_falls_back_to_default(monkeypatch):
    monkeypatch.setenv("NPC_PROMPT_CACHE_TTL", "banana")
    body = _anthropic()._payload(_msgs(), _TOOLS, "auto", None, 4096, None, False)
    assert "ttl" not in body["cache_control"]


# ── 边界：不崩 ──────────────────────────────────────────────


def test_no_system_no_tools_still_ok():
    body = _anthropic()._payload([{"role": "user", "content": "U"}], None,
                                 "auto", None, 4096, None, False)
    assert "system" not in body
    assert body["cache_control"] == {"type": "ephemeral"}


def test_empty_system_string_not_wrapped():
    body = _anthropic()._payload([{"role": "system", "content": "   "},
                                  {"role": "user", "content": "U"}],
                                 None, "auto", None, 4096, None, False)
    assert "system" not in body


def test_user_extra_body_can_override(monkeypatch):
    """用户透传最后合并 —— 能覆盖我们打的标记。"""
    monkeypatch.setenv("NPC_LLM_EXTRA_BODY",
                       json.dumps({"cache_control": {"type": "ephemeral", "ttl": "1h"}}))
    body = _anthropic()._payload(_msgs(), _TOOLS, "auto", None, 4096, None, False)
    assert body["cache_control"]["ttl"] == "1h"


# ── 端点不认缓存标记 → 自动降级 ────────────────────────────


def test_has_cache_marks_detects_all_three_places():
    body = _anthropic()._payload(_msgs(), _TOOLS, "auto", None, 4096, None, False)
    assert _has_cache_marks(body)

    assert _has_cache_marks({"cache_control": {"type": "ephemeral"}})
    assert _has_cache_marks({"system": [{"type": "text", "text": "x",
                                         "cache_control": {}}]})
    assert _has_cache_marks({"tools": [{"name": "a", "cache_control": {}}]})
    assert not _has_cache_marks({"system": "plain string", "tools": [{"name": "a"}]})


def test_strip_cache_marks_reverts_system_to_string():
    """降级重发时 system 要退回字符串 —— 不认 cache_control 的端点通常也不认 block 数组。"""
    body = _anthropic()._payload(_msgs(), _TOOLS, "auto", None, 4096, None, False)
    stripped = _strip_cache_marks(body)

    assert isinstance(stripped["system"], str)
    assert stripped["system"] == "你是老猎手。"
    assert "cache_control" not in stripped
    assert all("cache_control" not in t for t in stripped["tools"])
    assert not _has_cache_marks(stripped)


def test_strip_keeps_other_fields():
    body = _anthropic()._payload(_msgs(), _TOOLS, "auto", None, 4096, "high", False)
    stripped = _strip_cache_marks(body)
    assert stripped["model"] == "claude-sonnet-4-5"
    assert stripped["max_tokens"] == 4096
    assert stripped["thinking"]["type"] == "enabled"
    assert len(stripped["tools"]) == 2


def test_cache_rejected_only_on_400_with_marks():
    body = _anthropic()._payload(_msgs(), _TOOLS, "auto", None, 4096, None, False)

    yes = AnthropicError("cache_control: unexpected field", status_code=400)
    assert _cache_rejected(yes, body)

    # 非 400 不算（5xx 是服务端问题，重发也是白重发）
    assert not _cache_rejected(AnthropicError("boom", status_code=500), body)
    # 没打标记的请求，400 不该被当成"缓存被拒"
    assert not _cache_rejected(yes, {"system": "plain"})


def test_cache_rejected_matches_wording_variants():
    body = {"cache_control": {"type": "ephemeral"}}
    for msg in ("cache_control is not supported",
                "Invalid cache breakpoint",
                "unknown field cache control"):
        assert _cache_rejected(AnthropicError(msg, status_code=400), body), msg


def test_chat_retries_without_cache_on_rejection(monkeypatch):
    """chat() 遇到"不认缓存"的 400 → 去掉标记重发一次，拿到正常结果。"""
    provider = _anthropic()
    calls: List[dict] = []

    def fake_post(body: dict) -> dict:
        calls.append(body)
        if _has_cache_marks(body):
            raise AnthropicError("cache_control: extra inputs not permitted",
                                 status_code=400)
        return {"content": [{"type": "text", "text": "好"}],
                "stop_reason": "end_turn", "model": "claude-sonnet-4-5",
                "usage": {"input_tokens": 10, "output_tokens": 2}}

    monkeypatch.setattr(provider, "_post", fake_post)
    resp = provider.chat(_msgs(), tools=_TOOLS)

    assert resp.content == "好"
    assert len(calls) == 2, "应该重发一次"
    assert _has_cache_marks(calls[0])
    assert not _has_cache_marks(calls[1])


def test_chat_does_not_retry_on_other_400(monkeypatch):
    """普通 400（比如参数写错）不该重发 —— 掩盖真问题。"""
    provider = _anthropic()
    calls: List[dict] = []

    def fake_post(body: dict) -> dict:
        calls.append(body)
        raise AnthropicError("max_tokens: must be positive", status_code=400)

    monkeypatch.setattr(provider, "_post", fake_post)
    with pytest.raises(AnthropicError):
        provider.chat(_msgs(), tools=_TOOLS)
    assert len(calls) == 1


def test_stream_retries_without_cache_before_first_chunk(monkeypatch):
    """stream() 首包之前被拒 → 去掉标记重发（已吐内容则不重发，避免台词重复）。"""
    provider = _anthropic()
    seen: List[dict] = []

    async def fake_chunks(body: dict):
        seen.append(body)
        if _has_cache_marks(body):
            raise AnthropicError("cache breakpoint not supported", status_code=400)
        from core.types import StreamChunk
        yield StreamChunk(content="嗯", model="claude-sonnet-4-5", index=1)
        yield StreamChunk(finish_reason="stop", model="claude-sonnet-4-5", index=2)

    monkeypatch.setattr(provider, "_chunks", fake_chunks)

    async def run():
        return [c async for c in provider.stream(_msgs(), tools=_TOOLS)]

    chunks = asyncio.run(run())
    assert "".join(c.content for c in chunks) == "嗯"
    assert len(seen) == 2
    assert not _has_cache_marks(seen[1])


# ── OpenAI：自动缓存 + prompt_cache_key ─────────────────────


def _openai(base_url: str = "https://api.openai.com/v1",
            model: str = "gpt-5") -> OpenAIProvider:
    return OpenAIProvider(api_key="k", base_url=base_url, model=model)


def test_openai_sends_cache_key_on_official_endpoint():
    kwargs = _openai()._build_kwargs(_msgs(), tools=_TOOLS)
    key = (kwargs.get("extra_body") or {}).get("prompt_cache_key")
    assert key and key.startswith("npc-")


def test_openai_no_cache_key_on_non_official():
    """DeepSeek / 自建代理不认这个字段，发过去可能 400 —— 一律不发。"""
    for url, model in (("https://api.deepseek.com", "deepseek-v4"),
                       ("http://localhost:8080/v1", "my-model"),
                       ("https://openrouter.ai/api/v1", "anthropic/claude-x")):
        kwargs = _openai(url, model)._build_kwargs(_msgs(), tools=_TOOLS)
        assert "prompt_cache_key" not in (kwargs.get("extra_body") or {}), url


def test_openai_cache_key_stable_for_same_system():
    """同角色卡的对话共享 key（不抢 15 RPM 配额），换角色卡就分开。"""
    a = _openai()._build_kwargs(_msgs("你是老猎手"), tools=_TOOLS)
    b = _openai()._build_kwargs(
        [{"role": "system", "content": "你是老猎手"},
         {"role": "user", "content": "另一句话"}], tools=_TOOLS)
    c = _openai()._build_kwargs(_msgs("你是铁匠"), tools=_TOOLS)

    ka = a["extra_body"]["prompt_cache_key"]
    assert ka == b["extra_body"]["prompt_cache_key"], "同 system 应共享 key"
    assert ka != c["extra_body"]["prompt_cache_key"], "不同角色卡应分开"


def test_openai_cache_key_merges_with_thinking_params():
    """缓存 key 要与思考参数共存于 extra_body，不能互相覆盖。

    OpenAI 官方端点的思考方言只有顶层 reasoning_effort，没有 thinking 开关
    （见 openai_provider._thinking_params），所以这里断言的是"两者都在"。
    """
    kwargs = _openai()._build_kwargs(_msgs(), tools=_TOOLS, reasoning_effort="high")
    extra = kwargs["extra_body"]
    assert "prompt_cache_key" in extra
    assert extra.get("reasoning_effort") == "high"
    assert "thinking" not in extra       # 官方端点不发 thinking 开关


def test_openai_no_cache_key_without_system():
    """没有稳定前缀就没有分组意义 —— 不发。"""
    kwargs = _openai()._build_kwargs([{"role": "user", "content": "U"}], tools=_TOOLS)
    assert "prompt_cache_key" not in (kwargs.get("extra_body") or {})


def test_openai_cache_key_disabled_by_env(monkeypatch):
    monkeypatch.setenv("NPC_PROMPT_CACHE", "0")
    kwargs = _openai()._build_kwargs(_msgs(), tools=_TOOLS)
    assert "prompt_cache_key" not in (kwargs.get("extra_body") or {})
