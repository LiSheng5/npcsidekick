"""server.py 测试（游戏面主链路）—— 报到校验 / talk 基础与装配 / 记忆工具循环 / 降级。

按端点拆分后的分工：动作执行与工具轮 → test_server_actions.py；
动作结果回报与 pending 对账 → test_server_action_result.py；
/api/state、/api/npcs 与大脑装配 → test_server_state.py。"""

from __future__ import annotations

import json

import pytest

import chatlog
import memory
from conftest import CAPS, BoomProvider, kinds, text_of
from core import protocol

# ── /api/capabilities（adapter 报到：声明动作 + 心跳）─────────

PROTO = CAPS["protocol_version"]


def test_capabilities_ok(tmp_store, write_persona, make_app_client):
    client = make_app_client()

    res = client.post("/api/capabilities", json=CAPS)

    assert res.status_code == 200
    data = res.json()
    assert data["ok"] is True
    assert data["adapter"] == "mygame"
    assert data["actions"] == ["cook", "goto", "chat"]
    assert data["protocol_version"] == protocol.PROTOCOL_VERSION
    assert data["warnings"] == []
    assert "legacy" not in data
    assert client.get("/api/state").json()["adapters"]["mygame"]["actions"] == 3


# ── /api/capabilities：严格校验（description 唯一 / 未知键 400 / 标准形态）──

def test_capabilities_accepts_description_only(tmp_store, write_persona, make_app_client):
    """只接受标准写法 description；归一后写入注册表（description 字段）。"""
    client = make_app_client()
    res = client.post("/api/capabilities", json={
        "adapter": "mygame", "protocol_version": PROTO,
        "actions": [
            {"name": "cook", "description": "做饭", "params": {}},
            {"name": "give", "description": "给钱", "params": {}},
        ]})

    assert res.status_code == 200
    data = res.json()
    assert data["actions"] == ["cook", "give"]
    assert data["warnings"] == []
    registered = client.get("/api/capabilities").json()["adapters"]["mygame"]["actions"]
    assert [a["description"] for a in registered] == ["做饭", "给钱"]


def test_capabilities_rejects_desc_alias_with_action_context(tmp_store, write_persona,
                                                           make_app_client):
    """动作级 desc 别名已移除：直接 400，报错含动作名/位置/改法示例。"""
    client = make_app_client()
    for action in ({"name": "cook", "desc": "做饭"},
                   {"name": "cook", "desc": "旧描述", "description": "新描述"}):
        res = client.post("/api/capabilities", json={
            "adapter": "mygame", "protocol_version": PROTO, "actions": [action]})
        assert res.status_code == 400
        detail = res.json()["detail"]
        assert "actions[0]" in detail and '"cook"' in detail
        assert "desc" in detail and '"description": "做什么"' in detail
    assert "mygame" not in client.get("/api/state").json()["adapters"]


def test_capabilities_unknown_action_field_warns_and_ignores(tmp_store, write_persona,
                                                             make_app_client):
    """动作级未知字段 → 忽略 + warning unknown_key（运行时宽容、开发期严格）。"""
    client = make_app_client()
    res = client.post("/api/capabilities", json={
        "adapter": "mygame", "protocol_version": PROTO,
        "actions": [{"name": "cook", "description": "做饭", "cooldown": 30,
                     "x-category": "厨房"}]})

    assert res.status_code == 200
    data = res.json()
    assert data["actions"] == ["cook"]
    assert [w["code"] for w in data["warnings"]] == ["unknown_key"]
    assert data["warnings"][0]["path"] == "actions[0].cooldown"
    assert "cooldown" in data["warnings"][0]["message"]
    # x- 开头的私有元数据静默忽略、不告警，也不进注册表
    registered = client.get("/api/capabilities").json()["adapters"]["mygame"]["actions"]
    assert registered[0] == {"name": "cook", "description": "做饭", "params": {}}


def test_capabilities_missing_description_error_has_action_and_example(tmp_store, write_persona,
                                                                      make_app_client):
    """缺少 description 的 400 同样要点名动作并给出正确示例。"""
    client = make_app_client()
    res = client.post("/api/capabilities", json={
        "adapter": "mygame", "protocol_version": PROTO,
        "actions": [{"name": "cook", "params": {}}]})
    assert res.status_code == 400
    detail = res.json()["detail"]
    assert "actions[0]" in detail and '"cook"' in detail
    assert "description" in detail and '{"name": "cook", "description": "做什么"}' in detail


def test_capabilities_top_level_unknown_key_warns(tmp_store, write_persona, make_app_client):
    """顶层未知键 → 忽略 + warning；x- 开头的私有键静默忽略。"""
    client = make_app_client()
    res = client.post("/api/capabilities", json={**CAPS, "extra": 1, "x-private": "v"})

    assert res.status_code == 200
    warnings = res.json()["warnings"]
    assert [w["code"] for w in warnings] == ["unknown_key"]
    assert warnings[0]["path"] == "extra"
    assert "x-private" not in str(warnings)


