"""近况层 ——【最近发生】块：进行中 / 待确认。

背景：超时动作登记 pending 而不写失败卡，若近况层不注入它，
下一回合 NPC 对这件事一无所知，很可能重复下达同一动作。

两部分：
  1. 进行中：pending 里 adapter 已受理（state=running）且未过期 —— 「…— 进行中，已 X 秒」
  2. 待确认：同步等待超时、至今没回报（state=unknown）—— 「…— 没收到回应，
     不确定是否已做成，已 X 秒」
两类分开写；保留优先级 = 观测 > 待确认 > 进行中；
过期清理（只告警、不写卡）在 /api/talk 开始时已完成，
近况层只读 pending.alive()，不会把已过期条目显示成进行中。

动作结果**不写记忆卡**（2026-12-14 用户拍板「全不记」）；旧版遗留的
category == "action" 历史卡的读取已随兼容代码删除。
"""
from __future__ import annotations

import memory
import turn
from conftest import CAPS, FakeExecutor, kinds, text_of


# ── 超时动作 → 「待确认」，且不写失败卡 ────────────────────

def test_timeout_action_lands_in_unknown_not_failure_card(tmp_store, write_persona,
                                                          make_app_client, make_provider,
                                                          monkeypatch):
    """动作超时后，下一回合第一次 LLM 调用的上下文里就有「待确认」那条，
    同时记忆卡里没有失败卡。"""
    write_persona("cang")
    monkeypatch.setenv("NPC_EXECUTE_TIMEOUT", "0.05")
    provider = make_provider(turns=[
        {"text": "", "tool_calls": [{"name": "mygame__cook", "arguments": {"dish": "面"}}]},
        {"text": "稍等。"},
        {"text": "嗯。"},
    ])
    executor = FakeExecutor(delay=0.5)
    client = make_app_client(provider=provider, executor=executor)
    client.post("/api/capabilities", json=CAPS)

    client.post("/api/talk", json={"npc_id": "cang", "message": "做饭", "adapter": "mygame"})
    assert memory.load_card("cang", store_dir=tmp_store) == []     # 超时 ≠ 没做成

    res = client.post("/api/talk", json={"npc_id": "cang", "message": "好了没"})

    assert kinds(res)[-1] == "done"
    user = provider.stream_calls[-1]["messages"][-1]["content"]   # 下一回合第一次 LLM 调用
    assert "【最近发生】" in user
    assert "待确认：" in user
    assert "cook(dish=面) — 没收到回应，不确定是否已做成，已" in user
    assert "进行中" not in user.split("【最近发生】")[1]   # 超时未知 ≠ 进行中
    assert memory.load_card("cang", store_dir=tmp_store) == []     # 依旧没有失败卡
    assert "没做成" not in user


# ── running → 「进行中」；回报到达 → 销账离开 ──────────────

def test_running_leaves_in_progress_after_report(tmp_store, write_persona,
                                                make_app_client, make_provider):
    """running 动作出现在「进行中」；回报到达后销账，下一回合不再出现（动作结果不写卡）。"""
    write_persona("cang")
    provider = make_provider(turns=[
        {"text": "", "tool_calls": [{"name": "mygame__cook", "arguments": {"dish": "面"}}]},
        {"text": "火还没关，再等会儿。"},
        {"text": "嗯。"},
        {"text": "好。"},
    ])
    executor = FakeExecutor(result={"ok": False, "status": "running", "note": "还在煮"})
    client = make_app_client(provider=provider, executor=executor)
    client.post("/api/capabilities", json=CAPS)

    client.post("/api/talk", json={"npc_id": "cang", "message": "做饭", "adapter": "mygame"})
    assert len(client.app.state.pending) == 1

    res = client.post("/api/talk", json={"npc_id": "cang", "message": "好了没"})

    assert kinds(res)[-1] == "done"
    user = provider.stream_calls[-1]["messages"][-1]["content"]
    assert "进行中：" in user
    assert "cook(dish=面) — 进行中，已" in user
    assert "待确认" not in user                        # running 不是"待确认"

    call_id = executor.calls[0]["payload"]["call_id"]
    client.post("/api/action_result", json={
        "npc_id": "cang", "action": "cook", "ok": True,
        "call_id": call_id, "adapter": "mygame"})

    res = client.post("/api/talk", json={"npc_id": "cang", "message": "成了吗"})

    assert kinds(res)[-1] == "done"
    user = provider.stream_calls[-1]["messages"][-1]["content"]
    assert "进行中" not in user                       # 已销账，不再"进行中"
    assert "最近动作结果：" not in user               # 动作结果不写卡 → 没有这一组
    assert memory.load_card("cang", store_dir=tmp_store) == []


# ── TTL 过期 → 清掉待定、离开「待确认」（不写卡）────────────

