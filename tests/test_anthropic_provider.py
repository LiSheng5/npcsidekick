"""AnthropicProvider 协议转换测试 —— 全零网络。

口径：Claude 走原生 Messages API（system 在顶层、工具是 content block），
转换错了就是 400，所以这里把「消息 / 工具 / 思考预算 / 流式事件」四块逐条钉住；
另加路由测试，保证 OpenRouter 这类网关上的 claude 模型不被抢走。
"""
from __future__ import annotations

import asyncio
import json
import re

import httpx
import pytest

from core import factory
from core.anthropic_provider import (
    AnthropicConnectionError,
    AnthropicError,
    AnthropicProvider,
    _error_text,
    _sse_events,
)
from core.client import _is_retryable
from core.openai_provider import OpenAIProvider
from turn import _ToolCallBuffer


def _provider(**kwargs) -> AnthropicProvider:
    """不联网的 Provider 实例（只测请求体拼装，不发请求）。"""
    return AnthropicProvider(api_key="k", base_url="https://api.anthropic.com",
                             model="claude-sonnet-4-5", **kwargs)


def _run(coro):
    return asyncio.run(coro)


class _FakeResp:
    """假 httpx.Response —— 只用到 status_code / text / json()。"""

    def __init__(self, payload=None, status_code=200, text=""):
        self.status_code = status_code
        self._payload = payload
        self.text = text or (json.dumps(payload, ensure_ascii=False)
                             if payload is not None else "")

    def json(self):
        if self._payload is None:
            raise ValueError("not json")
        return self._payload


# ── 路由：Claude 原生 vs OpenAI 兼容 ─────────────────────

def test_claude_model_without_endpoint_uses_anthropic_provider():
    provider = factory.create_provider(api_key="sk-ant", model_name="claude-sonnet-4-5")
    assert isinstance(provider, AnthropicProvider)
    assert provider.base_url == "https://api.anthropic.com"


def test_claude_with_v1_suffix_does_not_double_v1():
    provider = AnthropicProvider(api_key="k", base_url="https://api.anthropic.com/v1",
                                 model="claude-sonnet-4-5")
    assert provider._url() == "https://api.anthropic.com/v1/messages"


def test_gateway_keeps_openai_path_for_claude_models():
    """OpenRouter / 自建网关上的 anthropic/claude-* 是 OpenAI 格式 —— 不能被抢走。"""
    provider = factory.create_provider(api_key="k", model_name="anthropic/claude-sonnet-4",
                                       base_url="https://openrouter.ai/api/v1")
    assert isinstance(provider, OpenAIProvider)


def test_resolve_llm_config_infers_anthropic_endpoint():
    status = factory.resolve_llm_config(api_key="k", model_name="claude-opus-4-1",
                                        base_url="")
    assert status["ready"] is True
    assert status["source"] == "inferred"
    assert status["base_url"] == "https://api.anthropic.com"


def test_list_models_uses_anthropic_url_and_headers(tmp_store, monkeypatch):
    """控制台「连接并拉取模型」：Anthropic 是 /v1/models + x-api-key，不是 Bearer。"""
    from core import llm_runtime

    seen = {}

    def fake_get(url, headers=None, timeout=None):
        seen["url"], seen["headers"] = url, headers
        return _FakeResp(payload={"data": [{"id": "claude-sonnet-4-5"}]})

    monkeypatch.setattr(httpx, "get", fake_get)
    res = llm_runtime.list_remote_models(base_url="https://api.anthropic.com",
                                         api_key="sk-ant", store_dir=tmp_store)

    assert seen["url"] == "https://api.anthropic.com/v1/models"
    assert seen["headers"]["x-api-key"] == "sk-ant"
    assert "Authorization" not in seen["headers"]
    assert res["models"] == ["claude-sonnet-4-5"]


# ── 消息转换 ────────────────────────────────────────────

def test_system_moves_to_top_level_and_leaves_messages(monkeypatch):
    # 关掉缓存：开启时 system 会变成带 cache_control 的 block 数组，
    # 这里测的是协议转换本身（system 提到顶层、messages 里不留 system）。
    # block 数组形状见 test_prompt_cache.py。
    monkeypatch.setenv("NPC_PROMPT_CACHE", "0")
    body = _provider()._payload(
        [{"role": "system", "content": "你是苍。"},
         {"role": "user", "content": "在吗"}],
        None, "auto", None, None, None, stream=False)

    assert body["system"] == "你是苍。"
    assert all(m["role"] != "system" for m in body["messages"])
    assert body["messages"][0]["content"][0] == {"type": "text", "text": "在吗"}