def test_capabilities_bound_on_string_warns_and_is_ignored(tmp_store, write_persona,
                                                           make_app_client):
    """minimum / maximum 写在 string 上：忽略 + bound_ignored，且不进工具定义。"""
    import tools

    client = make_app_client()
    res = client.post("/api/capabilities", json={
        "adapter": "mygame", "protocol_version": PROTO,
        "execute_url": "http://127.0.0.1:8766/execute",
        "actions": [{"name": "cook", "description": "做饭", "params": {
            "dish": {"type": "string", "minimum": 1, "maximum": 5}}}]})

    assert res.status_code == 200
    warnings = res.json()["warnings"]
    assert [w["code"] for w in warnings] == ["bound_ignored", "bound_ignored"]
    assert [w["path"] for w in warnings] == ["actions[0].params.dish.minimum",
                                            "actions[0].params.dish.maximum"]
    entry = client.app.state.registry.tool_capabilities()[0]
    prop = tools.action_tool_schema(entry).to_openai_function()[
        "function"]["parameters"]["properties"]["dish"]
    assert prop == {"type": "string"}


def test_capabilities_accepts_new_param_keywords_and_timeout(tmp_store, write_persona,
                                                              make_app_client):
    """C1/C2：新参数关键字与动作级 timeout_seconds 全部放行，无告警。"""
    client = make_app_client()
    res = client.post("/api/capabilities", json={
        "adapter": "mygame", "protocol_version": PROTO,
        "execute_url": "http://127.0.0.1:8766/execute",
        "actions": [{"name": "cook", "description": "做饭", "timeout_seconds": 2.5,
                     "params": {
                         "dish": {"type": "string", "default": "炒饭",
                                  "examples": ["炒饭"], "minLength": 1,
                                  "maxLength": 20, "pattern": "[\\u4e00-\\u9fff]+"},
                         "spice": {"type": "integer", "exclusiveMinimum": 0,
                                   "exclusiveMaximum": 6, "default": 1,
                                   "optional": True}}}]})
    assert res.status_code == 200, res.text
    assert res.json()["warnings"] == []
    entry = client.app.state.registry.tool_capabilities()[0]
    assert entry["timeout_seconds"] == 2.5


def test_capabilities_rejects_bad_new_param_keywords_and_timeout(tmp_store, write_persona,
                                                                 make_app_client):
    """新关键字的错误形态与非法 timeout_seconds 仍然 400。"""
    client = make_app_client()
    bad_specs = (
        {"type": "string", "minLength": -1},
        {"type": "string", "minLength": True},
        {"type": "string", "maxLength": 1.5},
        {"type": "string", "pattern": "("},
        {"type": "string", "pattern": "(a+)+"},
        {"type": "string", "pattern": "a" * 201},
        {"type": "string", "examples": "x"},
        {"type": "integer", "exclusiveMinimum": "1"},
        {"type": "integer", "exclusiveMaximum": False},
    )
    for spec in bad_specs:
        res = client.post("/api/capabilities", json={
            "adapter": "mygame", "protocol_version": PROTO,
            "actions": [{"name": "cook", "description": "做饭",
                         "params": {"dish": spec}}]})
        assert res.status_code == 400, spec
        assert "params.dish" in res.json()["detail"]
    for timeout in (0, -1, "5", True):
        res = client.post("/api/capabilities", json={
            "adapter": "mygame", "protocol_version": PROTO,
            "actions": [{"name": "cook", "description": "做饭",
                         "timeout_seconds": timeout}]})
        assert res.status_code == 400, timeout
        assert "timeout_seconds" in res.json()["detail"]
    assert "mygame" not in client.get("/api/state").json()["adapters"]


def test_capabilities_new_param_keywords_on_wrong_type_warn(tmp_store, write_persona,
                                                             make_app_client):
    """约束写在不适用的类型上：忽略 + bound_ignored，且不进工具定义。"""
    import tools

    client = make_app_client()
    res = client.post("/api/capabilities", json={
        "adapter": "mygame", "protocol_version": PROTO,
        "execute_url": "http://127.0.0.1:8766/execute",
        "actions": [{"name": "cook", "description": "做饭", "params": {
            "n": {"type": "integer", "minLength": 1, "pattern": "[0-9]+"},
            "s": {"type": "string", "exclusiveMinimum": 1}}}]})
    assert res.status_code == 200, res.text
    warnings = res.json()["warnings"]
    assert [w["code"] for w in warnings] == ["bound_ignored"] * 3
    assert [w["path"] for w in warnings] == [
        "actions[0].params.n.minLength", "actions[0].params.n.pattern",
        "actions[0].params.s.exclusiveMinimum"]
    entry = client.app.state.registry.tool_capabilities()[0]
    props = tools.action_tool_schema(entry).to_openai_function()[
        "function"]["parameters"]["properties"]
    assert props["n"] == {"type": "integer"} and props["s"] == {"type": "string"}


def test_capabilities_accepts_standard_param_keys(tmp_store, write_persona, make_app_client):
    """标准参数键（type / description / enum / minimum / maximum / optional）全部放行。"""
    client = make_app_client()
    res = client.post("/api/capabilities", json={
        "adapter": "mygame", "protocol_version": PROTO,
        "actions": [{"name": "give", "description": "给钱", "params": {
            "amount": {"type": "integer", "description": "金额", "minimum": 1,
                       "maximum": 99, "optional": True},
            "kind": {"type": "string", "enum": ["coin", "gem"]}}}]})

    assert res.status_code == 200
    assert res.json()["warnings"] == []


