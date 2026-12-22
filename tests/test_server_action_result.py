"""server.py 测试 —— /api/action_result（协议 §3.4）：call_id 精确销账、TTL 过期、非法入参 400。

动作结果**不写记忆卡**（2026-12-14 用户拍板「全不记」）：回报只把 pending 里那条销掉，
让它离开近况层的「进行中 / 待确认」。
`call_id` 必填（非空字符串），旧 adapter 的 FIFO 兜底与 `note` 兼容路径均已移除。
"""

from __future__ import annotations

import pytest

import memory
from conftest import CAPS, FakeExecutor

# ── /api/action_result（游戏回报 → 只销账，不写卡）──────────────

def test_action_result_does_not_write_memory(tmp_store, write_persona, make_app_client):
    write_persona("cang")
    client = make_app_client()

    res = client.post("/api/action_result", json={
        "npc_id": "cang", "action": "cook", "ok": True, "call_id": "call-x"})

    assert res.status_code == 200
    assert res.json() == {"ok": True, "npc_id": "cang", "call_id": "call-x",
                          "matched": False, "warnings": []}
    assert memory.load_card("cang", store_dir=tmp_store) == []


def test_action_result_failure_is_not_recorded_either(tmp_store, write_persona, make_app_client):
    write_persona("cang")
    client = make_app_client()

    res = client.post("/api/action_result", json={
        "npc_id": "cang", "action": "goto", "ok": False, "call_id": "call-y"})

    assert res.status_code == 200
    assert memory.load_card("cang", store_dir=tmp_store) == []


def test_action_result_unknown_call_id_is_not_matched(tmp_store, write_persona, make_app_client):
    """未知 / 重复 / 已过期的 call_id：不销账，仍返回 200，并回显 call_id。"""
    write_persona("cang")
    client = make_app_client()

    res = client.post("/api/action_result", json={
        "npc_id": "cang", "action": "cook", "ok": True, "call_id": "查无此id"})

    assert res.status_code == 200
    assert res.json() == {"ok": True, "npc_id": "cang", "call_id": "查无此id",
                          "matched": False, "warnings": []}
    assert memory.load_card("cang", store_dir=tmp_store) == []


def test_action_result_call_id_strips_whitespace(tmp_store, write_persona, make_app_client):
    """call_id 首尾空白会被归一（精确销账 = 忽略首尾空白后精确匹配）。"""
    write_persona("cang")
    client = make_app_client()
    res = client.post("/api/action_result", json={
        "npc_id": "cang", "action": "cook", "ok": True, "call_id": "  call-x  "})
    assert res.status_code == 200
    assert res.json()["call_id"] == "call-x" and res.json()["matched"] is False


def test_action_result_mismatch_still_resolves_with_warning(tmp_store, write_persona,
                                                            make_app_client, make_provider,
                                                            caplog):
    """npc_id / action 与登记条目不一致：仍按 call_id 销账，但响应告警并写日志。"""
    import logging

    caplog.set_level(logging.WARNING)
    write_persona("cang")
    provider = make_provider(turns=[
        {"text": "", "tool_calls": [{"name": "mygame__cook", "arguments": {"dish": "面"}}]},
        {"text": "行。"},
    ])
    executor = FakeExecutor(result={"ok": False, "status": "running", "note": ""})
    client = make_app_client(provider=provider, executor=executor)
    client.post("/api/capabilities", json=CAPS)
    client.post("/api/talk", json={"npc_id": "cang", "message": "做饭", "adapter": "mygame"})
    call_id = executor.calls[0]["payload"]["call_id"]
    pending = client.app.state.pending
    assert len(pending) == 1

    res = client.post("/api/action_result", json={
        "npc_id": "bai", "action": "goto", "ok": True, "call_id": call_id})

    assert res.status_code == 200
    data = res.json()
    assert data["matched"] is True and data["call_id"] == call_id
    assert [w["code"] for w in data["warnings"]] == [
        "action_result_mismatch", "action_result_mismatch"]
    assert [w["path"] for w in data["warnings"]] == ["npc_id", "action"]
    assert len(pending) == 0                          # 仍按 call_id 销账
    assert "action_result_mismatch" in caplog.text


def test_action_result_missing_call_id_400(tmp_store, write_persona, make_app_client):
    """call_id 必填：缺省 / null / 空白串 / 非字符串一律 400（不再走 FIFO 兜底）。"""
    write_persona("cang")
    client = make_app_client()
    for bad in ({}, {"call_id": None}, {"call_id": ""}, {"call_id": "   "},
                {"call_id": 42}):
        payload = {"npc_id": "cang", "action": "cook", "ok": True, **bad}
        res = client.post("/api/action_result", json=payload)
        assert res.status_code == 400, bad
        assert "call_id" in res.json()["detail"]


@pytest.mark.parametrize("bad", [
    {},
    {"npc_id": "cang"},
    {"npc_id": "cang", "action": "cook"},
    {"npc_id": "cang", "action": "cook", "ok": "true"},
    {"npc_id": "cang", "action": "cook", "ok": True},
])
def test_action_result_invalid_400(tmp_store, write_persona, make_app_client, bad):
    write_persona("cang")
    client = make_app_client()
    assert client.post("/api/action_result", json=bad).status_code == 400


# ── pending 对账（call_id 精确销账 / TTL 过期）──