def test_assistant_tool_calls_become_tool_use_and_results_become_tool_result():
    body = _provider()._payload([
        {"role": "user", "content": "做饭"},
        {"role": "assistant", "content": "好，我去。", "tool_calls": [{
            "id": "toolu_1", "type": "function",
            "function": {"name": "cook", "arguments": "{\"dish\": \"面\"}"}}]},
        {"role": "tool", "tool_call_id": "toolu_1", "content": "面煮好了"},
    ], None, "auto", None, None, None, stream=False)

    assistant = body["messages"][1]
    assert assistant["role"] == "assistant"
    assert {"type": "text", "text": "好，我去。"} in assistant["content"]
    tool_use = [b for b in assistant["content"] if b["type"] == "tool_use"][0]
    assert tool_use == {"type": "tool_use", "id": "toolu_1", "name": "cook",
                        "input": {"dish": "面"}}

    tool_turn = body["messages"][2]
    assert tool_turn["role"] == "user"                # 工具结果必须是 user 消息
    assert tool_turn["content"] == [{"type": "tool_result", "tool_use_id": "toolu_1",
                                     "content": "面煮好了"}]


def test_consecutive_tool_results_merge_into_one_user_message():
    body = _provider()._payload([
        {"role": "user", "content": "开始"},
        {"role": "assistant", "content": "", "tool_calls": [
            {"id": "a", "function": {"name": "cook", "arguments": "{}"}},
            {"id": "b", "function": {"name": "goto", "arguments": "{}"}}]},
        {"role": "tool", "tool_call_id": "a", "content": "好"},
        {"role": "tool", "tool_call_id": "b", "content": "到了"},
    ], None, "auto", None, None, None, stream=False)

    last = body["messages"][-1]
    assert last["role"] == "user"
    assert [b["tool_use_id"] for b in last["content"]] == ["a", "b"]
    assert len(body["messages"]) == 3                 # 两个 tool 消息合成一条


def test_empty_tool_content_gets_placeholder():
    """空工具结果会被 Anthropic 拒收，给占位而不是原样发。"""
    body = _provider()._payload([
        {"role": "user", "content": "开始"},
        {"role": "assistant", "content": "", "tool_calls": [
            {"id": "a", "function": {"name": "cook", "arguments": "{}"}}]},
        {"role": "tool", "tool_call_id": "a", "content": ""},
    ], None, "auto", None, None, None, stream=False)
    assert body["messages"][-1]["content"][0]["content"] == "（空）"


# ── 工具定义 ────────────────────────────────────────────

def test_tools_convert_to_input_schema(monkeypatch):
    # 关掉缓存：开启时最后一个工具会带 cache_control 断点（见 test_prompt_cache.py），
    # 这里测的是 OpenAI tools → Anthropic {name, description, input_schema} 的转换本身。
    monkeypatch.setenv("NPC_PROMPT_CACHE", "0")
    body = _provider()._payload(
        [{"role": "user", "content": "hi"}],
        [{"type": "function", "function": {
            "name": "cook", "description": "做饭",
            "parameters": {"type": "object", "properties": {"dish": {"type": "string"}}}}}],
        "auto", None, None, None, stream=False)

    assert body["tools"] == [{
        "name": "cook", "description": "做饭",
        "input_schema": {"type": "object", "properties": {"dish": {"type": "string"}}},
    }]
    assert "tool_choice" not in body                  # auto 是默认值，不发


def test_missing_parameters_becomes_empty_object_schema():
    body = _provider()._payload(
        [{"role": "user", "content": "hi"}],
        [{"type": "function", "function": {"name": "cook"}}],
        "auto", None, None, None, stream=False)
    assert body["tools"][0]["input_schema"] == {"type": "object", "properties": {}}


def test_non_ascii_tool_name_is_sanitized_and_mapped_back(monkeypatch):
    """中文动作名直接发会 400：发别名，响应里映射回原名（上层只认原名）。"""
    provider = _provider()
    body = provider._payload(
        [{"role": "user", "content": "抱抱"}],
        [{"type": "function", "function": {"name": "拥抱", "parameters": {}}}],
        "auto", None, None, None, stream=False)

    alias = body["tools"][0]["name"]
    assert re.match(r"^[A-Za-z0-9_-]{1,64}$", alias) and alias != "拥抱"

    monkeypatch.setattr(httpx, "post", lambda *a, **k: _FakeResp(payload={
        "model": "claude-sonnet-4-5", "stop_reason": "tool_use",
        "content": [{"type": "tool_use", "id": "toolu_1", "name": alias, "input": {}}],
        "usage": {"input_tokens": 3, "output_tokens": 2},
    }))
    resp = provider.chat([{"role": "user", "content": "抱抱"}], tools=[
        {"type": "function", "function": {"name": "拥抱", "parameters": {}}}])
    assert resp.tool_calls[0].function.name == "拥抱"