def test_capabilities_unknown_param_key_warns_and_ignores(tmp_store, write_persona,
                                                           make_app_client):
    """参数级未知键 → 忽略 + warning；x- 开头的键静默忽略、不告警。"""
    client = make_app_client()
    res = client.post("/api/capabilities", json={
        "adapter": "mygame", "protocol_version": PROTO,
        "actions": [{"name": "give", "description": "给钱", "params": {
            "amount": {"type": "integer", "x-custom": True, "unit": "元"}}}]})

    assert res.status_code == 200
    warnings = res.json()["warnings"]
    assert [w["code"] for w in warnings] == ["unknown_key"]
    assert warnings[0]["path"] == "actions[0].params.amount.unit"
    assert "允许的键" in warnings[0]["message"]
    assert "mygame" in client.get("/api/state").json()["adapters"]

    # 只有 x- 私有键 → 静默忽略，warnings 为空
    ok = client.post("/api/capabilities", json={
        "adapter": "mygame", "protocol_version": PROTO,
        "actions": [{"name": "give", "description": "给钱", "params": {
            "amount": {"type": "integer", "x-custom": True}}}]})
    assert ok.status_code == 200 and ok.json()["warnings"] == []


def test_capabilities_rejects_bad_new_param_keys(tmp_store, write_persona, make_app_client):
    """新键形态非法 → 400（与老键同样的响亮失败），并点名动作与参数。"""
    client = make_app_client()
    for spec in ({"type": "integer", "minimum": "1"},
                 {"type": "integer", "maximum": True},
                 {"type": "string", "description": 5}):
        res = client.post("/api/capabilities", json={
            "adapter": "mygame", "protocol_version": PROTO,
            "actions": [{"name": "give", "description": "给钱",
                         "params": {"amount": spec}}]})
        assert res.status_code == 400, spec
        assert '"give"' in res.json()["detail"] and "params.amount" in res.json()["detail"]


@pytest.mark.parametrize("action", [
    {"name": "cook", "description": "做饭", "params": []},
    {"name": "cook", "description": "做饭", "params": {"dish": {"type": "STRING"}}},
    {"name": "cook", "description": "做饭", "params": {"dish": {"type": "money"}}},
])
def test_capabilities_rejects_bad_shapes(tmp_store, write_persona, make_app_client,
                                         action):
    """非 null 的错误类型仍然 400（不因宽容策略放行）。"""
    client = make_app_client()
    res = client.post("/api/capabilities", json={
        "adapter": "mygame", "protocol_version": PROTO, "actions": [action]})
    assert res.status_code == 400
    assert "mygame" not in client.get("/api/state").json()["adapters"]


@pytest.mark.parametrize("action", [
    {"name": "cook", "description": "做饭", "params": None},
    {"name": "cook", "description": "做饭", "params": {"dish": {"type": None}}},
    {"name": "cook", "description": "做饭", "params": {"dish": {"description": None}}},
    {"name": "cook", "description": "做饭", "params": {"dish": {"enum": None}}},
    {"name": "cook", "description": "做饭", "params": {"dish": {"minimum": None}}},
    {"name": "cook", "description": "做饭", "params": {"dish": {"maximum": None}}},
    {"name": "cook", "description": "做饭", "params": {"dish": {"optional": None}}},
])
def test_capabilities_optional_null_treated_as_absent(tmp_store, write_persona,
                                                      make_app_client, action):
    """可选字段写 null → 视为未提供：不报错、无告警，按缺省语义登记。"""
    client = make_app_client()
    res = client.post("/api/capabilities", json={
        "adapter": "mygame", "protocol_version": PROTO, "actions": [action]})
    assert res.status_code == 200, res.text
    assert res.json()["warnings"] == []
    assert "mygame" in client.get("/api/state").json()["adapters"]


def test_capabilities_action_description_null_is_still_missing(tmp_store, write_persona,
                                                               make_app_client):
    """动作级 description 是必填：写 null 视为未提供 → 仍按缺少 description 400。"""
    client = make_app_client()
    res = client.post("/api/capabilities", json={
        "adapter": "mygame", "protocol_version": PROTO,
        "actions": [{"name": "cook", "description": None}]})
    assert res.status_code == 400
    assert "description" in res.json()["detail"]


def test_capabilities_rejects_param_desc_alias(write_persona, make_app_client):
    """参数级 desc 别名已移除：直接 400，报错含动作、参数名、应写成的对象示例。"""
    client = make_app_client()
    bad = {"adapter": "mygame", "protocol_version": PROTO, "actions": [
        {"name": "give", "description": "给钱", "params": {
            "amount": {"type": "integer", "desc": "数量"}}}]}

    res = client.post("/api/capabilities", json=bad)

    assert res.status_code == 400
    detail = res.json()["detail"]
    assert "actions[0]" in detail and '"give"' in detail
    assert "params.amount" in detail
    assert "desc 别名已移除" in detail
    assert '{"type": "integer", "description": "说明"}' in detail
    assert "mygame" not in client.get("/api/state").json()["adapters"]


def test_capabilities_rejects_legacy_string_params(write_persona, make_app_client):
    """老字符串参数写法已移除：params 值必须是对象，传字符串直接 400 并提示改法。"""
    client = make_app_client()
    bad = {"adapter": "mygame", "protocol_version": PROTO, "actions": [
        {"name": "cook", "description": "做饭", "params": {"dish": "菜名"}}]}

    res = client.post("/api/capabilities", json=bad)

    assert res.status_code == 400
    detail = res.json()["detail"]
    assert "actions[0]" in detail and '"cook"' in detail
    assert "params.dish" in detail
    assert "对象" in detail
    assert '{"type": "string", "description": "菜名"}' in detail
    assert "mygame" not in client.get("/api/state").json()["adapters"]   # 没登记进注册表
    assert client.post("/api/capabilities", json=CAPS).status_code == 200


