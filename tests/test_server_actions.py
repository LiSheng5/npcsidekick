"""server.py 测试 —— /api/talk 的动作执行链：大脑同步转发 adapter 执行、工具轮预算、
注册表（心跳/白名单/执行接口）语义、执行器与工具调用缓冲。"""

from __future__ import annotations

import json

import memory
import tools
from conftest import CAPS, FakeExecutor, frames, kinds, text_of

# ── /api/talk：动作 = LLM 直接调用的工具（大脑同步转发 adapter 执行）──

def test_talk_action_executes_via_adapter_and_returns_tool_result(tmp_store, write_persona,
                                                             make_app_client, make_provider):
    """大脑同步转发 adapter 的 execute_url → 结果当场回上下文继续推理（协议 §3）。

    动作结果**不写记忆卡**（2026-12-14 用户拍板「全不记」）：结果已经作为工具消息回到上下文。
    流末尾的 action 帧只是"本回合已执行的动作"的记录，adapter 不需要照它做任何事。
    """
    write_persona("cang")
    provider = make_provider(turns=[
        {"text": "行啊，", "tool_calls": [{"name": "cook", "arguments": {"dish": "面"}}]},
        {"text": "面好了，趁热吃。"},
    ])
    executor = FakeExecutor()
    client = make_app_client(provider=provider, executor=executor)
    client.post("/api/capabilities", json=CAPS)

    res = client.post("/api/talk", json={"npc_id": "cang", "message": "你能帮我做顿饭吗",
                                         "adapter": "mygame"})

    assert kinds(res)[-1] == "done"
    assert kinds(res).count("action") == 1
    record = frames(res)[-2]["action"]
    assert record["name"] == "cook" and record["params"] == {"dish": "面"}
    assert record["ok"] is True and record["status"] == "done"   # 结果也进帧
    assert text_of(res) == "行啊，面好了，趁热吃。"
    # adapter 真的被同步调用了，载荷符合协议 §3（call_id = 大脑生成，Adapter 回报时原样带回）
    call = executor.calls[0]
    assert call["url"] == CAPS["execute_url"] and call["timeout"] == 30.0
    payload = call["payload"]
    assert len(payload["call_id"]) == 32                        # uuid4().hex
    assert payload["call_id"] == record["call_id"]              # 帧里的 id 与发给 adapter 的一致
    assert {k: v for k, v in payload.items() if k != "call_id"} == {
        "npc_id": "cang", "action": "cook", "params": {"dish": "面"}, "adapter": "mygame"}
    # 结果不写卡（只作为工具消息回上下文）
    assert memory.load_card("cang", store_dir=tmp_store) == []
    tool_msg = provider.stream_calls[1]["messages"][-1]
    assert tool_msg["role"] == "tool" and "面煮好了" in tool_msg["content"]

def test_talk_action_failure_is_not_pretended(tmp_store, write_persona,
                                              make_app_client, make_provider):
    """执行接口连不上 = 失败：工具消息如实说没做成，让 LLM 自己圆场（协议 §3）。"""
    write_persona("cang")
    provider = make_provider(turns=[
        {"text": "", "tool_calls": [{"name": "cook", "arguments": {"dish": "面"}}]},
        {"text": "灶好像坏了，没做成。"},
    ])
    executor = FakeExecutor(error=RuntimeError("connect refused"))
    client = make_app_client(provider=provider, executor=executor)
    client.post("/api/capabilities", json=CAPS)

    res = client.post("/api/talk", json={"npc_id": "cang", "message": "做饭", "adapter": "mygame"})

    assert memory.load_card("cang", store_dir=tmp_store) == []      # 动作结果不写卡
    tool_msg = provider.stream_calls[1]["messages"][-1]
    assert tool_msg["role"] == "tool" and tool_msg["content"].startswith("没做成")
    assert text_of(res) == "灶好像坏了，没做成。"
    # 失败的动作在帧里必须看得出来：旧字段仍在，新增 ok / status
    record = [f["action"] for f in frames(res) if f["type"] == "action"][0]
    assert record["name"] == "cook" and record["params"] == {"dish": "面"}
    assert record["ok"] is False and record["status"] == "failed"
    assert len(record["call_id"]) == 32

def test_talk_action_timeout_is_unknown_not_failure(tmp_store, write_persona, make_app_client,
                                                    make_provider, monkeypatch):
    """等待超过 NPC_EXECUTE_TIMEOUT = **不知道做没做**：不写失败卡，登记 pending 等回报。

    （超时 ≠ 没做成 —— adapter 可能已经执行了，只是没等到回应。）
    """
    write_persona("cang")
    monkeypatch.setenv("NPC_EXECUTE_TIMEOUT", "0.05")
    provider = make_provider(turns=[
        {"text": "", "tool_calls": [{"name": "cook", "arguments": {"dish": "面"}}]},
        {"text": "灶是不是坏了……" },
    ])
    executor = FakeExecutor(delay=0.5)
    client = make_app_client(provider=provider, executor=executor)
    client.post("/api/capabilities", json=CAPS)

    res = client.post("/api/talk", json={"npc_id": "cang", "message": "做饭", "adapter": "mygame"})

    assert executor.calls[0]["timeout"] == 0.05
    assert memory.load_card("cang", store_dir=tmp_store) == []       # 不当成"没做成"
    assert len(client.app.state.pending) == 1                        # 登记待定，等 adapter 回报
    tool_msg = provider.stream_calls[1]["messages"][-1]
    assert "不确定" in tool_msg["content"]                            # 给模型留圆场余地
    assert text_of(res) == "灶是不是坏了……"
    assert kinds(res).count("action") == 1

