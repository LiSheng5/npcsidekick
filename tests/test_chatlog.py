"""chatlog.py 测试 —— 持久聊天记录 + 滚动摘要。"""
from __future__ import annotations

import json

import pytest

import chatlog
from core.client import LLMResponse


# ── 追加 / 读取 ──────────────────────────────────────────

def test_append_and_load(tmp_store):
    chatlog.append_turn("cang", "你好", "嗯，坐吧。", store_dir=tmp_store)
    chatlog.append_turn("cang", "今天吃什么", "锅里煮着面。", store_dir=tmp_store)
    chatlog.append_turn("cang", "好", "吃吧。", store_dir=tmp_store)

    lines = chatlog.chat_path("cang", store_dir=tmp_store).read_text("utf-8").splitlines()
    assert len(lines) == 6                                   # 每轮两行：用户一行 + 助手一行
    msgs = chatlog.load_turns("cang", store_dir=tmp_store)
    assert [m["role"] for m in msgs] == ["user", "assistant"] * 3
    assert msgs[0]["content"] == "你好" and msgs[1]["content"] == "嗯，坐吧。"


def test_play_channel_is_isolated_from_main(tmp_store):
    """试对话通道（play）与主对话（main）各用各的文件：记录 / 摘要 / 删除互不影响。"""
    chatlog.append_turn("cang", "主问", "主答", store_dir=tmp_store)
    chatlog.append_turn("cang", "试问", "试答", store_dir=tmp_store,
                        channel=chatlog.CHANNEL_PLAY)

    assert chatlog.chat_path("cang", tmp_store, chatlog.CHANNEL_PLAY).name == "cang_play_chat.jsonl"
    assert [m["content"] for m in chatlog.load_turns("cang", store_dir=tmp_store)] == ["主问", "主答"]
    assert [m["content"] for m in chatlog.load_turns(
        "cang", store_dir=tmp_store, channel=chatlog.CHANNEL_PLAY)] == ["试问", "试答"]

    chatlog._save_summary("cang", "主摘要", 0, store_dir=tmp_store)
    chatlog._save_summary("cang", "试摘要", 0, store_dir=tmp_store, channel=chatlog.CHANNEL_PLAY)
    assert chatlog.load_summary("cang", store_dir=tmp_store)["summary"] == "主摘要"
    assert chatlog.load_summary(
        "cang", store_dir=tmp_store, channel=chatlog.CHANNEL_PLAY)["summary"] == "试摘要"

    # build_history 各读各的：主对话看不到试对话内容，反之亦然
    hist_main = chatlog.build_history("cang", None, store_dir=tmp_store, summarize=False)
    hist_play = chatlog.build_history("cang", None, store_dir=tmp_store, summarize=False,
                                      channel=chatlog.CHANNEL_PLAY)
    assert "主摘要" in hist_main[0]["content"] and "试摘要" not in hist_main[0]["content"]
    assert [m["content"] for m in hist_main[1:]] == ["主问", "主答"]
    assert "试摘要" in hist_play[0]["content"] and "主摘要" not in hist_play[0]["content"]
    assert [m["content"] for m in hist_play[1:]] == ["试问", "试答"]

    # 删除试对话只删 play 通道的记录与摘要
    res = chatlog.delete_chat("cang", store_dir=tmp_store, channel=chatlog.CHANNEL_PLAY)
    assert res["chat_removed"] is True and res["summary_removed"] is True
    assert chatlog.load_turns("cang", store_dir=tmp_store,
                              channel=chatlog.CHANNEL_PLAY) == []
    assert chatlog.load_summary("cang", store_dir=tmp_store,
                                channel=chatlog.CHANNEL_PLAY)["summary"] == ""
    assert [m["content"] for m in chatlog.load_turns("cang", store_dir=tmp_store)] == ["主问", "主答"]
    assert chatlog.load_summary("cang", store_dir=tmp_store)["summary"] == "主摘要"

    with pytest.raises(ValueError):
        chatlog.chat_path("cang", tmp_store, "../evil")
    with pytest.raises(ValueError):
        chatlog.load_turns("cang", store_dir=tmp_store, channel="other")