@pytest.mark.parametrize("bad", [
    {},
    {"adapter": "mygame", "protocol_version": PROTO},
    {"adapter": "", "protocol_version": PROTO, "actions": CAPS["actions"]},
    {"adapter": "mygame", "protocol_version": PROTO, "actions": []},
    {"adapter": "mygame", "protocol_version": PROTO, "actions": "不是数组"},
    {"adapter": "mygame", "protocol_version": PROTO, "actions": [{"description": "缺名字"}]},
    {"adapter": "mygame", "protocol_version": PROTO, "actions": [{"name": "cook"}]},
    {"adapter": "mygame", "protocol_version": PROTO,
     "actions": [{"name": "cook", "desc": "旧别名"}]},
    {"adapter": "mygame", "protocol_version": PROTO,
     "actions": [{"name": "cook", "description": "  "}]},
    {"adapter": "mygame", "protocol_version": PROTO,
     "actions": [{"name": "cook", "description": 5}]},
    {"adapter": "mygame", "protocol_version": PROTO,
     "actions": [{"name": "cook", "description": "x", "params": "不是对象"}]},
])
def test_capabilities_invalid_400(tmp_store, write_persona, make_app_client, bad):
    client = make_app_client()
    assert client.post("/api/capabilities", json=bad).status_code == 400


def test_capabilities_execute_url_must_be_http(tmp_store, write_persona, make_app_client):
    """execute_url 可选（null 视为未提供）；非 null 只接受合法 http(s) URL，其余 400。"""
    client = make_app_client()
    for bad in ("file:///etc/passwd", "ftp://x/execute", "http://", "javascript:alert(1)",
                "", "   "):
        res = client.post("/api/capabilities", json=dict(CAPS, execute_url=bad))
        assert res.status_code == 400, bad
    # null → 视为未提供（没有可执行动作），200 且不登记执行接口
    res = client.post("/api/capabilities", json=dict(CAPS, execute_url=None))
    assert res.status_code == 200
    assert client.get("/api/state").json()["adapters"]["mygame"]["execute_url"] is None
    assert client.post("/api/capabilities",
                       json=dict(CAPS, execute_url="http://127.0.0.1:8766/execute")
                       ).status_code == 200
    assert client.post("/api/capabilities",
                       json=dict(CAPS, execute_url="https://adapter.example/execute")
                       ).status_code == 200
    no_url = {k: v for k, v in CAPS.items() if k != "execute_url"}
    assert client.post("/api/capabilities", json=no_url).status_code == 200


def test_malformed_json_body_400(tmp_store, write_persona, make_app_client):
    client = make_app_client()
    res = client.post("/api/capabilities", content=b"{bad json",
                      headers={"Content-Type": "application/json"})
    assert res.status_code == 400


# ── /api/talk：纯聊天（只出 delta 帧）─────────────────────

def test_talk_plain_text(tmp_store, write_persona, make_app_client, make_provider):
    write_persona("cang")
    provider = make_provider(turns=[{"text": "行啊，我去给你煮碗面。"}])
    client = make_app_client(provider=provider)

    res = client.post("/api/talk", json={"npc_id": "cang", "message": "你能帮我做顿饭吗"})

    assert res.status_code == 200
    assert res.headers["content-type"].startswith("text/event-stream")
    assert kinds(res)[-1] == "done" and set(kinds(res)) == {"delta", "done"}
    assert text_of(res) == "行啊，我去给你煮碗面。"
    # 台词进了持久聊天记录（每轮两行：用户一行 + 助手一行）
    assert [m["content"] for m in chatlog.load_turns(
        "cang", store_dir=tmp_store)] == [
        "你能帮我做顿饭吗", "行啊，我去给你煮碗面。"]

def test_talk_play_channel_is_separate_from_main(tmp_store, write_persona,
                                                  make_app_client, make_provider):
    """channel=play（控制台试对话）写独立文件，且主对话与试对话的上下文互不可见。"""
    write_persona("cang")
    provider = make_provider(turns=[{"text": "试答。"}, {"text": "主答。"}])
    client = make_app_client(provider=provider)

    res = client.post("/api/talk", json={"npc_id": "cang", "message": "试问", "channel": "play"})
    assert res.status_code == 200
    assert chatlog.load_turns("cang", store_dir=tmp_store) == []
    assert [m["content"] for m in chatlog.load_turns(
        "cang", store_dir=tmp_store, channel=chatlog.CHANNEL_PLAY)] == ["试问", "试答。"]

    res = client.post("/api/talk", json={"npc_id": "cang", "message": "主问"})
    assert res.status_code == 200
    assert [m["content"] for m in chatlog.load_turns("cang", store_dir=tmp_store)] == ["主问", "主答。"]
    # 主对话拼上下文时看不到试对话的「试问」
    main_messages = provider.stream_calls[-1]["messages"]
    assert all("试问" not in str(m.get("content", "")) for m in main_messages)

    # 试对话下一轮也看不到主对话的「主问」
    client.post("/api/talk", json={"npc_id": "cang", "message": "再试", "channel": "play"})
    play_messages = provider.stream_calls[-1]["messages"]
    assert all("主问" not in str(m.get("content", "")) for m in play_messages)
    assert any("试问" in str(m.get("content", "")) for m in play_messages)

    assert client.post("/api/talk", json={
        "npc_id": "cang", "message": "x", "channel": "evil"}).status_code == 400