def test_expired_pending_leaves_unknown_without_card(tmp_store, write_persona,
                                                     make_app_client, make_provider,
                                                     monkeypatch):
    """TTL 过期后清掉待定、不再出现在待确认；动作结果不写卡（没有失败卡）。"""
    write_persona("cang")
    monkeypatch.setenv("NPC_EXECUTE_TIMEOUT", "0.05")
    monkeypatch.setenv("NPC_PENDING_TTL", "0")
    provider = make_provider(turns=[
        {"text": "", "tool_calls": [{"name": "mygame__cook", "arguments": {"dish": "面"}}]},
        {"text": "稍等。"},
        {"text": "嗯。"},
    ])
    executor = FakeExecutor(delay=0.5)
    client = make_app_client(provider=provider, executor=executor)
    client.post("/api/capabilities", json=CAPS)

    client.post("/api/talk", json={"npc_id": "cang", "message": "做饭", "adapter": "mygame"})
    assert len(client.app.state.pending) == 1

    res = client.post("/api/talk", json={"npc_id": "cang", "message": "好了没"})   # 开头顺手 expire

    assert kinds(res)[-1] == "done"
    user = provider.stream_calls[-1]["messages"][-1]["content"]
    assert "待确认" not in user                       # 已出 pending，不再"待确认"
    assert "没做成" not in user                       # 过期不写卡
    assert memory.load_card("cang", store_dir=tmp_store) == []


# ── 截断优先级 + 日志 ─────────────────────────────────────

def test_recent_truncation_priority_and_log(tmp_store, write_persona, make_app_client,
                                            make_provider, monkeypatch, caplog):
    """条目很多、共享预算不够时：进行中先砍光，待确认留下，
    带「…（已截断）」标记并记 context_section_truncated 日志。"""
    import logging

    caplog.set_level(logging.WARNING)
    monkeypatch.setenv("NPC_BUDGET_STATE", "60")
    write_persona("cang")
    provider = make_provider(turns=[{"text": "嗯。"}])
    client = make_app_client(provider=provider)
    for i in range(3):
        client.app.state.pending.register(f"r{i}", "cang", "cook",
                                          {"dish": f"第{i}次的大动静" * 20},
                                          "mygame", state="running")
    client.app.state.pending.register("c1", "cang", "cook", {"dish": "面"}, "mygame",
                                      state="unknown")

    res = client.post("/api/talk", json={"npc_id": "cang", "message": "在吗"})

    assert kinds(res)[-1] == "done"
    user = provider.stream_calls[0]["messages"][-1]["content"]
    assert "【最近发生】" in user
    assert "待确认：" in user and "没收到回应" in user   # 待确认最后才砍
    assert "进行中：" not in user                        # 进行中先被砍光（标题随之消失）
    assert "…（已截断）" in user
    assert "context_section_truncated" in caplog.text


def test_params_summary_truncated_to_60_chars():
    summary = turn._params_summary({"detail": "很长的参数值" * 30})
    assert len(summary) <= 61                         # 约 60 字符 + 省略号
    assert summary.endswith("…")
    assert turn._params_summary({}) == ""
    assert turn._pending_label("cook", {"dish": "面"}) == "cook(dish=面)"
    assert turn._pending_label("cook", {}) == "cook"


# ── pending 行序：新→旧（预算截断时从较旧的砍起）──────────

def test_pending_lines_newest_first_and_budget_keeps_newest():
    """_pending_lines 按 created_at 降序输出；预算只够一行时保留最新那条、砍掉较旧的。"""
    import context
    from core.tokens import estimate_tokens

    infos = [
        {"action": "cook", "params": {"dish": "旧菜"}, "state": "running",
         "created_at": 100.0},
        {"action": "cook", "params": {"dish": "新菜"}, "state": "running",
         "created_at": 200.0},
        {"action": "clean", "params": {}, "state": "unknown", "created_at": 150.0},
        {"action": "clean", "params": {}, "state": "unknown", "created_at": 250.0},
    ]

    running, unknown = turn._pending_lines(infos, now=300.0)

    assert running[0].startswith("cook(dish=新菜)") and running[1].startswith("cook(dish=旧菜)")
    assert unknown[0].startswith("clean —") and "已 50 秒" in unknown[0]   # 250 秒那条（新）
    assert "已 150 秒" in unknown[1]

    # 预算只够一行 + 截断标记：保留的是最新那条（行序首位），较旧那条从尾部被砍
    one_line = "进行中：\n- " + running[0] + "\n…（已截断）"
    got = context.assemble({"id": "x"}, None, [], "在吗",
                           state_budget=estimate_tokens(one_line),
                           recent_running=running)
    user = got.messages[-1]["content"]
    assert running[0] in user and running[1] not in user
    assert "…（已截断）" in user