def test_load_limit_and_missing_file(tmp_store):
    for i in range(3):
        chatlog.append_turn("cang", f"问{i}", f"答{i}", store_dir=tmp_store)

    assert [m["content"] for m in chatlog.load_turns("cang", limit=2,
                                                     store_dir=tmp_store)] == ["问2", "答2"]
    assert chatlog.load_turns("cang", limit=0, store_dir=tmp_store) == []
    assert chatlog.load_turns("nobody", store_dir=tmp_store) == []


def test_bad_line_is_skipped(tmp_store):
    path = chatlog.chat_path("cang", store_dir=tmp_store)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps({"role": "user", "content": "好的"}) + "\n"
        + "{半行坏掉" + "\n"
        + json.dumps({"role": "assistant", "content": "嗯"}) + "\n",
        encoding="utf-8")

    msgs = chatlog.load_turns("cang", store_dir=tmp_store)
    assert [m["content"] for m in msgs] == ["好的", "嗯"]


def test_bad_byte_line_is_skipped(tmp_store):
    """非法 UTF-8 的坏行也按"坏行"跳过 —— 一个坏字节不许炸掉整份记录。"""
    path = chatlog.chat_path("cang", store_dir=tmp_store)
    path.parent.mkdir(parents=True, exist_ok=True)
    bad_line = b'{"role": "user", "content": "\xff\xfe' + "坏字节".encode("utf-8") + b'"}\n'
    path.write_bytes(
        json.dumps({"role": "user", "content": "好的"}, ensure_ascii=False).encode("utf-8") + b"\n"
        + bad_line
        + json.dumps({"role": "assistant", "content": "嗯"}, ensure_ascii=False).encode("utf-8") + b"\n")

    msgs = chatlog.load_turns("cang", store_dir=tmp_store)
    assert [m["content"] for m in msgs] == ["好的", "嗯"]


# ── token 估算与裁剪 ─────────────────────────────────────

def test_estimate_tokens():
    assert chatlog.estimate_tokens("") == 0
    assert chatlog.estimate_tokens("你好世界") == 4            # CJK 1 字 1 token
    assert chatlog.estimate_tokens("hello world") == 3        # 11 字符 → ceil(11/4)
    assert chatlog.estimate_tokens("你好abc") == 3            # 2 + ceil(3/4)


def test_select_recent_respects_budget():
    turns = [{"role": "user", "content": "字" * 10},
             {"role": "assistant", "content": "字" * 10},
             {"role": "user", "content": "字" * 10}]

    assert len(chatlog.select_recent(turns, 1000)) == 3
    assert [m["content"] for m in chatlog.select_recent(turns, 10)] == ["字" * 10]   # 至少留最新一条
    assert chatlog.select_recent([], 10) == []


# ── 滚动摘要（本小节把阈值压到 5%，便于触发；保留最近 3 轮）────────

def _fill(store, npc_id: str, rounds: int, size: int = 10):
    for i in range(rounds):
        chatlog.append_turn(npc_id, "问" * size + str(i), "答" * size + str(i),
                            store_dir=store)


def _ratio_env(monkeypatch, window: str = "8000", ratio: str = "0.05"):
    """窗口 × 比例 = 压缩阈值（8000 × 0.05 → 400）；硬上限放开，避免干扰断言。

    窗口不能低于 8000（config 的下限校验），要压阈值就调比例。"""
    monkeypatch.setenv("NPC_CONTEXT_WINDOW", window)
    monkeypatch.setenv("NPC_SUMMARY_RATIO", ratio)
    monkeypatch.setenv("NPC_BUDGET_HISTORY", "1000000")