def test_talk_observation_reaches_prompt(tmp_store, write_persona, make_app_client, make_provider):
    """观测不进 system：system 只放人设+规矩（固定层，利于前缀缓存），
    观测进最后一条 user 消息的【当前情况】块。"""
    write_persona("cang")
    provider = make_provider(turns=[{"text": "嗯。"}])
    client = make_app_client(provider=provider)

    client.post("/api/talk", json={
        "npc_id": "cang", "message": "在吗",
        "observation": {"summary": "玩家在厨房，刚下班", "nearby": ["玩家", "冰箱"]}})

    messages = provider.stream_calls[0]["messages"]
    system = messages[0]
    assert system["role"] == "system"
    assert "玩家在厨房，刚下班" not in system["content"]   # 观测不在 system（固定层）
    assert "台词" in system["content"]                     # 台词纪律（只输出角色说的话）进了提示词
    user = messages[-1]
    assert user["role"] == "user"
    assert "玩家在厨房，刚下班" in user["content"]          # 观测进了 user 前缀块
    assert user["content"].endswith("玩家说：在吗")

def test_talk_oversized_observation_truncated_with_log(tmp_store, write_persona,
                                                       make_app_client, make_provider,
                                                       monkeypatch, caplog):
    """超长观测按 NPC_BUDGET_STATE 截断、尾部带标记，并记 context_section_truncated 日志。"""
    import logging

    monkeypatch.setenv("NPC_BUDGET_STATE", "20")
    caplog.set_level(logging.WARNING)
    write_persona("cang")
    provider = make_provider(turns=[{"text": "嗯。"}])
    client = make_app_client(provider=provider)

    client.post("/api/talk", json={
        "npc_id": "cang", "message": "在吗",
        "observation": {"summary": "观" * 300}})

    user = provider.stream_calls[0]["messages"][-1]["content"]
    assert "…（已截断）" in user                           # 截断留标记，不静默丢弃
    assert user.endswith("玩家说：在吗")
    assert "观" * 300 not in user                          # 超预算部分真的被截掉了
    assert "context_section_truncated" in caplog.text      # 带层名的日志

def test_talk_chatlog_stores_raw_message_without_prefix(tmp_store, write_persona,
                                                        make_app_client, make_provider):
    """资料块只是 LLM 上下文的前缀，聊天记录里仍只存玩家原话。"""
    import chatlog

    write_persona("cang")
    provider = make_provider(turns=[{"text": "嗯。"}])
    client = make_app_client(provider=provider)

    client.post("/api/talk", json={
        "npc_id": "cang", "message": "在吗",
        "observation": {"summary": "玩家在厨房"}})

    turns = chatlog.load_turns("cang", store_dir=tmp_store)
    assert [m["content"] for m in turns] == ["在吗", "嗯。"]  # 玩家原话，无前缀
    assert "【当前情况】" not in turns[0]["content"]
    assert "玩家说：" not in turns[0]["content"]

def test_talk_missing_fields_400(tmp_store, write_persona, make_app_client):
    write_persona("cang")
    client = make_app_client()

    assert client.post("/api/talk", json={"message": "在吗"}).status_code == 400
    assert client.post("/api/talk", json={"npc_id": "cang"}).status_code == 400
    assert client.post("/api/talk", json={"npc_id": "cang", "message": "  "}).status_code == 400

def test_talk_optional_field_types_strict(tmp_store, write_persona, make_app_client):
    """可选字段不写 / null 用缺省；非 null 写错类型仍 400（voice 不做真值强转）。"""
    write_persona("cang")
    client = make_app_client()
    for extra in ({"save_id": 123},
                  {"channel": 5}, {"channel": "unknown"},
                  {"voice": 1}, {"voice": "true"}, {"voice": "false"},
                  {"adapter": 123}):
        res = client.post("/api/talk", json={"npc_id": "cang", "message": "在吗", **extra})
        assert res.status_code == 400, extra
    # 不写 / 写 null / 写对都 200（null 视为未提供；空白 adapter 视为未带）
    for extra in ({}, {"save_id": None}, {"channel": None}, {"voice": None},
                  {"adapter": None}, {"observation": None},
                  {"voice": False}, {"save_id": "slot1"}, {"channel": "main"},
                  {"adapter": "   "}):
        res = client.post("/api/talk", json={"npc_id": "cang", "message": "在吗", **extra})
        assert res.status_code == 200, extra


def test_talk_unknown_key_ignored_and_logged(tmp_store, write_persona, make_app_client,
                                             make_provider, caplog):
    """talk 顶层未知键 → 忽略（不 400），告警只记结构化日志（SSE 无 JSON 响应体）。"""
    import logging

    caplog.set_level(logging.WARNING)
    write_persona("cang")
    client = make_app_client(provider=make_provider(turns=[{"text": "嗯。"}]))
    res = client.post("/api/talk", json={
        "npc_id": "cang", "message": "在吗", "extra": 1, "x-trace": "t1"})
    assert res.status_code == 200
    assert "request_warning" in caplog.text and "extra" in caplog.text
    assert "x-trace" not in caplog.text


def test_talk_unknown_npc_400(tmp_store, write_persona, make_app_client):
    client = make_app_client()
    res = client.post("/api/talk", json={"npc_id": "nobody", "message": "在吗"})
    assert res.status_code == 400
    assert "nobody" in res.json()["detail"]