# ── 思考预算 ────────────────────────────────────────────

def test_thinking_budget_capped_by_max_tokens():
    """max_tokens 必须严格大于 budget：预算按 max_tokens 压顶（留 1024 给正文）。"""
    body = _provider()._payload([{"role": "user", "content": "hi"}], None, "auto",
                                None, 8192, "high", stream=False)
    assert body["thinking"] == {"type": "enabled", "budget_tokens": 7168}
    assert "temperature" not in body                  # 开思考时温度只能是 1，干脆不发


def test_thinking_off_sends_temperature():
    body = _provider()._payload([{"role": "user", "content": "hi"}], None, "auto",
                                None, None, "off", stream=False)
    assert "thinking" not in body
    assert body["temperature"] == pytest.approx(0.2)


def test_small_max_tokens_skips_thinking():
    """预算压到 1024 以下就干脆不开 —— 硬开会 400。"""
    body = _provider()._payload([{"role": "user", "content": "hi"}], None, "auto",
                                None, 2000, "high", stream=False)
    assert "thinking" not in body


def test_thinking_needs_replayable_blocks_for_tool_turns():
    """带工具的 assistant 轮没有配套思考块 → 这次一个思考参数都不发（防 400）。"""
    messages = [
        {"role": "user", "content": "做饭"},
        {"role": "assistant", "content": "", "tool_calls": [
            {"id": "toolu_unknown", "function": {"name": "cook", "arguments": "{}"}}]},
        {"role": "tool", "tool_call_id": "toolu_unknown", "content": "好了"},
    ]
    body = _provider()._payload(messages, None, "auto", None, 8192, "high", stream=False)
    assert "thinking" not in body


def test_thinking_blocks_are_replayed_after_tool_round(monkeypatch):
    """同一进程内的工具轮：思考块（含 signature）必须原样带回去。"""
    provider = _provider()
    monkeypatch.setattr(httpx, "post", lambda *a, **k: _FakeResp(payload={
        "model": "claude-sonnet-4-5", "stop_reason": "tool_use",
        "content": [{"type": "thinking", "thinking": "先想", "signature": "sig-1"},
                    {"type": "tool_use", "id": "toolu_7", "name": "cook", "input": {}}],
        "usage": {"input_tokens": 3, "output_tokens": 2},
    }))

    provider.chat([{"role": "user", "content": "做饭"}], tools=[
        {"type": "function", "function": {"name": "cook", "parameters": {}}}],
        reasoning_effort="high")

    body = provider._payload([
        {"role": "user", "content": "做饭"},
        {"role": "assistant", "content": "", "tool_calls": [
            {"id": "toolu_7", "function": {"name": "cook", "arguments": "{}"}}]},
        {"role": "tool", "tool_call_id": "toolu_7", "content": "好了"},
    ], None, "auto", None, 8192, "high", stream=False)

    assert body["thinking"]["type"] == "enabled"
    first = body["messages"][1]["content"][0]
    assert first == {"type": "thinking", "thinking": "先想", "signature": "sig-1"}


def test_multiple_tool_turns_disable_thinking():
    """旧工具轮的思考块不该再回传：多个带工具的 assistant 轮 → 干脆不开思考。"""
    provider = _provider()
    provider._thinking_by_call = {"a": [{"type": "thinking", "thinking": "x",
                                       "signature": "s"}],
                                  "b": [{"type": "thinking", "thinking": "y",
                                         "signature": "t"}]}
    messages = [
        {"role": "user", "content": "开始"},
        {"role": "assistant", "content": "", "tool_calls": [
            {"id": "a", "function": {"name": "cook", "arguments": "{}"}}]},
        {"role": "tool", "tool_call_id": "a", "content": "好"},
        {"role": "assistant", "content": "", "tool_calls": [
            {"id": "b", "function": {"name": "cook", "arguments": "{}"}}]},
        {"role": "tool", "tool_call_id": "b", "content": "好"},
    ]
    assert "thinking" not in provider._payload(messages, None, "auto", None, 8192,
                                              "high", stream=False)


# ── 非流式响应 ──────────────────────────────────────────