def test_no_summary_below_ratio(tmp_store, make_provider, monkeypatch):
    """prompt_tokens 低于窗口 × 比例（400）→ 不摘要、不惊动 LLM。"""
    _ratio_env(monkeypatch)                               # 阈值 = 8000 × 0.05 = 400
    _fill(tmp_store, "cang", 5)
    provider = make_provider()

    assert chatlog.summary_limit(store_dir=tmp_store) == 400
    assert chatlog.needs_summary("cang", 399, store_dir=tmp_store) is False
    assert chatlog.maybe_summarize("cang", provider, prompt_tokens=399,
                                   store_dir=tmp_store) is None
    assert not chatlog.summary_path("cang", store_dir=tmp_store).exists()
    assert provider.chat_calls == []                      # 没到阈值不惊动 LLM


def test_summary_folds_to_keep_recent_rounds(tmp_store, make_provider, monkeypatch):
    """prompt_tokens ≥ 阈值且旧轮次多于 3 轮 → 压缩；build_history = 摘要 + 恰好最近 3 轮。"""
    _ratio_env(monkeypatch)                               # 阈值 = 400，默认保留最近 3 轮
    _fill(tmp_store, "cang", 6, size=20)                              # 12 条消息
    provider = make_provider(turns=[{"text": "前情：玩家问过吃饭的事。"}])

    assert chatlog.needs_summary("cang", 400, store_dir=tmp_store) is True
    summary = chatlog.maybe_summarize("cang", provider, prompt_tokens=500,
                                      store_dir=tmp_store)

    assert summary == "前情：玩家问过吃饭的事。"
    state = chatlog.load_summary("cang", store_dir=tmp_store)
    assert state["summary"] == summary
    assert state["covered"] == 6                           # 12 条 - 保留 3 轮(6 条)
    assert state["updated_at"] > 0
    # 摘要 + 恰好最近 3 轮（6 条），一条不多一条不少
    history = chatlog.build_history("cang", provider, store_dir=tmp_store,
                                    summarize=False)
    assert len(history) == 7
    assert "前情：玩家问过吃饭的事。" in history[0]["content"]
    assert [m["role"] for m in history[1:]] == ["user", "assistant"] * 3


def test_summary_rolls_forward(tmp_store, make_provider, monkeypatch):
    """摘要之后又涨到阈值 → 再次触发；新摘要把前情摘要合并进来。"""
    _ratio_env(monkeypatch)
    monkeypatch.setenv("NPC_SUMMARY_KEEP_RECENT", "1")
    _fill(tmp_store, "cang", 5, size=20)
    provider = make_provider(turns=[{"text": "第一版摘要"}, {"text": "第二版摘要"}])

    chatlog.maybe_summarize("cang", provider, prompt_tokens=500, store_dir=tmp_store)
    _fill(tmp_store, "cang", 3, size=20)                              # 再来 3 轮，又越过阈值
    second = chatlog.maybe_summarize("cang", provider, prompt_tokens=500,
                                     store_dir=tmp_store)

    assert second == "第二版摘要"
    assert chatlog.load_summary("cang", store_dir=tmp_store)["covered"] == 14
    prompt = provider.chat_calls[1]["messages"][1]["content"]
    assert "前情摘要：第一版摘要" in prompt                   # 旧摘要参与滚动合并
    assert "问" not in prompt.split("前情摘要：")[0]          # 摘要消息排在最前


def test_summary_keeps_chatlog_when_llm_fails(tmp_store, make_provider, monkeypatch):
    from conftest import BoomProvider

    _ratio_env(monkeypatch)
    _fill(tmp_store, "cang", 5, size=20)
    before = len(chatlog.load_turns("cang", store_dir=tmp_store))

    assert chatlog.maybe_summarize("cang", BoomProvider(), prompt_tokens=500,
                                   store_dir=tmp_store) is None
    assert len(chatlog.load_turns("cang", store_dir=tmp_store)) == before
    assert not chatlog.summary_path("cang", store_dir=tmp_store).exists()