def test_action_result_call_id_match_does_not_mix_same_action(tmp_store, write_persona,
                                                             make_app_client, make_provider):
    """同一 NPC 连开两个同名动作：按 call_id 精确销账，互不串。"""
    write_persona("cang")
    provider = make_provider(turns=[
        {"text": "", "tool_calls": [{"name": "mygame__cook", "arguments": {"dish": "面"}}]},
        {"text": "行。"},
        {"text": "", "tool_calls": [{"name": "mygame__cook", "arguments": {"dish": "汤"}}]},
        {"text": "行。"},
    ])
    executor = FakeExecutor(result={"ok": False, "status": "running", "note": ""})
    client = make_app_client(provider=provider, executor=executor)
    client.post("/api/capabilities", json=CAPS)

    for message in ("做点面", "再弄碗汤"):
        client.post("/api/talk", json={"npc_id": "cang", "message": message, "adapter": "mygame"})

    pending = client.app.state.pending
    first_id = executor.calls[0]["payload"]["call_id"]
    second_id = executor.calls[1]["payload"]["call_id"]
    assert len(pending) == 2 and first_id != second_id

    # 先回报**后**开的那条：销掉的必须是它自己，剩下的是先开那条
    res = client.post("/api/action_result", json={
        "npc_id": "cang", "action": "cook", "ok": True, "call_id": second_id})
    assert res.json() == {"ok": True, "npc_id": "cang", "call_id": second_id,
                          "matched": True, "warnings": []}
    assert [info["call_id"] for info in pending.alive("cang")] == [first_id]

    res = client.post("/api/action_result", json={
        "npc_id": "cang", "action": "cook", "ok": True, "call_id": first_id})
    assert res.json()["matched"] is True and res.json()["call_id"] == first_id
    assert len(pending) == 0
    assert memory.load_card("cang", store_dir=tmp_store) == []


def test_pending_ttl_expiry_clears_without_card(tmp_store, write_persona, make_app_client,
                                               make_provider, monkeypatch):
    """TTL 到点还没回报 → 清掉待定（只告警，不写卡）；迟到的回报对不上账。"""
    write_persona("cang")
    monkeypatch.setenv("NPC_PENDING_TTL", "0")
    provider = make_provider(turns=[
        {"text": "", "tool_calls": [{"name": "mygame__cook", "arguments": {"dish": "面"}}]},
        {"text": "再等等。"},
        {"text": "嗯。"},
    ])
    executor = FakeExecutor(result={"ok": False, "status": "running", "note": ""})
    client = make_app_client(provider=provider, executor=executor)
    client.post("/api/capabilities", json=CAPS)

    client.post("/api/talk", json={"npc_id": "cang", "message": "做饭", "adapter": "mygame"})
    call_id = executor.calls[0]["payload"]["call_id"]
    assert len(client.app.state.pending) == 1
    assert memory.load_card("cang", store_dir=tmp_store) == []

    client.post("/api/talk", json={"npc_id": "cang", "message": "好了没"})   # 下一轮开头顺手 expire

    assert len(client.app.state.pending) == 0
    assert memory.load_card("cang", store_dir=tmp_store) == []      # 过期不写卡

    late = client.post("/api/action_result", json={
        "npc_id": "cang", "action": "cook", "ok": True, "call_id": call_id})

    assert late.json()["matched"] is False                     # 已被 TTL 清掉 → 对不上账
    assert memory.load_card("cang", store_dir=tmp_store) == []


def test_action_result_at_ttl_boundary_still_matches(tmp_store, write_persona,
                                                     make_app_client, make_provider,
                                                     monkeypatch):
    """TTL 边界才到的回报：先销账再清理过期 —— 仍算命中，不被 expire 先扫掉。"""
    write_persona("cang")
    monkeypatch.setenv("NPC_EXECUTE_TIMEOUT", "0.05")
    monkeypatch.setenv("NPC_PENDING_TTL", "0")
    provider = make_provider(turns=[
        {"text": "", "tool_calls": [{"name": "mygame__cook", "arguments": {"dish": "面"}}]},
        {"text": "稍等。"},
    ])
    executor = FakeExecutor(delay=0.5)
    client = make_app_client(provider=provider, executor=executor)
    client.post("/api/capabilities", json=CAPS)
    client.post("/api/talk", json={"npc_id": "cang", "message": "做饭", "adapter": "mygame"})
    call_id = executor.calls[0]["payload"]["call_id"]

    res = client.post("/api/action_result", json={
        "npc_id": "cang", "action": "cook", "ok": True, "call_id": call_id})

    assert res.json()["matched"] is True
    assert memory.load_card("cang", store_dir=tmp_store) == []


def test_action_result_with_adapter_refreshes_heartbeat(tmp_store, write_persona, make_app_client):
    """回报结果时捎带 adapter 也算一次心跳（协议 §1 / 简报 §3）。

    场景：adapter 执行长动作（>60s 没说话）后回报 —— 不该被判离线，否则大脑不再调动作。
    口径：只刷新**已报到过**的 adapter；不带 adapter 不猜是哪一个，心跳不动。
    """
    write_persona("cang")
    client = make_app_client()
    client.post("/api/capabilities", json=CAPS)
    registry = client.app.state.registry

    def online():
        return client.get("/api/state").json()["adapters"]["mygame"]["online"]

    registry._adapters["mygame"]["last_seen"] = 0.0            # 伪造成很久以前的心跳 = 已离线
    assert online() is False

    res = client.post("/api/action_result", json={
        "npc_id": "cang", "action": "cook", "ok": True, "call_id": "c1", "adapter": "mygame"})

    assert res.status_code == 200
    assert online() is True                               # 回报捎带 adapter → 心跳刷新、重新在线

    registry._adapters["mygame"]["last_seen"] = 0.0
    client.post("/api/action_result", json={
        "npc_id": "cang", "action": "cook", "ok": True, "call_id": "c2"})   # 不带 adapter

    assert online() is False                              # 不带 adapter 不刷新（不猜是哪个 adapter）