def test_talk_action_timeout_late_report_clears_pending(tmp_store, write_persona, make_app_client,
                                                       make_provider, monkeypatch):
    """超时后 adapter 晚到的成功回报（带 call_id）→ 精确销账；动作结果不写卡。"""
    write_persona("cang")
    monkeypatch.setenv("NPC_EXECUTE_TIMEOUT", "0.05")
    provider = make_provider(turns=[
        {"text": "", "tool_calls": [{"name": "cook", "arguments": {"dish": "面"}}]},
        {"text": "稍等。"},
    ])
    executor = FakeExecutor(delay=0.5)
    client = make_app_client(provider=provider, executor=executor)
    client.post("/api/capabilities", json=CAPS)

    client.post("/api/talk", json={"npc_id": "cang", "message": "做饭", "adapter": "mygame"})
    call_id = executor.calls[0]["payload"]["call_id"]

    res = client.post("/api/action_result", json={
        "npc_id": "cang", "action": "cook", "ok": True,
        "call_id": call_id, "adapter": "mygame"})

    assert res.json()["matched"] is True
    assert memory.load_card("cang", store_dir=tmp_store) == []      # 动作结果不写卡
    assert len(client.app.state.pending) == 0

def test_talk_action_timeout_without_report_expires(tmp_store, write_persona,
                                                    make_app_client, make_provider,
                                                    monkeypatch):
    """超时登记的动作一直没回报 → TTL 到点清掉待定（只告警，不写卡）。"""
    write_persona("cang")
    monkeypatch.setenv("NPC_EXECUTE_TIMEOUT", "0.05")
    monkeypatch.setenv("NPC_PENDING_TTL", "0")
    provider = make_provider(turns=[
        {"text": "", "tool_calls": [{"name": "cook", "arguments": {"dish": "面"}}]},
        {"text": "稍等。"},
        {"text": "嗯。"},
    ])
    executor = FakeExecutor(delay=0.5)
    client = make_app_client(provider=provider, executor=executor)
    client.post("/api/capabilities", json=CAPS)

    client.post("/api/talk", json={"npc_id": "cang", "message": "做饭", "adapter": "mygame"})
    assert len(client.app.state.pending) == 1
    assert memory.load_card("cang", store_dir=tmp_store) == []

    client.post("/api/talk", json={"npc_id": "cang", "message": "好了没"})   # 下一轮开头顺手 expire

    assert len(client.app.state.pending) == 0
    assert memory.load_card("cang", store_dir=tmp_store) == []      # 过期只告警，不写卡

def test_talk_action_running_is_not_recorded(tmp_store, write_persona, make_app_client,
                                             make_provider):
    """adapter 回 status=running：结果还没定 —— 不写卡（等 §4 回报），只告诉 LLM 进行中。"""
    write_persona("cang")
    provider = make_provider(turns=[
        {"text": "", "tool_calls": [{"name": "cook", "arguments": {"dish": "面"}}]},
        {"text": "火还没关，再等会儿。"},
    ])
    executor = FakeExecutor(result={"ok": False, "status": "running", "note": "cook 超时没做完"})
    client = make_app_client(provider=provider, executor=executor)
    client.post("/api/capabilities", json=CAPS)

    res = client.post("/api/talk", json={"npc_id": "cang", "message": "做饭", "adapter": "mygame"})

    assert memory.load_card("cang", store_dir=tmp_store) == []  # 没定论就不写卡
    tool_msg = provider.stream_calls[1]["messages"][-1]
    assert "还在进行中" in tool_msg["content"]
    assert kinds(res).count("action") == 1                     # 调过就有记录
    record = frames(res)[-2]["action"]
    assert record["ok"] is False and record["status"] == "running"   # 帧里如实带结果