def test_summary_skipped_when_nothing_to_fold(tmp_store, make_provider, monkeypatch):
    """只有 3 轮（= 保留窗口）→ 没有可压的旧轮次，即使提示远超阈值也不触发。"""
    _ratio_env(monkeypatch)                               # 默认保留最近 3 轮
    _fill(tmp_store, "cang", 3, size=20)
    provider = make_provider()

    assert chatlog.needs_summary("cang", 10**6, store_dir=tmp_store) is False
    assert chatlog.maybe_summarize("cang", provider, prompt_tokens=10**6,
                                   store_dir=tmp_store) is None
    assert provider.chat_calls == []


# ── 分片折叠：老积压多片滚完，每片不超限，失败不回退 ─────────

class _FailAfterProvider:
    """前 ok_slices 次 chat 返回摘要，之后抛异常（模拟折叠中途 LLM 挂掉）。"""

    def __init__(self, ok_slices: int):
        self.ok_slices = ok_slices
        self.chat_calls: list = []

    def chat(self, messages, tools=None, tool_choice="auto", temperature=None,
             max_tokens=None, response_format=None, reasoning_effort=None):
        self.chat_calls.append({"messages": messages, "reasoning_effort": reasoning_effort})
        if len(self.chat_calls) > self.ok_slices:
            raise RuntimeError("boom")
        return LLMResponse(content="摘要片段%d" % len(self.chat_calls), tool_calls=[],
                           finish_reason="stop", model="fail-after", usage=None)


def test_summary_slices_large_backlog_within_cap(tmp_store, make_provider, monkeypatch):
    """约 200K token 积压 + 窗口 32K → 分多片完成，每片输入 ≤ 窗口 × 0.3。"""
    monkeypatch.setenv("NPC_CONTEXT_WINDOW", "32000")
    monkeypatch.setenv("NPC_BUDGET_HISTORY", "1000000")
    for i in range(50):                                    # 每轮 ≈ 4K token → ≈ 200K
        chatlog.append_turn("cang", "问" * 2000 + str(i), "答" * 2000 + str(i),
                            store_dir=tmp_store)
    provider = make_provider(turns=[{"text": "第%d片摘要" % i} for i in range(40)])

    summary = chatlog.maybe_summarize("cang", provider, store_dir=tmp_store)

    assert summary is not None
    cap = int(32000 * 0.3)
    assert len(provider.chat_calls) > 1                    # 分多片，不是一整块
    for call in provider.chat_calls:                       # 每片输入都不超限
        assert chatlog.estimate_tokens(call["messages"][1]["content"]) <= cap
    state = chatlog.load_summary("cang", store_dir=tmp_store)
    assert state["covered"] == 100 - 2 * 3                 # 全部可压轮次压完，只留最近 3 轮
    assert state["summary"] == summary


def test_summary_slice_failure_keeps_covered(tmp_store, monkeypatch):
    """中途失败停在已完成处：covered 推进到最后一片成功处，不回退、聊天记录一行不动。"""
    monkeypatch.setenv("NPC_CONTEXT_WINDOW", "32000")
    monkeypatch.setenv("NPC_BUDGET_HISTORY", "1000000")
    for i in range(50):
        chatlog.append_turn("cang", "问" * 2000 + str(i), "答" * 2000 + str(i),
                            store_dir=tmp_store)
    before = len(chatlog.load_turns("cang", store_dir=tmp_store))
    provider = _FailAfterProvider(ok_slices=3)

    summary = chatlog.maybe_summarize("cang", provider, store_dir=tmp_store)

    assert summary == "摘要片段3"                           # 用最后一片成功的摘要
    assert len(provider.chat_calls) == 4                   # 第 4 片失败后就停，不再往下试
    state = chatlog.load_summary("cang", store_dir=tmp_store)
    assert 0 < state["covered"] < 94                       # 推进了但没推满
    assert state["covered"] % 2 == 0                       # 落在轮次边界（消息对）
    assert state["summary"] == "摘要片段3"
    assert len(chatlog.load_turns("cang", store_dir=tmp_store)) == before