def test_talk_rejects_traversal_npc_id(tmp_store, write_persona, make_app_client):
    """npc_id 会拼进文件名：穿越企图一律 400，不许读写 store/ 之外的文件。"""
    write_persona("cang")
    client = make_app_client()

    assert client.post("/api/talk",
                       json={"npc_id": "../store/llm_config", "message": "在吗"}
                       ).status_code == 400
    assert client.post("/api/action_result",
                       json={"npc_id": "cang/../x", "action": "cook", "ok": True}
                       ).status_code == 400


def test_talk_rejects_underscore_persona(tmp_store, persona_dir, write_persona,
                                         make_app_client):
    """`_` 开头的模板/说明文件不算 NPC：/api/talk 不能把它当角色读。"""
    (persona_dir / "_模板.json").write_text(
        json.dumps({"id": "my_npc", "name": "模板", "rules": {"fallback": "嗯。"}},
                   ensure_ascii=False), encoding="utf-8")
    client = make_app_client()

    res = client.post("/api/talk", json={"npc_id": "_模板", "message": "在吗"})

    assert res.status_code == 400
    assert "_模板" in res.json()["detail"]


def test_persona_path_rejects_underscore_prefix(tmp_path):
    """角色卡专用 id 校验：`_` 开头 → ValueError；普通合法 id 照常。"""
    from core.personas import persona_path, valid_persona_id

    assert valid_persona_id("cang") and valid_persona_id("角色.1")
    assert not valid_persona_id("_模板") and not valid_persona_id("../x")
    assert persona_path(tmp_path, "cang") == tmp_path / "cang.json"
    with pytest.raises(ValueError):
        persona_path(tmp_path, "_模板")

def test_talk_broken_persona_400(tmp_store, persona_dir, make_app_client):
    (persona_dir / "cang.json").write_text("{坏", encoding="utf-8")
    client = make_app_client()
    assert client.post("/api/talk", json={"npc_id": "cang", "message": "在吗"}).status_code == 400


# ── /api/talk：记忆工具循环 ──────────────────────────────

def test_talk_runs_remember_then_replies(tmp_store, write_persona, make_app_client, make_provider):
    write_persona("cang")
    provider = make_provider(turns=[
        {"text": "", "tool_calls": [{"name": "remember",
                                     "arguments": {"content": "玩家爱吃面", "importance": 7}}]},
        {"text": "记住了，你爱吃面。"},
    ])
    client = make_app_client(provider=provider)

    res = client.post("/api/talk", json={"npc_id": "cang", "message": "记住：我爱吃面"})

    assert kinds(res)[-1] == "done" and set(kinds(res)) == {"delta", "done"}
    assert text_of(res) == "记住了，你爱吃面。"
    entries = memory.load_card("cang", store_dir=tmp_store)
    assert [e["content"] for e in entries] == ["玩家爱吃面"]      # remember 真的落卡
    assert len(provider.stream_calls) == 2
    # 第二轮上下文里带上了工具结果
    roles = [m["role"] for m in provider.stream_calls[1]["messages"]]
    assert roles[-1] == "tool"

def test_talk_recall_loop(tmp_store, write_persona, make_app_client, make_provider):
    write_persona("cang")
    memory.add_entry("cang", "玩家上次说爱吃面", importance=8, store_dir=tmp_store)
    provider = make_provider(turns=[
        {"text": "", "tool_calls": [{"name": "recall", "arguments": {"query": "面"}}]},
        {"text": "你上次说过爱吃面。"},
    ])
    client = make_app_client(provider=provider)

    res = client.post("/api/talk", json={"npc_id": "cang", "message": "我上次说爱吃啥"})

    assert text_of(res) == "你上次说过爱吃面。"
    tool_msg = provider.stream_calls[1]["messages"][-1]
    assert "玩家上次说爱吃面" in tool_msg["content"]              # 逐字记忆进了上下文

def test_talk_uses_persona_synonyms_explicitly(tmp_store, write_persona,
                                               make_app_client, make_provider):
    """同义词族按角色卡**显式传参**进检索 —— 没有进程级全局表可依赖。

    多 NPC 并发对话时，A 的同义词表不会污染 B 的检索：除了本次请求传进来的表，
    检索不看任何别处（进程级全局同义词表 `memory.set_synonyms` 已删）。
    """
    write_persona("cang", entity_synonyms={"木材": ["木材", "柴", "木头"]})
    wood = memory.add_entry("cang", "存着过冬的木材", importance=5, store_dir=tmp_store)
    memory.add_entry("cang", "灶边的石头", importance=5, store_dir=tmp_store)
    provider = make_provider(turns=[
        {"text": "", "tool_calls": [{"name": "recall", "arguments": {"query": "柴"}}]},
        {"text": "木头在棚里。"},
    ])
    client = make_app_client(provider=provider)

    res = client.post("/api/talk", json={"npc_id": "cang", "message": "柴呢"})

    tool_msg = provider.stream_calls[1]["messages"][-1]
    assert tool_msg["role"] == "tool"
    assert tool_msg["content"] == f"- [{wood['id'][:6]}] 存着过冬的木材"   # 用的是角色卡里的表
    assert not hasattr(memory, "_ACTIVE_SYNONYMS")    # 进程级全局表已不存在
    assert kinds(res)[-1] == "done"