def test_chat_parses_content_usage_and_finish_reason(monkeypatch):
    monkeypatch.setattr(httpx, "post", lambda *a, **k: _FakeResp(payload={
        "model": "claude-sonnet-4-5", "stop_reason": "end_turn",
        "content": [{"type": "text", "text": "嗯，火塘边坐着说。"}],
        "usage": {"input_tokens": 11, "output_tokens": 7},
    }))
    resp = _provider().chat([{"role": "user", "content": "在吗"}])

    assert resp.content == "嗯，火塘边坐着说。"
    assert resp.finish_reason == "stop"
    assert resp.usage.prompt_tokens == 11 and resp.usage.completion_tokens == 7


def test_chat_maps_tool_use_stop_reason_and_arguments(monkeypatch):
    monkeypatch.setattr(httpx, "post", lambda *a, **k: _FakeResp(payload={
        "model": "claude-sonnet-4-5", "stop_reason": "tool_use",
        "content": [{"type": "tool_use", "id": "toolu_2", "name": "cook",
                     "input": {"dish": "面"}}],
        "usage": {"input_tokens": 1, "output_tokens": 1},
    }))
    resp = _provider().chat([{"role": "user", "content": "做饭"}],
                            tools=[{"type": "function",
                                    "function": {"name": "cook", "parameters": {}}}])

    assert resp.finish_reason == "tool_calls"
    call = resp.tool_calls[0]
    assert call.id == "toolu_2" and call.function.name == "cook"
    assert json.loads(call.function.arguments) == {"dish": "面"}


def test_http_error_carries_status_for_retry(monkeypatch):
    body = json.dumps({"type": "error",
                       "error": {"type": "overloaded_error", "message": "过载了"}})
    monkeypatch.setattr(httpx, "post", lambda *a, **k: _FakeResp(
        status_code=529, payload={"type": "error",
                                  "error": {"message": "过载了"}}, text=body))

    with pytest.raises(AnthropicError) as exc:
        _provider().chat([{"role": "user", "content": "在吗"}])

    assert "过载了" in str(exc.value)
    assert exc.value.status_code == 529
    assert _is_retryable(exc.value) is True            # 5xx 会被 core.client 补试
    assert _is_retryable(AnthropicError("bad", 400)) is False
    assert _is_retryable(AnthropicConnectionError("断连")) is True


# ── 流式解析 ────────────────────────────────────────────

def _fake_events(events: list):
    """把一串事件对象当成 SSE 流喂给 stream()（绕开网络）。"""
    async def gen(_body):
        for event in events:
            yield event
    return gen


def test_stream_maps_text_and_tool_use_for_turn_buffer():
    provider = _provider()
    provider._events = _fake_events([
        {"type": "message_start", "message": {"model": "claude-sonnet-4-5"}},
        {"type": "content_block_start", "index": 0,
         "content_block": {"type": "text", "text": ""}},
        {"type": "content_block_delta", "index": 0,
         "delta": {"type": "text_delta", "text": "好，"}},
        {"type": "content_block_stop", "index": 0},
        {"type": "content_block_start", "index": 1,
         "content_block": {"type": "tool_use", "id": "toolu_9", "name": "cook"}},
        {"type": "content_block_delta", "index": 1,
         "delta": {"type": "input_json_delta", "partial_json": "{\"dish\":"}},
        {"type": "content_block_delta", "index": 1,
         "delta": {"type": "input_json_delta", "partial_json": "\"面\"}"}},
        {"type": "content_block_stop", "index": 1},
        {"type": "message_delta", "delta": {"stop_reason": "tool_use"}},
        {"type": "message_stop"},
    ])

    async def collect():
        chunks = []
        async for chunk in provider.stream([{"role": "user", "content": "做饭"}], tools=[
                {"type": "function", "function": {"name": "cook", "parameters": {}}}]):
            chunks.append(chunk)
        return chunks

    chunks = _run(collect())

    assert "".join(c.content for c in chunks) == "好，"
    assert chunks[-1].finish_reason == "tool_calls"

    # 用 turn 自己的缓冲器拼一遍 —— 参数分片、名字只发一次，都要能拼回完整调用
    buffers = {}
    for chunk in chunks:
        if chunk.has_tool_call:
            delta = chunk.tool_call_delta
            buffers.setdefault(int(delta.get("index") or 0), _ToolCallBuffer()).feed(delta)
    call = buffers[1].finalize(1)
    assert call == {"id": "toolu_9", "name": "cook", "args": {"dish": "面"}}