def test_talk_running_action_registers_pending_then_report_clears_it(tmp_store, write_persona,
                                                                    make_app_client,
                                                                    make_provider):
    """adapter 回 running → 登记 call_id；带 call_id 回报精确销账（不写卡）；重复回报 matched=false。"""
    write_persona("cang")
    provider = make_provider(turns=[
        {"text": "", "tool_calls": [{"name": "cook", "arguments": {"dish": "面"}}]},
        {"text": "火还没关，再等会儿。"},
    ])
    executor = FakeExecutor(result={"ok": False, "status": "running", "note": "还在煮"})
    client = make_app_client(provider=provider, executor=executor)
    client.post("/api/capabilities", json=CAPS)

    client.post("/api/talk", json={"npc_id": "cang", "message": "做饭", "adapter": "mygame"})

    pending = client.app.state.pending
    call_id = executor.calls[0]["payload"]["call_id"]
    assert len(pending) == 1                                   # running → 登记待定
    assert memory.load_card("cang", store_dir=tmp_store) == []  # 还没定论就不写卡

    first = client.post("/api/action_result", json={
        "npc_id": "cang", "action": "cook", "ok": True,
        "call_id": call_id, "adapter": "mygame"})

    assert first.status_code == 200 and first.json()["matched"] is True
    assert memory.load_card("cang", store_dir=tmp_store) == []      # 动作结果不写卡
    assert len(pending) == 0                                   # 精确销账

    again = client.post("/api/action_result", json={
        "npc_id": "cang", "action": "cook", "ok": True, "call_id": call_id})

    assert again.status_code == 200 and again.json()["matched"] is False
    assert memory.load_card("cang", store_dir=tmp_store) == []      # 重复回报照样不写

def test_talk_action_unknown_status_is_not_recorded_as_done(tmp_store, write_persona,
                                                            make_app_client, make_provider):
    """adapter 回未知 status（协议误用）→ 告警按"没做成"落点，绝不静默当 done 报完成。"""
    write_persona("cang")
    provider = make_provider(turns=[
        {"text": "", "tool_calls": [{"name": "cook", "arguments": {"dish": "面"}}]},
        {"text": "糊了。"},
    ])
    executor = FakeExecutor(result={"ok": True, "status": "weird", "note": "回了个怪词"})
    client = make_app_client(provider=provider, executor=executor)
    client.post("/api/capabilities", json=CAPS)

    res = client.post("/api/talk", json={"npc_id": "cang", "message": "做饭", "adapter": "mygame"})

    record = frames(res)[-2]["action"]
    assert record["status"] == "failed" and record["ok"] is False
    assert memory.load_card("cang", store_dir=tmp_store) == []      # 动作结果不写卡

def test_talk_action_failed_status_is_not_recorded_as_done(tmp_store, write_persona,
                                                           make_app_client, make_provider):
    """adapter 回 status=failed 就是失败 —— ok 压成假，不许记"完成"。"""
    write_persona("cang")
    provider = make_provider(turns=[
        {"text": "", "tool_calls": [{"name": "cook", "arguments": {"dish": "面"}}]},
        {"text": "糊了。"},
    ])
    executor = FakeExecutor(result={"ok": True, "status": "failed", "note": "锅烧干了"})
    client = make_app_client(provider=provider, executor=executor)
    client.post("/api/capabilities", json=CAPS)

    res = client.post("/api/talk", json={"npc_id": "cang", "message": "做饭", "adapter": "mygame"})

    record = frames(res)[-2]["action"]
    assert record["status"] == "failed" and record["ok"] is False
    assert memory.load_card("cang", store_dir=tmp_store) == []      # 动作结果不写卡

def test_talk_chat_action_roundtrip_with_report(tmp_store, write_persona,
                                                make_app_client, make_provider):
    """chat 动作（CAPS 第三个动作）全链路：下发执行 → running 登记 → action 帧 →
    带 call_id 回报销账。此前 chat 只有"工具定义包含"断言，执行路径零覆盖。
    """
    write_persona("cang")
    provider = make_provider(turns=[
        {"text": "", "tool_calls": [{"name": "chat",
                                     "arguments": {"target": "贝拉", "topic": "晚饭"}}]},
        {"text": "她说了想喝汤。"},
    ])
    executor = FakeExecutor(result={"ok": True, "status": "running", "note": "贝拉说想喝汤"})
    client = make_app_client(provider=provider, executor=executor)
    client.post("/api/capabilities", json=CAPS)

    res = client.post("/api/talk", json={"npc_id": "cang", "message": "去问问贝拉想吃什么",
                                         "adapter": "mygame"})

    # 真的下发给 adapter，载荷带 chat 的参数（协议 §3）
    call = executor.calls[0]
    assert call["payload"]["action"] == "chat"
    assert call["payload"]["params"] == {"target": "贝拉", "topic": "晚饭"}
    # running → 不写卡，登记 pending 等 §4 回报
    assert memory.load_card("cang", store_dir=tmp_store) == []
    assert len(client.app.state.pending) == 1
    # action 帧如实记录 running（adapter 不需要照它做任何事，仅记录）
    record = [f["action"] for f in frames(res) if f["type"] == "action"][0]
    assert record["name"] == "chat" and record["status"] == "running"
    assert record["ok"] is True
    assert text_of(res) == "她说了想喝汤。"

    # 带 call_id 回报 → 精确销账（动作结果不写卡）
    report = client.post("/api/action_result", json={
        "npc_id": "cang", "action": "chat", "ok": True,
        "call_id": call["payload"]["call_id"], "adapter": "mygame"})

    assert report.json()["matched"] is True
    assert memory.load_card("cang", store_dir=tmp_store) == []
    assert len(client.app.state.pending) == 0