def test_summary_disables_thinking_but_respects_unsupported(tmp_store, make_provider,
                                                            monkeypatch):
    """摘要调用显式关思考（发 off）；模型不认思考参数（thinking_unsupported）→ 一个都不发。"""
    _ratio_env(monkeypatch)
    _fill(tmp_store, "cang", 5, size=20)
    provider = make_provider(turns=[{"text": "摘要"}])
    chatlog.maybe_summarize("cang", provider, prompt_tokens=500, store_dir=tmp_store)
    assert provider.chat_calls[0]["reasoning_effort"] == "off"

    (tmp_store / "llm_config.json").write_text(
        json.dumps({"thinking_unsupported": True}), encoding="utf-8")
    _fill(tmp_store, "shu", 5, size=20)
    provider2 = make_provider(turns=[{"text": "摘要2"}])
    chatlog.maybe_summarize("shu", provider2, prompt_tokens=500, store_dir=tmp_store)
    assert provider2.chat_calls[0]["reasoning_effort"] is None


def test_build_history_includes_summary_and_recent(tmp_store, make_provider, monkeypatch):
    """summarize=True = 强制压缩（不看阈值）：摘要 + 最近保留的轮次。"""
    _ratio_env(monkeypatch)
    monkeypatch.setenv("NPC_SUMMARY_KEEP_RECENT", "1")
    _fill(tmp_store, "cang", 5, size=20)
    provider = make_provider(turns=[{"text": "摘要内容"}])

    history = chatlog.build_history("cang", provider, token_budget=1000,
                                    store_dir=tmp_store)

    assert history[0]["role"] == "assistant"
    assert "摘要内容" in history[0]["content"]
    assert len(history) == 3                               # 摘要 + 保留的 1 轮(2 条)
    assert [m["role"] for m in history[1:]] == ["user", "assistant"]


def test_build_history_without_summary(tmp_store, make_provider, monkeypatch):
    _ratio_env(monkeypatch)
    _fill(tmp_store, "cang", 2)

    history = chatlog.build_history("cang", make_provider(), token_budget=1000,
                                    store_dir=tmp_store)

    assert len(history) == 4
    assert all(m["role"] in ("user", "assistant") for m in history)


def test_build_history_returns_all_turns_without_budget_blind_spot(tmp_store,
                                                                   make_provider,
                                                                   monkeypatch):
    """盲区回归：聊天记录约 5000 token、未摘要时，build_history 返回**全部**轮次 ——
    不会因为旧的 4000 固定预算把更早的轮次截掉（既不进上下文也没被摘要 = 盲区）。"""
    for name in ("NPC_BUDGET_HISTORY", "NPC_CONTEXT_WINDOW", "NPC_SUMMARY_RATIO"):
        monkeypatch.delenv(name, raising=False)             # 窗口用默认 1M
    _fill(tmp_store, "cang", 100, size=25)                             # ≈ 5300 token

    history = chatlog.build_history("cang", make_provider(), store_dir=tmp_store,
                                    summarize=False)

    assert len(history) == 200                             # 100 轮全在
    total = sum(chatlog.estimate_tokens(m["content"]) for m in history)
    assert total > 4000                                    # 确实超过旧的 4000 预算
    assert not chatlog.summary_path("cang", store_dir=tmp_store).exists()


def test_build_history_hard_cap_when_summary_unavailable(tmp_store, make_provider,
                                                         monkeypatch):
    """硬上限：NPC_BUDGET_HISTORY 很小、摘要 LLM 抛异常时，历史仍被硬上限截断、不报错。"""
    from conftest import BoomProvider

    monkeypatch.setenv("NPC_BUDGET_HISTORY", "50")
    _fill(tmp_store, "cang", 10, size=20)                             # 20 条 × 21 token
    before = len(chatlog.load_turns("cang", store_dir=tmp_store))

    history = chatlog.build_history("cang", BoomProvider(), store_dir=tmp_store,
                                    summarize=True)

    assert 0 < len(history) < before                        # 被硬上限截断，没有全量回传
    assert sum(chatlog.estimate_tokens(m["content"]) for m in history) <= 50 + 21
    assert len(chatlog.load_turns("cang", store_dir=tmp_store)) == before
    assert not chatlog.summary_path("cang", store_dir=tmp_store).exists()