def test_stream_collects_thinking_with_signature_for_replay():
    provider = _provider()
    provider._events = _fake_events([
        {"type": "content_block_start", "index": 0,
         "content_block": {"type": "thinking", "thinking": ""}},
        {"type": "content_block_delta", "index": 0,
         "delta": {"type": "thinking_delta", "thinking": "先想"}},
        {"type": "content_block_delta", "index": 0,
         "delta": {"type": "signature_delta", "signature": "sig-9"}},
        {"type": "content_block_stop", "index": 0},
        {"type": "content_block_start", "index": 1,
         "content_block": {"type": "tool_use", "id": "toolu_5", "name": "cook"}},
        {"type": "content_block_delta", "index": 1,
         "delta": {"type": "input_json_delta", "partial_json": "{}"}},
        {"type": "content_block_stop", "index": 1},
        {"type": "message_delta", "delta": {"stop_reason": "tool_use"}},
    ])

    async def collect():
        return [c async for c in provider.stream([{"role": "user", "content": "做饭"}],
                                                 reasoning_effort="high")]

    chunks = _run(collect())
    assert any(c.has_reasoning for c in chunks)
    assert provider._thinking_by_call["toolu_5"] == [
        {"type": "thinking", "thinking": "先想", "signature": "sig-9"}]


def test_sse_events_skips_noise_and_bad_lines():
    lines = [
        "event: message_start",
        'data: {"type": "message_start"}',
        "",
        "data: [DONE]",
        "data: { 半截",
        ": keep-alive",
        'data: {"type": "message_stop"}',
    ]

    async def source():
        for line in lines:
            yield line

    async def collect():
        return [e async for e in _sse_events(source())]

    assert _run(collect()) == [{"type": "message_start"}, {"type": "message_stop"}]


def test_stream_raises_on_mid_stream_error_event():
    provider = _provider()
    provider._events = _fake_events([
        {"type": "error", "error": {"type": "overloaded_error", "message": "过载了"}},
    ])

    async def collect():
        return [c async for c in provider.stream([{"role": "user", "content": "在吗"}])]

    with pytest.raises(AnthropicError) as exc:
        _run(collect())
    assert "过载了" in str(exc.value)


# ── 思考参数被端点拒绝：去掉重发一次 ─────────────────────

def test_chat_falls_back_when_endpoint_rejects_thinking(monkeypatch):
    """老模型/代理不认 budget_tokens → 去掉思考重发，别让每轮都 400。"""
    seen = []
    rejected = json.dumps({"type": "error", "error": {
        "message": "thinking is not supported for this model"}})

    def fake_post(url, headers=None, **kwargs):
        seen.append(kwargs.get("json"))
        if len(seen) == 1:
            return _FakeResp(status_code=400, text=rejected)
        return _FakeResp(payload={"model": "claude-x", "stop_reason": "end_turn",
                                  "content": [{"type": "text", "text": "好"}],
                                  "usage": {"input_tokens": 1, "output_tokens": 1}})

    monkeypatch.setattr(httpx, "post", fake_post)
    resp = _provider().chat([{"role": "user", "content": "在吗"}], reasoning_effort="high")

    assert resp.content == "好"
    assert "thinking" in seen[0] and "thinking" not in seen[1]
    assert seen[1]["temperature"] == pytest.approx(0.2)   # 回退后温度照常发


def test_stream_falls_back_once_before_emitting():
    provider = _provider()
    calls = {"n": 0}

    async def events(body):
        calls["n"] += 1
        if calls["n"] == 1:
            raise AnthropicError(_error_text(400, json.dumps(
                {"type": "error", "error": {"message": "thinking is unsupported"}})), 400)
        yield {"type": "content_block_start", "index": 0,
               "content_block": {"type": "text", "text": ""}}
        yield {"type": "content_block_delta", "index": 0,
               "delta": {"type": "text_delta", "text": "好"}}

    provider._events = events

    async def collect():
        return [c async for c in provider.stream([{"role": "user", "content": "在吗"}],
                                                 reasoning_effort="high")]

    chunks = _run(collect())
    assert "".join(c.content for c in chunks) == "好"    # 没有重复台词
    assert calls["n"] == 2


def test_bad_request_unrelated_to_thinking_is_not_retried(monkeypatch):
    calls = []
    rejected = json.dumps({"type": "error", "error": {"message": "max_tokens invalid"}})

    def fake_post(url, headers=None, **kwargs):
        calls.append(kwargs.get("json"))
        return _FakeResp(status_code=400, text=rejected)

    monkeypatch.setattr(httpx, "post", fake_post)
    with pytest.raises(AnthropicError) as exc:
        _provider().chat([{"role": "user", "content": "在吗"}], reasoning_effort="high")
    assert exc.value.status_code == 400
    assert len(calls) == 1                              # 只发一次，不瞎重试