def test_talk_two_action_rounds_emit_two_frames(tmp_store, write_persona, make_app_client,
                                                make_provider):
    """同一回合连续调两个动作工具：两轮转发、两个 action 帧（动作结果不写卡）。"""
    write_persona("cang")
    provider = make_provider(turns=[
        {"text": "", "tool_calls": [{"name": "cook", "arguments": {"dish": "面"}}]},
        {"text": "", "tool_calls": [{"name": "goto", "arguments": {"place": "厨房"}}]},
        {"text": "做好了，我端过去。"},
    ])
    executor = FakeExecutor(results=[
        {"ok": True, "status": "done"},
        {"ok": True, "status": "done", "note": "走到厨房了"},
    ])
    client = make_app_client(provider=provider, executor=executor)
    client.post("/api/capabilities", json=CAPS)

    res = client.post("/api/talk", json={"npc_id": "cang", "message": "做饭端过来",
                                         "adapter": "mygame"})

    assert len(executor.calls) == 2
    assert kinds(res).count("action") == 2
    assert memory.load_card("cang", store_dir=tmp_store) == []      # 动作结果不写卡

def test_talk_tool_budget_exhausted_still_speaks(tmp_store, write_persona, make_app_client,
                                                 make_provider):
    """工具轮预算用满后仍有一次收尾轮：动作做了，台词不会缺席（不带工具，逼模型说话）。"""
    write_persona("cang")
    provider = make_provider(turns=[
        {"text": "", "tool_calls": [{"name": "cook", "arguments": {"dish": "面"}}]},
        {"text": "", "tool_calls": [{"name": "goto", "arguments": {"place": "厨房"}}]},
        {"text": "", "tool_calls": [{"name": "remember",
                                     "arguments": {"content": "玩家要一碗面", "importance": 5}}]},
        {"text": "都办好了，趁热吃。"},
    ])
    executor = FakeExecutor(results=[{"ok": True, "status": "done"},
                                     {"ok": True, "status": "done", "note": "走到厨房了"}])
    client = make_app_client(provider=provider, executor=executor)
    client.post("/api/capabilities", json=CAPS)

    res = client.post("/api/talk", json={"npc_id": "cang", "message": "做饭端过来",
                                         "adapter": "mygame"})

    assert len(executor.calls) == 2                            # 两个动作都执行了
    assert text_of(res) == "都办好了，趁热吃。"                  # 收尾轮一定有台词
    assert provider.stream_calls[-1]["tools"] is None          # 收尾轮不给工具
    assert kinds(res)[-1] == "done"

def test_talk_closing_round_without_tools_forces_text(tmp_store, write_persona, make_app_client,
                                                      make_provider):
    """模型每轮都想调工具也拦不住最后一轮说话：收尾轮不给工具定义，只出文本。

    回归：工具预算用满后如果直接结束循环，动作做了、台词一句没有（NPC 哑巴收场）。
    """
    write_persona("cang")
    provider = make_provider(turns=[
        {"text": "", "tool_calls": [{"name": "cook", "arguments": {"dish": "面"}}]},
        {"text": "", "tool_calls": [{"name": "goto", "arguments": {"place": "厨房"}}]},
        {"text": "", "tool_calls": [{"name": "remember",
                                     "arguments": {"content": "玩家要一碗面", "importance": 5}}]},
        # 收尾轮：模型仍然"想"调工具（假 provider 不看 tools，照吐调用）——必须被忽略
        {"text": "都办好了，趁热吃。", "tool_calls": [{"name": "cook", "arguments": {"dish": "汤"}}]},
    ])
    executor = FakeExecutor(results=[{"ok": True, "status": "done"},
                                     {"ok": True, "status": "done", "note": "走到厨房了"}])
    client = make_app_client(provider=provider, executor=executor)
    client.post("/api/capabilities", json=CAPS)

    res = client.post("/api/talk", json={"npc_id": "cang", "message": "做饭端过来",
                                         "adapter": "mygame"})

    assert len(executor.calls) == 2                            # 收尾轮的工具调用不再执行
    assert text_of(res) == "都办好了，趁热吃。"                  # 台词一定有（delta 帧）
    assert "delta" in kinds(res)
    last = provider.stream_calls[-1]
    assert last["tools"] is None                               # 收尾轮不给工具定义
    assert all(c["tools"] for c in provider.stream_calls[:-1])  # 前面的轮次照常给
    assert kinds(res)[-1] == "done"