# ── 工具调用记录（控制台展示用）─────────────────────────────

def test_tools_saved_with_assistant_and_sanitized(tmp_store):
    chatlog.append_turn("cang", "做饭", "好。", store_dir=tmp_store, tools=[
        {"name": "cook", "kind": "action", "ok": True, "status": "done", "ms": 120.4},
        {"name": "remember", "kind": "memory", "ok": False, "status": "error", "ms": 3},
        "不是对象",
        {"no_name": 1},
    ])
    chatlog.append_turn("cang", "在吗", "在。", store_dir=tmp_store)

    msgs = chatlog.load_turns("cang", store_dir=tmp_store)
    assert msgs[0]["tools"] == [] and msgs[3]["tools"] == []        # 用户消息 / 无工具回合
    assert [t["name"] for t in msgs[1]["tools"]] == ["cook", "remember"]
    assert msgs[1]["tools"][0]["ok"] is True and msgs[1]["tools"][0]["ms"] == 120.4
    assert msgs[1]["tools"][1]["ok"] is False and msgs[1]["tools"][1]["status"] == "error"
    # 历史回传不读 tools（仍只有 role/content）
    history = chatlog.build_history("cang", None, store_dir=tmp_store, summarize=False)
    assert all(set(m) == {"role", "content"} for m in history)


# ── 删除 / 归档 ──────────────────────────────────────────

def test_delete_chat_removes_chat_and_summary(tmp_store):
    chatlog.append_turn("cang", "你好", "嗯。", store_dir=tmp_store)
    chatlog._save_summary("cang", "摘要", 2, store_dir=tmp_store)

    res = chatlog.delete_chat("cang", store_dir=tmp_store)

    assert res == {"messages": 2, "chat_removed": True, "summary_removed": True}
    assert not chatlog.chat_path("cang", store_dir=tmp_store).exists()
    assert not chatlog.summary_path("cang", store_dir=tmp_store).exists()
    assert chatlog.load_summary("cang", store_dir=tmp_store)["summary"] == ""
    assert chatlog.load_turns("cang", store_dir=tmp_store) == []
    assert chatlog.delete_chat("cang", store_dir=tmp_store) == {
        "messages": 0, "chat_removed": False, "summary_removed": False}


def test_archive_list_view_restore(tmp_store):
    chatlog.append_turn("cang", "问1", "答1", store_dir=tmp_store)
    chatlog._save_summary("cang", "老摘要", 1, store_dir=tmp_store)

    meta = chatlog.archive_chat("cang", store_dir=tmp_store)
    assert meta and meta["messages"] == 2 and meta["has_summary"] is True
    assert meta["summary_preview"] == "老摘要"
    assert not chatlog.chat_path("cang", store_dir=tmp_store).exists()
    assert not chatlog.summary_path("cang", store_dir=tmp_store).exists()
    assert chatlog.archive_chat("cang", store_dir=tmp_store) is None

    items = chatlog.list_archives("cang", store_dir=tmp_store)
    assert [a["id"] for a in items] == [meta["id"]]
    loaded = chatlog.load_archive("cang", meta["id"], store_dir=tmp_store)
    assert [m["content"] for m in loaded["turns"]] == ["问1", "答1"]
    assert loaded["summary"]["summary"] == "老摘要"

    chatlog.append_turn("cang", "新问题", "新回答", store_dir=tmp_store)
    restored = chatlog.restore_archive("cang", meta["id"], store_dir=tmp_store)
    assert restored == {"id": meta["id"], "messages": 2, "summary_restored": True}
    assert [m["content"] for m in chatlog.load_turns("cang", store_dir=tmp_store)] == ["问1", "答1"]
    assert chatlog.load_summary("cang", store_dir=tmp_store)["summary"] == "老摘要"
    # 归档本身保留，可再次查看/恢复
    assert len(chatlog.list_archives("cang", store_dir=tmp_store)) == 1