def test_talk_bad_args_on_memory_tool_keeps_missing_arg_error(tmp_store, write_persona,
                                                              make_app_client, make_provider):
    """记忆工具参数坏 JSON：行为不变 —— 照旧执行，落在自己的缺参提示上（不写卡）。"""
    write_persona("cang")
    provider = make_provider(turns=[
        {"text": "", "tool_calls": [{"name": "remember", "raw_arguments": "{坏"}]},
        {"text": "没记住，再说一遍。"},
    ])
    client = make_app_client(provider=provider)

    client.post("/api/talk", json={"npc_id": "cang", "message": "记住点事"})

    tool_msg = provider.stream_calls[1]["messages"][-1]
    assert tool_msg["role"] == "tool" and "缺少 content" in tool_msg["content"]
    assert memory.load_card("cang", store_dir=tmp_store) == []


# ── /api/talk：LLM 不可用降级（回退角色卡规则回复）────────

def test_talk_falls_back_to_persona_rules(tmp_store, write_persona, make_app_client):
    write_persona("cang")
    client = make_app_client(provider=BoomProvider())

    res = client.post("/api/talk", json={"npc_id": "cang", "message": "今天说说狩猎的事"})

    assert res.status_code == 200
    assert kinds(res) == ["delta", "done"]
    assert text_of(res) == "别追跑得快的。"          # 命中角色卡 rules.replies 的关键词
    assert "action" not in kinds(res)

def test_talk_fallback_uses_default_when_no_keyword(tmp_store, write_persona, make_app_client):
    write_persona("cang")
    client = make_app_client(provider=BoomProvider())

    res = client.post("/api/talk", json={"npc_id": "cang", "message": "随便聊聊"})

    assert text_of(res) == "嗯，火塘边坐着说。"


# ── 提示词 / 规则回复 / 思考档位（单元）──────────────────

def test_build_system_prompt_includes_persona_fields():
    from core.personas import build_system_prompt

    prompt = build_system_prompt({
        "identity": "部落的老猎手", "personality": "寡言直接", "speech_style": "短句",
        "voice_samples": ["别追跑得快的。"], "taboos": ["烧湿柴"],
    })

    assert "身份：部落的老猎手" in prompt
    assert "性格：寡言直接" in prompt
    assert "说话风格：短句" in prompt
    assert "别追跑得快的。" in prompt
    assert "禁忌" in prompt and "- 烧湿柴" in prompt
    assert "你绝不会烧湿柴" not in prompt       # 不再拼出「你绝不会绝不…」式双重否定
    assert "recall" in prompt                     # 接地：涉及往事直接 recall 查记忆
    assert "不知道" in prompt                     # 接地：查不到就说不知道，绝不编造


def test_build_system_prompt_persona_lines_do_not_mangle_first_person():
    """标签式人设行：第一人称 identity 不会被拼成「你是我是贝拉…。。」这种病句。"""
    from core.personas import build_system_prompt

    prompt = build_system_prompt({"identity": "我是贝拉，哥特家的女主人。"})

    assert "身份：我是贝拉，哥特家的女主人。" in prompt
    assert "你是我是" not in prompt
    assert "。。" not in prompt


def test_build_system_prompt_profile_wins_over_structured_fields():
    """自由人设（profile）原样进提示词，结构化人设字段全部忽略。"""
    from core.personas import build_system_prompt

    prompt = build_system_prompt({
        "profile": "你是一个嘴硬心软的钟表匠。\n说话爱用比喻。",
        "identity": "不该出现的老猎手",
        "personality": "不该出现的寡言",
        "speech_style": "不该出现的短句",
        "voice_samples": ["不该出现的台词"],
        "taboos": ["不该出现的禁忌"],
    })

    assert "你是一个嘴硬心软的钟表匠。\n说话爱用比喻。" in prompt
    for ghost in ("老猎手", "寡言", "短句", "不该出现的台词", "不该出现的禁忌"):
        assert ghost not in prompt
    assert "规矩:" in prompt                       # 规矩段照常追加


def test_build_system_prompt_profile_accepts_list_of_lines():
    """profile 也可以写成字符串数组（一行一条）。"""
    from core.personas import build_system_prompt

    prompt = build_system_prompt({"profile": ["你是钟表匠。", "", "说话爱用比喻。"]})

    assert "你是钟表匠。\n说话爱用比喻。" in prompt


def test_build_system_prompt_blank_card_still_works():
    """一张只有 id 的卡也能跑：给个兜底身份，规矩照常。"""
    from core.personas import build_system_prompt

    prompt = build_system_prompt({"id": "x"})

    assert "你是一个游戏角色。" in prompt
    assert "规矩:" in prompt

def test_build_system_prompt_drops_observation_param():
    """observation 参数已删 —— 观测走【当前情况】块，system 是固定层（利于前缀缓存）。"""
    import inspect

    from core.personas import build_system_prompt

    assert list(inspect.signature(build_system_prompt).parameters) == ["persona"]
    prompt = build_system_prompt({"identity": "老猎手"})
    assert "当前情况" not in prompt

def test_system_prompt_rules_for_short_replies_and_pending():
    """新规矩：台词和工具调用同一次回复一起给、收尾由模型自己判断、台词要短、
    进行中/待确认的事别重复下达也别吹成做成了。"""
    from core.personas import build_system_prompt

    prompt = build_system_prompt({"identity": "老猎手"})

    assert "把台词和工具调用一起给出来" in prompt
    assert "却不调工具，等于没做" in prompt      # 光说不做是明确禁止的
    assert "说不说收尾也由你判断" in prompt       # 收尾不强制，交给模型
    assert "不想做、不该做或做不到就别调工具" in prompt   # 做不做也由模型判断
    assert "涉及往事或答应过的事" in prompt and "recall 查记忆" in prompt
    assert "台词要短" in prompt and "一到三句" in prompt
    assert "别重复下达" in prompt and "别说成已经做成了" in prompt