def test_talk_bad_tool_arguments_goes_back_to_model(tmp_store, write_persona, make_app_client,
                                                    make_provider):
    """工具参数不是合法 JSON：不拿空参数去执行动作，而是回给模型让它重发。"""
    write_persona("cang")
    provider = make_provider(turns=[
        {"text": "", "tool_calls": [{"name": "cook", "raw_arguments": "{坏"}]},
        {"text": "我再看看怎么做。"},
    ])
    executor = FakeExecutor()
    client = make_app_client(provider=provider, executor=executor)
    client.post("/api/capabilities", json=CAPS)

    res = client.post("/api/talk", json={"npc_id": "cang", "message": "做饭", "adapter": "mygame"})

    assert executor.calls == []                                # 没执行任何动作
    assert memory.load_card("cang", store_dir=tmp_store) == []  # 也没写卡
    assert kinds(res).count("action") == 0
    assert text_of(res) == "我再看看怎么做。"
    tool_msg = provider.stream_calls[1]["messages"][-1]
    assert tool_msg["role"] == "tool" and "合法 JSON" in tool_msg["content"]

def test_talk_mixed_memory_and_action_in_one_round(tmp_store, write_persona, make_app_client,
                                                   make_provider):
    """同一条 assistant 消息里混合记忆工具与动作工具：都执行，顺序按调用顺序。"""
    write_persona("cang")
    provider = make_provider(turns=[
        {"text": "", "tool_calls": [
            {"name": "remember", "arguments": {"content": "玩家爱吃面", "importance": 7}},
            {"name": "cook", "arguments": {"dish": "面"}},
        ]},
        {"text": "记住了，也做好了。"},
    ])
    executor = FakeExecutor()
    client = make_app_client(provider=provider, executor=executor)
    client.post("/api/capabilities", json=CAPS)

    client.post("/api/talk", json={"npc_id": "cang", "message": "记住我爱吃面，做一碗",
                                   "adapter": "mygame"})

    assert [e["content"] for e in memory.load_card("cang", store_dir=tmp_store)] == [
        "玩家爱吃面"]                                          # 只剩 remember 写的这条

def test_talk_without_execute_url_gets_no_action_tools(tmp_store, write_persona,
                                                       make_app_client, make_provider):
    """没给执行接口 = 没有可执行的动作：动作不进工具定义（协议 §1）。"""
    write_persona("cang")
    provider = make_provider(turns=[{"text": "嗯。"}])
    executor = FakeExecutor()
    client = make_app_client(provider=provider, executor=executor)
    client.post("/api/capabilities", json={
        "adapter": "mygame", "protocol_version": CAPS["protocol_version"],
        "actions": CAPS["actions"]})

    client.post("/api/talk", json={"npc_id": "cang", "message": "做顿饭", "adapter": "mygame"})

    names = [t["function"]["name"] for t in provider.stream_calls[0]["tools"]]
    assert names == ["remember", "recall"]
    assert executor.calls == []

def test_talk_tool_definitions_follow_whitelist(tmp_store, write_persona, make_app_client,
                                                make_provider):
    write_persona("cang")
    provider = make_provider(turns=[{"text": "嗯。"}])
    client = make_app_client(provider=provider)
    client.post("/api/capabilities", json=CAPS)

    client.post("/api/talk", json={"npc_id": "cang", "message": "在吗", "adapter": "mygame"})

    names = [t["function"]["name"] for t in provider.stream_calls[0]["tools"]]
    assert names == ["remember", "recall", "chat", "cook", "goto"]   # remember/recall 在前，动作按名排

def test_talk_offline_adapter_gets_no_action_tools(tmp_store, write_persona, make_app_client,
                                               make_provider):
    write_persona("cang")
    provider = make_provider(turns=[
        {"text": "", "tool_calls": [{"name": "cook", "arguments": {"dish": "面"}}]},
        {"text": "嗯，我记下了。"},
    ])
    client = make_app_client(provider=provider, heartbeat_timeout_override=0.0)
    client.post("/api/capabilities", json=CAPS)

    res = client.post("/api/talk", json={"npc_id": "cang", "message": "做饭", "adapter": "mygame"})

    names = [t["function"]["name"] for t in provider.stream_calls[0]["tools"]]
    assert names == ["remember", "recall"]                         # adapter 离线 → 不给动作工具
    assert "action" not in kinds(res)

def test_talk_heartbeat_kept_alive_by_request(tmp_store, write_persona, make_app_client,
                                              make_provider):
    write_persona("cang")
    provider = make_provider(turns=[{"text": "嗯。"}])
    client = make_app_client(provider=provider)
    client.post("/api/capabilities", json=CAPS)

    client.post("/api/talk", json={"npc_id": "cang", "message": "在吗", "adapter": "mygame"})

    names = [t["function"]["name"] for t in provider.stream_calls[0]["tools"]]
    assert "cook" in names                                         # 请求里捎带 adapter 即刷新心跳，视为活着


# ── 报到校验 / 注册表语义 / 执行超时 ─────────────────────

def test_capabilities_execute_url_type_and_state(tmp_store, write_persona, make_app_client):
    """execute_url 必须是字符串（非法 → 400）；报到后能在 /api/state 看到。"""
    client = make_app_client()
    assert client.post("/api/capabilities",
                       json=dict(CAPS, execute_url=123)).status_code == 400

    assert client.post("/api/capabilities", json=CAPS).status_code == 200
    assert client.get("/api/state").json()["adapters"]["mygame"]["execute_url"] == CAPS["execute_url"]