def test_restore_archive_without_summary_clears_current_summary(tmp_store):
    chatlog.append_turn("cang", "问", "答", store_dir=tmp_store)
    meta = chatlog.archive_chat("cang", store_dir=tmp_store)
    chatlog.append_turn("cang", "新", "答2", store_dir=tmp_store)
    chatlog._save_summary("cang", "新摘要", 2, store_dir=tmp_store)

    res = chatlog.restore_archive("cang", meta["id"], store_dir=tmp_store)

    assert res["summary_restored"] is False
    assert chatlog.load_summary("cang", store_dir=tmp_store)["summary"] == ""
    assert [m["content"] for m in chatlog.load_turns("cang", store_dir=tmp_store)] == ["问", "答"]


def test_archive_bad_id_and_missing(tmp_store):
    with pytest.raises(ValueError):
        chatlog.load_archive("cang", "../evil", store_dir=tmp_store)
    with pytest.raises(ValueError):
        chatlog.restore_archive("cang", "a/b", store_dir=tmp_store)
    assert chatlog.load_archive("cang", "missing", store_dir=tmp_store) is None
    assert chatlog.restore_archive("cang", "missing", store_dir=tmp_store) is None
    assert chatlog.list_archives("cang", store_dir=tmp_store) == []


def test_delete_archive_removes_only_that_archive(tmp_store):
    """删除归档只删那一份目录；别的归档、当前聊天记录都不动。"""
    chatlog.append_turn("cang", "旧问", "旧答", store_dir=tmp_store)
    first = chatlog.archive_chat("cang", store_dir=tmp_store)
    chatlog.append_turn("cang", "新问", "新答", store_dir=tmp_store)
    second = chatlog.archive_chat("cang", store_dir=tmp_store)
    chatlog.append_turn("cang", "当前问", "当前答", store_dir=tmp_store)
    assert first["id"] != second["id"]

    assert chatlog.delete_archive("cang", first["id"], store_dir=tmp_store) is True
    assert not (chatlog.archive_root("cang", store_dir=tmp_store) / first["id"]).exists()
    assert [a["id"] for a in chatlog.list_archives("cang", store_dir=tmp_store)] == [second["id"]]
    assert [m["content"] for m in chatlog.load_turns("cang", store_dir=tmp_store)] == ["当前问", "当前答"]

    # 再删一次 / 不存在 → False；非法 id → ValueError
    assert chatlog.delete_archive("cang", first["id"], store_dir=tmp_store) is False
    assert chatlog.delete_archive("cang", "missing", store_dir=tmp_store) is False
    with pytest.raises(ValueError):
        chatlog.delete_archive("cang", "../evil", store_dir=tmp_store)


def test_load_summary_empty_and_broken(tmp_store):
    assert chatlog.load_summary("nobody", store_dir=tmp_store) == {
        "summary": "", "covered": 0, "updated_at": 0.0}

    chatlog.summary_path("cang", store_dir=tmp_store).write_text("{坏的", encoding="utf-8")
    assert chatlog.load_summary("cang", store_dir=tmp_store)["summary"] == ""

    chatlog.summary_path("cang", store_dir=tmp_store).write_text(
        json.dumps({"summary": 123, "covered": -1}), encoding="utf-8")
    assert chatlog.load_summary("cang", store_dir=tmp_store) == {
        "summary": "", "covered": 0, "updated_at": 0.0}

    chatlog.summary_path("cang", store_dir=tmp_store).write_text(
        json.dumps({"summary": "x", "covered": 1, "updated_at": "昨天"}),
        encoding="utf-8")
    assert chatlog.load_summary("cang", store_dir=tmp_store) == {
        "summary": "x", "covered": 1, "updated_at": 0.0}