def test_system_prompt_rules_keep_runtime_anchors():
    """规矩段必须保留运行时锚点（测试只断言锚点存在，不锁死整段文案）。"""
    from core.personas import build_system_prompt

    prompt = build_system_prompt({"identity": "老猎手"})

    for anchor in ("recall", "【最近发生】", "进行中", "待确认"):
        assert anchor in prompt


def test_system_prompt_rules_for_grounding_unknown_details():
    """接地规矩：资料里没有的细节直接说不知道/没看见，不顺着玩家的话或气氛往下编。"""
    from core.personas import build_system_prompt

    prompt = build_system_prompt({"identity": "老猎手"})

    assert "资料里没有的细节" in prompt
    assert "别顺着玩家的话或气氛往下编" in prompt

def test_system_prompt_matches_new_execution_model():
    """执行模型只有一种：LLM 调用工具执行（动作 = 工具调用）。

    早期"提议 / 回报"是旧模型，任何形式的复辟都要被这条钉住：
    - 行为层要写明动作就是工具调用（不能只说"说出来"）
    - 台词层要保留自然语言（"我去煮饭"），不许描述工具调用本身
    - 提示词里不得再出现"提议"字样
    """
    from core.personas import build_system_prompt

    prompt = build_system_prompt({"identity": "老猎手"})

    assert "工具调用" in prompt          # 行为：动作 = 工具调用，不是"只说不做"
    assert "我去煮饭" in prompt          # 台词：自然语言表达动作
    assert "提议" not in prompt

def test_reasoning_effort_env(tmp_store, monkeypatch):
    """思考档位读环境变量 —— 必须同时隔离落盘层，否则本机存过配置就假失败。

    reasoning_effort() 是三层合并（页面 > store/llm_config.json > 环境变量），
    只 delenv 是不够的：工程默认 store 里若存着 reasoning_effort（比如你在控制台
    存过 "low"），这里就会拿到 "low" 而不是 None —— 换台干净机器又能过，
    属于「依赖本机状态」的坏测试。传 tmp_store 让落盘层落在临时目录。
    """
    import server
    from core import llm_runtime

    llm_runtime.reset_runtime_overrides()      # 清进程内那层（页面改的）
    monkeypatch.delenv("NPC_REASONING_EFFORT", raising=False)
    assert server.reasoning_effort(store_dir=tmp_store) is None

    monkeypatch.setenv("NPC_REASONING_EFFORT", "  ")
    assert server.reasoning_effort(store_dir=tmp_store) is None

    monkeypatch.setenv("NPC_REASONING_EFFORT", "off")
    assert server.reasoning_effort(store_dir=tmp_store) == "off"

    monkeypatch.setenv("NPC_REASONING_EFFORT", " high ")   # 空白剥掉
    assert server.reasoning_effort(store_dir=tmp_store) == "high"
    llm_runtime.reset_runtime_overrides()      # 收尾，别污染别的用例

def test_reasoning_effort_reaches_provider(tmp_store, write_persona, make_app_client,
                                          make_provider, monkeypatch):
    import server

    write_persona("cang")
    provider = make_provider(turns=[{"text": "嗯。"}, {"text": "嗯。"}])
    client = make_app_client(provider=provider)

    client.post("/api/talk", json={"npc_id": "cang", "message": "在吗"})
    assert provider.stream_calls[0]["reasoning_effort"] is None    # 未设置 → 服务端默认

    monkeypatch.setenv("NPC_REASONING_EFFORT", "off")
    client.post("/api/talk", json={"npc_id": "cang", "message": "在吗"})
    assert provider.stream_calls[1]["reasoning_effort"] == "off"   # 现读环境变量，可热切
    assert client.get("/api/state").json()["reasoning_effort"] == "off"

def test_rule_reply_keyword_and_fallback():
    from core.personas import rule_reply

    persona = {"rules": {"replies": {"柴": "挑干透的。"}, "fallback": "嗯。"}}
    assert rule_reply(persona, "柴火怎么选") == "挑干透的。"
    assert rule_reply(persona, "你好") == "嗯。"
    assert rule_reply({}, "你好") == "……"


def test_rule_reply_tolerates_wrong_rules_type():
    """角色卡字段类型写错不崩：rules 不是对象时当没写处理（与文档承诺一致）。"""
    from core.personas import rule_reply

    for bad in ("oops", ["x"], 123, True):
        assert rule_reply({"rules": bad}, "你好") == "……"
    assert rule_reply({"rules": {"replies": "oops", "fallback": "嗯。"}}, "你好") == "嗯。"


def test_talk_fallback_tolerates_wrong_rules_type(tmp_store, write_persona,
                                                  make_app_client):
    """降级路径上 rules 写坏也不能中断 SSE：照常给默认兜底台词并收尾。"""
    write_persona("cang", rules="oops")
    client = make_app_client(provider=BoomProvider())

    res = client.post("/api/talk", json={"npc_id": "cang", "message": "在吗"})

    assert res.status_code == 200
    assert kinds(res) == ["delta", "done"]
    assert text_of(res) == "……"