def test_execute_timeout_env(monkeypatch):
    """NPC_EXECUTE_TIMEOUT 现读、可热切；非法值回默认 30s。"""
    import server

    monkeypatch.delenv("NPC_EXECUTE_TIMEOUT", raising=False)
    assert server.execute_timeout() == 30.0

    monkeypatch.setenv("NPC_EXECUTE_TIMEOUT", "5")
    assert server.execute_timeout() == 5.0

    monkeypatch.setenv("NPC_EXECUTE_TIMEOUT", " 坏 ")
    assert server.execute_timeout() == 30.0


def _caps_with_timeout(value):
    return {**CAPS, "actions": [
        {**CAPS["actions"][0], "timeout_seconds": value}, *CAPS["actions"][1:]]}


def test_talk_action_uses_declared_timeout_seconds(tmp_store, write_persona,
                                                   make_app_client, make_provider,
                                                   monkeypatch):
    """C2：动作级 timeout_seconds 覆盖该动作的执行等待上限。"""
    write_persona("cang")
    monkeypatch.setenv("NPC_EXECUTE_TIMEOUT", "30")
    provider = make_provider(turns=[
        {"text": "", "tool_calls": [{"name": "cook", "arguments": {"dish": "面"}}]},
        {"text": "好。"},
    ])
    executor = FakeExecutor()
    client = make_app_client(provider=provider, executor=executor)
    assert client.post("/api/capabilities", json=_caps_with_timeout(2.5)).status_code == 200

    client.post("/api/talk", json={"npc_id": "cang", "message": "做饭", "adapter": "mygame"})

    assert executor.calls[0]["timeout"] == 2.5


def test_talk_action_timeout_clamped_to_global(tmp_store, write_persona, make_app_client,
                                               make_provider, monkeypatch, caplog):
    """timeout_seconds 超过全局 NPC_EXECUTE_TIMEOUT → 运行时钳制到全局并记日志。"""
    import logging

    caplog.set_level(logging.WARNING)
    write_persona("cang")
    monkeypatch.setenv("NPC_EXECUTE_TIMEOUT", "1.5")
    provider = make_provider(turns=[
        {"text": "", "tool_calls": [{"name": "cook", "arguments": {"dish": "面"}}]},
        {"text": "好。"},
    ])
    executor = FakeExecutor()
    client = make_app_client(provider=provider, executor=executor)
    assert client.post("/api/capabilities", json=_caps_with_timeout(99)).status_code == 200

    client.post("/api/talk", json={"npc_id": "cang", "message": "做饭", "adapter": "mygame"})

    assert executor.calls[0]["timeout"] == 1.5
    assert "action_timeout_clamped" in caplog.text

def test_registry_execute_url_semantics():
    """执行接口地址：离线 / 没声明 → None；只有恰好一个在线 adapter 时才兜底。"""
    import server

    reg = server.Registry(timeout=60.0)
    reg.declare("mygame", [{"name": "cook", "description": "做饭", "params": {}}],
                execute_url="http://127.0.0.1:8766/execute")
    assert reg.execute_url("mygame") == "http://127.0.0.1:8766/execute"
    assert reg.execute_url(None) == "http://127.0.0.1:8766/execute"   # 只有一个在线 adapter → 用它

    reg.declare("other", [{"name": "x", "description": "y", "params": {}}])  # 没给执行接口
    assert reg.execute_url(None) is None                              # 两个在线 → 不猜
    assert reg.execute_url("other") is None

    offline = server.Registry(timeout=0.0)
    offline.declare("mygame", [{"name": "cook", "description": "做饭", "params": {}}],
                    execute_url="http://127.0.0.1:8766/execute")
    assert offline.execute_url("mygame") is None                       # 离线 → 不调动作

def test_registry_actions_empty_when_offline():
    import server

    reg = server.Registry(timeout=0.0)
    reg.declare("mygame", [{"name": "cook", "description": "做饭", "params": {}}])
    assert reg.actions("mygame") == []
    assert reg.actions(None) == []

    reg2 = server.Registry(timeout=60.0)
    reg2.declare("mygame", [{"name": "cook", "description": "做饭", "params": {}}])
    assert reg2.actions("mygame")[0]["name"] == "cook"
    assert reg2.actions(None)[0]["name"] == "cook"          # 只有一个在线 adapter → 用它


# ── 执行器与工具调用缓冲（单元）─────────────────────────

