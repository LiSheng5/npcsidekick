"""快回复段（NPC_FAST_ACK）契约测试 —— 全零网络。

口径：
  · 开关默认关；关 = 原行为（第一轮就带工具、不插快回复）；
  · 开且 adapter 在线声明了动作：先跑一段「思考显式关、不带工具」的快回复，台词先于 action 帧到达，
    随后的工具循环带着这句话继续；
  · 没有动作可用 / 快回复失败 → 退回原行为，不拖垮回合。
"""
from __future__ import annotations

import asyncio
import json

import pytest

import turn
from conftest import ACTIONS, FakeExecutor, FakeProvider
from core import llm_runtime
from core.client import LLMClient

PERSONA = {"id": "shu", "name": "叔", "identity": "部落的老猎手",
           "personality": "寡言直接", "speech_style": "短句，不废话",
           "rules": {"replies": {}, "fallback": "嗯，火塘边坐着说。"}}
URL = "http://127.0.0.1:8766/execute"

# 回合级动作条目：Registry.tool_capabilities() 的形态（条目自带 execute_url）
CAPS_ENTRIES = [{**a, "execute_url": URL} for a in ACTIONS]

COOK_TURNS = [
    {"text": "好，我去做。"},                                                   # 快回复段
    {"tool_calls": [{"name": "cook", "arguments": {"dish": "面"}}]},            # 工具轮
    {"text": "开火了。"},                                                       # 动作后的台词
]


async def _run(provider, store_dir, *, capabilities=CAPS_ENTRIES, executor=None):
    out = []
    async for raw in turn.stream_turn(
            llm=LLMClient(provider=provider), npc_id="shu", message="去做碗面",
            persona=PERSONA, capabilities=capabilities,
            adapter="mygame", executor=executor or FakeExecutor(), lock=asyncio.Lock(),
            store_dir=store_dir, execute_timeout=lambda: 5.0,
            summary_scheduler=turn.SummaryScheduler()):
        out.append(json.loads(raw.split("data: ", 1)[1]))
    return out


def _types(frames):
    return [f["type"] for f in frames]


def test_default_off_keeps_original_flow(tmp_store, monkeypatch):
    monkeypatch.delenv("NPC_FAST_ACK", raising=False)
    provider = FakeProvider(turns=[{"tool_calls": [{"name": "cook", "arguments": {"dish": "面"}}]},
                                   {"text": "开火了。"}])
    frames = asyncio.run(_run(provider, tmp_store))

    assert len(provider.stream_calls) == 2
    assert provider.stream_calls[0]["tools"]            # 第一轮就带工具
    assert _types(frames)[-3:] == ["delta", "action", "done"] or "action" in _types(frames)


def test_fast_ack_speaks_before_action(tmp_store, monkeypatch):
    monkeypatch.setenv("NPC_FAST_ACK", "1")
    provider = FakeProvider(turns=COOK_TURNS)
    executor = FakeExecutor()
    frames = asyncio.run(_run(provider, tmp_store, executor=executor))

    kinds = _types(frames)
    assert kinds.index("delta") < kinds.index("action")
    assert kinds[-1] == "done"
    first_text = "".join(f["text"] for f in frames if f["type"] == "delta")
    assert first_text.startswith("好，我去做。")
    assert [c["payload"]["action"] for c in executor.calls] == ["cook"]

    fast, slow = provider.stream_calls[0], provider.stream_calls[1]
    assert fast["tools"] is None                         # 快回复段不带任何工具
    assert fast["reasoning_effort"] == "off"             # 思考显式关
    assert slow["tools"]                                 # 慢决策段带动作工具
    # FakeProvider 记的是同一个 messages 列表的引用（后续轮还会往里追加），
    # 所以按位置找「快回复那句话」，而不是取列表末尾
    msgs = slow["messages"]
    i = msgs.index({"role": "assistant", "content": "好，我去做。"})   # 说出口的话在上下文里
    assert msgs[i + 1]["role"] == "user"                 # 紧跟中性续话：请求不以 assistant 结尾


def test_fast_ack_skipped_without_actions(tmp_store, monkeypatch):
    """adapter 没报到 / 没给执行接口：没有动作可决策，不插快回复。"""
    monkeypatch.setenv("NPC_FAST_ACK", "1")
    provider = FakeProvider(turns=[{"text": "嗯。"}])
    asyncio.run(_run(provider, tmp_store, capabilities=None))

    assert len(provider.stream_calls) == 1


def test_fast_ack_failure_falls_back_to_original_flow(tmp_store, monkeypatch):
    monkeypatch.setenv("NPC_FAST_ACK", "1")

    class FlakyFirst(FakeProvider):
        async def stream(self, *a, **kw):
            if not self.stream_calls:                    # 只有第一次（快回复段）失败
                self.stream_calls.append({"messages": a[0] if a else kw.get("messages"),
                                          "tools": kw.get("tools"),
                                          "reasoning_effort": kw.get("reasoning_effort")})
                raise RuntimeError("boom")
            async for chunk in super().stream(*a, **kw):
                yield chunk

    provider = FlakyFirst(turns=[{"tool_calls": [{"name": "cook", "arguments": {"dish": "面"}}]},
                                 {"text": "开火了。"}])
    executor = FakeExecutor()
    frames = asyncio.run(_run(provider, tmp_store, executor=executor))

    assert [c["payload"]["action"] for c in executor.calls] == ["cook"]   # 动作照常执行
    assert "action" in _types(frames) and _types(frames)[-1] == "done"


def test_fast_ack_trace_flag(tmp_store, monkeypatch):
    monkeypatch.setenv("NPC_FAST_ACK", "1")
    trace = turn._TurnTrace(t_start=0.0)
    trace.fast_ack = True
    assert trace.record("shu", "x", turn._TurnRun())["fast_ack"] is True


def test_fast_thinking_effort_respects_unsupported_flag(tmp_store):
    llm_runtime.reset_runtime_overrides()
    assert llm_runtime.fast_thinking_effort(store_dir=tmp_store) == "off"
    llm_runtime.apply_llm_settings({"thinking_unsupported": True}, store_dir=tmp_store)
    try:
        assert llm_runtime.fast_thinking_effort(store_dir=tmp_store) is None
    finally:
        llm_runtime.reset_runtime_overrides()