def test_http_execute_real_roundtrip():
    """默认执行器走一条真的本地 HTTP（零外网）：POST JSON → 解析 JSON 响应。"""
    import asyncio
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    import turn

    seen = {}

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *args):
            pass

        def do_POST(self):
            length = int(self.headers.get("Content-Length") or 0)
            seen["payload"] = json.loads(self.rfile.read(length).decode("utf-8"))
            body = json.dumps({"ok": True, "status": "done"},
                              ensure_ascii=False).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=httpd.serve_forever)
    thread.daemon = True
    thread.start()
    try:
        url = "http://127.0.0.1:%d/execute" % httpd.server_address[1]
        result = asyncio.run(turn._http_execute(url, {
            "npc_id": "cang", "action": "cook", "params": {"dish": "面"}, "adapter": "mygame"}, 5.0))
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join(timeout=2)

    assert result == {"ok": True, "status": "done"}
    assert seen["payload"]["action"] == "cook"

def test_tool_call_buffer_reassembles_split_chunks():
    import turn

    buf = turn._ToolCallBuffer()
    buf.feed({"index": 0, "id": "call_1", "function_name": "co", "function_arguments": None})
    buf.feed({"index": 0, "id": None, "function_name": "ok", "function_arguments": '{"dish"'})
    buf.feed({"index": 0, "id": None, "function_name": None, "function_arguments": ': "面"}'})

    call = buf.finalize(0)
    assert call == {"id": "call_1", "name": "cook", "args": {"dish": "面"}}

def test_tool_call_buffer_tolerates_bad_json():
    import turn

    buf = turn._ToolCallBuffer()
    buf.feed({"index": 0, "function_name": "cook", "function_arguments": "{坏"})
    call = buf.finalize(0)
    assert call["args"] == {}
    assert call["bad_args"] is True                            # 标记出来，执行前要回给模型重发
    assert call["name"] == "cook" and call["id"]               # 不抛异常，照样给出调用形态

    # 合法 JSON 但不是对象（数组 / 字符串）同样按坏参数处理
    buf2 = turn._ToolCallBuffer()
    buf2.feed({"index": 0, "function_name": "cook", "function_arguments": "[1, 2]"})
    assert buf2.finalize(0)["bad_args"] is True

def test_tools_module_whitelist_matches_server():
    """server 用 tools 的白名单判定动作，不另立一套。"""
    assert tools.is_action_tool("cook", CAPS["actions"]) is True
    assert tools.is_action_tool("dance", CAPS["actions"]) is False


# ── 动作参数校验（NPC_VALIDATE_ACTION_ARGS）────────────

def test_capabilities_rejects_bad_param_spec(tmp_store, write_persona, make_app_client):
    """params 值形态非法 → 报到 400（别让 LLM 看到一份坏 schema）。"""
    client = make_app_client()
    bad_type = {"adapter": "mygame", "execute_url": "http://127.0.0.1:8766/execute",
                "protocol_version": CAPS["protocol_version"],
                "actions": [{"name": "give", "description": "给钱",
                             "params": {"amount": {"type": "money"}}}]}
    bad_shape = {"adapter": "mygame", "protocol_version": CAPS["protocol_version"],
                 "actions": [{"name": "give", "description": "给钱",
                              "params": {"amount": 123}}]}
    assert client.post("/api/capabilities", json=bad_type).status_code == 400
    assert client.post("/api/capabilities", json=bad_shape).status_code == 400

def test_invalid_action_args_blocked_before_adapter(tmp_store, write_persona, make_app_client,
                                                make_provider, monkeypatch, tmp_path):
    """开关开：缺必填不下发给 adapter，回灌「参数不合法…请重发」，trace 记 invalid_args。"""
    trace_file = tmp_path / "trace.jsonl"
    monkeypatch.setenv("NPC_TRACE_FILE", str(trace_file))
    monkeypatch.setenv("NPC_VALIDATE_ACTION_ARGS", "1")
    write_persona("cang")
    provider = make_provider(turns=[
        {"text": "", "tool_calls": [{"name": "cook", "arguments": {}}]},   # 缺 dish
        {"text": "", "tool_calls": [{"name": "cook", "arguments": {"dish": "面"}}]},
        {"text": "煮上了。"},
    ])
    executor = FakeExecutor()
    client = make_app_client(provider=provider, executor=executor)
    client.post("/api/capabilities", json=CAPS)

    res = client.post("/api/talk", json={"npc_id": "cang", "message": "做饭", "adapter": "mygame"})

    assert len(executor.calls) == 1                        # 非法那次没到 adapter
    assert executor.calls[0]["payload"]["params"] == {"dish": "面"}
    tool_texts = [m["content"] for m in provider.stream_calls[1]["messages"]
                  if m["role"] == "tool"]
    assert len(tool_texts) == 2                            # 非法回灌 + 合法执行各一条
    assert any("参数不合法" in t and "请重发" in t for t in tool_texts)
    assert kinds(res).count("action") == 1                 # 只有合法那次进帧
    trace = json.loads(trace_file.read_text("utf-8").splitlines()[0])
    assert trace["tools"][0]["status"] == "invalid_args" and trace["tools"][0]["ok"] is False
    assert memory.load_card("cang", store_dir=tmp_store) == []      # 动作结果不写卡


def test_out_of_range_action_arg_blocked_before_adapter(tmp_store, write_persona, make_app_client,
                                                    make_provider, monkeypatch):
    """minimum / maximum：越界参数不下发给 adapter，回灌错误；模型重发合法值才执行。"""
    monkeypatch.setenv("NPC_VALIDATE_ACTION_ARGS", "1")
    write_persona("cang")
    provider = make_provider(turns=[
        {"text": "", "tool_calls": [{"name": "give", "arguments": {"amount": 99}}]},   # 越界
        {"text": "", "tool_calls": [{"name": "give", "arguments": {"amount": 5}}]},
        {"text": "给过了。"},
    ])
    executor = FakeExecutor()
    client = make_app_client(provider=provider, executor=executor)
    client.post("/api/capabilities", json={
        "adapter": "mygame", "execute_url": "http://127.0.0.1:8766/execute",
        "protocol_version": CAPS["protocol_version"],
        "actions": [{"name": "give", "description": "给钱", "params": {
            "amount": {"type": "integer", "description": "金额",
                       "minimum": 1, "maximum": 10}}}]})

    client.post("/api/talk", json={"npc_id": "cang", "message": "给钱", "adapter": "mygame"})

    assert len(executor.calls) == 1                        # 越界那次没到 adapter
    assert executor.calls[0]["payload"]["params"] == {"amount": 5}
    tool_texts = [m["content"] for m in provider.stream_calls[1]["messages"]
                  if m["role"] == "tool"]
    assert any("参数不合法" in t and "不能大于 10" in t for t in tool_texts)

def test_validate_action_args_on_by_default(tmp_store, write_persona, make_app_client,
                                            make_provider, monkeypatch):
    """未设 NPC_VALIDATE_ACTION_ARGS：默认开启 —— 缺必填被拦下，不下发 adapter；重发合法值才执行。"""
    monkeypatch.delenv("NPC_VALIDATE_ACTION_ARGS", raising=False)
    write_persona("cang")
    provider = make_provider(turns=[
        {"text": "", "tool_calls": [{"name": "cook", "arguments": {}}]},   # 缺 dish
        {"text": "", "tool_calls": [{"name": "cook", "arguments": {"dish": "面"}}]},
        {"text": "煮上了。"},
    ])
    executor = FakeExecutor()
    client = make_app_client(provider=provider, executor=executor)
    client.post("/api/capabilities", json=CAPS)

    client.post("/api/talk", json={"npc_id": "cang", "message": "做饭", "adapter": "mygame"})

    assert len(executor.calls) == 1
    assert executor.calls[0]["payload"]["params"] == {"dish": "面"}


def test_validate_off_keeps_old_passthrough(tmp_store, write_persona, make_app_client,
                                            make_provider, monkeypatch):
    """开关显式关（NPC_VALIDATE_ACTION_ARGS=0，排障出口）：缺必填也照发给 adapter。"""
    monkeypatch.setenv("NPC_VALIDATE_ACTION_ARGS", "0")
    write_persona("cang")
    provider = make_provider(turns=[
        {"text": "", "tool_calls": [{"name": "cook", "arguments": {}}]},
        {"text": "好。"},
    ])
    executor = FakeExecutor()
    client = make_app_client(provider=provider, executor=executor)
    client.post("/api/capabilities", json=CAPS)

    client.post("/api/talk", json={"npc_id": "cang", "message": "做饭", "adapter": "mygame"})

    assert len(executor.calls) == 1
    assert executor.calls[0]["payload"]["params"] == {}

def test_object_params_converted_before_execute(tmp_store, write_persona, make_app_client,
                                                make_provider, monkeypatch):
    """对象写法全链路：schema 按类型/枚举生成；可无损转换的字符串转型后下发。"""
    monkeypatch.setenv("NPC_VALIDATE_ACTION_ARGS", "1")
    write_persona("cang")
    provider = make_provider(turns=[
        {"text": "", "tool_calls": [{"name": "give",
                                     "arguments": {"amount": "3", "kind": "coin"}}]},
        {"text": "给过了。"},
    ])
    executor = FakeExecutor()
    client = make_app_client(provider=provider, executor=executor)
    client.post("/api/capabilities", json={
        "adapter": "mygame", "execute_url": "http://127.0.0.1:8766/execute",
        "protocol_version": CAPS["protocol_version"],
        "actions": [{"name": "give", "description": "给钱", "params": {
            "amount": {"type": "integer", "description": "金额"},
            "kind": {"type": "string", "enum": ["coin", "gem"], "optional": True},
            "note": {"type": "string", "optional": True}}}]})

    client.post("/api/talk", json={"npc_id": "cang", "message": "给三枚钱", "adapter": "mygame"})

    fn = [t for t in provider.stream_calls[0]["tools"]
          if t["function"]["name"] == "give"][0]["function"]["parameters"]
    assert fn["properties"]["amount"] == {"type": "integer", "description": "金额"}
    assert fn["required"] == ["amount"]                   # optional 不进 required
    payload = executor.calls[0]["payload"]
    assert payload["params"] == {"amount": 3, "kind": "coin"}   # "3" → 3；optional 未给不带
