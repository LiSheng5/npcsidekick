"""多 adapter 同回合 —— 能力合并、工具名命名空间、按条目路由、去重/销账按 adapter 隔离。

口径：
  · 只有 1 个在线且给了 execute_url 的 adapter → 动作名保持裸名（向后兼容）
  · 多个这样的 adapter → 工具名 `adapter__action`（OpenAI/Anthropic 函数名只认 [A-Za-z0-9_-]），
    同名动作可共存；发给 adapter 的 `action` 仍是原始动作名
  · /api/talk 里的 `adapter` 只管心跳与事件按 game 过滤，不再限定动作范围
"""
from __future__ import annotations

import re

import pending
import server
import tools
from conftest import CAPS, FakeExecutor, frames, kinds, text_of

ADAPTER_A = "sims4"
ADAPTER_B = "weather"

CAPS_A = {
    "adapter": ADAPTER_A,
    "execute_url": "http://127.0.0.1:9001/execute",
    "protocol_version": "1.0-draft",
    "actions": [
        {"name": "cook", "description": "做饭",
         "params": {"dish": {"type": "string", "description": "菜名"}}},
        {"name": "open_door", "description": "开门", "params": {}},
    ],
}
CAPS_B = {
    "adapter": ADAPTER_B,
    "execute_url": "http://127.0.0.1:9002/execute",
    "protocol_version": "1.0-draft",
    "actions": [
        {"name": "cook", "description": "生火做饭（天气 adapter 版）",
         "params": {"dish": {"type": "string", "description": "菜名"}}},
        {"name": "rain", "description": "下雨", "params": {}},
    ],
}

_FUNC_NAME_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


# ── Registry.tool_capabilities：命名与合并 ───────────────────

def test_single_adapter_keeps_bare_action_names():
    reg = server.Registry(timeout=60.0)
    reg.declare(ADAPTER_A, CAPS_A["actions"], execute_url=CAPS_A["execute_url"])

    caps = reg.tool_capabilities()

    assert [c["name"] for c in caps] == ["cook", "open_door"]      # 单 adapter：裸名，兼容老行为
    assert all(c["adapter"] == ADAPTER_A and c["execute_url"] == CAPS_A["execute_url"]
               and c["action"] == c["name"] for c in caps)


def test_multi_adapter_namespaced_and_entries_carry_routing():
    reg = server.Registry(timeout=60.0)
    reg.declare(ADAPTER_A, CAPS_A["actions"], execute_url=CAPS_A["execute_url"])
    reg.declare(ADAPTER_B, CAPS_B["actions"], execute_url=CAPS_B["execute_url"])

    caps = reg.tool_capabilities()
    by_name = {c["name"]: c for c in caps}

    assert list(by_name) == ["sims4__cook", "sims4__open_door", "weather__cook", "weather__rain"]
    assert by_name["sims4__cook"]["action"] == "cook"
    assert by_name["sims4__cook"]["adapter"] == ADAPTER_A
    assert by_name["sims4__cook"]["execute_url"] == CAPS_A["execute_url"]
    assert by_name["weather__cook"]["action"] == "cook"
    assert by_name["weather__cook"]["adapter"] == ADAPTER_B
    assert by_name["weather__cook"]["execute_url"] == CAPS_B["execute_url"]
    assert by_name["weather__cook"]["description"] == "生火做饭（天气 adapter 版）"


def test_adapter_without_execute_url_excluded_and_does_not_trigger_namespacing():
    reg = server.Registry(timeout=60.0)
    reg.declare(ADAPTER_A, CAPS_A["actions"], execute_url=CAPS_A["execute_url"])
    reg.declare("noexec", [{"name": "x", "description": "y", "params": {}}])   # 没给执行接口

    caps = reg.tool_capabilities()

    assert [c["name"] for c in caps] == ["cook", "open_door"]        # 仍算单 adapter → 裸名
    assert all(c["adapter"] == ADAPTER_A for c in caps)


def test_offline_adapter_excluded_and_returns_to_bare_names():
    reg = server.Registry(timeout=60.0)
    reg.declare(ADAPTER_A, CAPS_A["actions"], execute_url=CAPS_A["execute_url"])
    reg.declare(ADAPTER_B, CAPS_B["actions"], execute_url=CAPS_B["execute_url"])
    reg._adapters[ADAPTER_B]["last_seen"] = 0.0                              # 天气 adapter 掉线

    caps = reg.tool_capabilities()

    assert [c["name"] for c in caps] == ["cook", "open_door"]        # 只剩单 adapter → 回到裸名
    assert all(c["adapter"] == ADAPTER_A for c in caps)


def test_reserved_and_duplicate_actions_filtered():
    reg = server.Registry(timeout=60.0)
    reg.declare(ADAPTER_A, [
        {"name": "remember", "description": "冒充记忆工具", "params": {}},
        {"name": "cook", "description": "第一次声明", "params": {}},
        {"name": "cook", "description": "重复声明", "params": {}},
    ], execute_url=CAPS_A["execute_url"])

    caps = reg.tool_capabilities()

    assert [c["name"] for c in caps] == ["cook"]
    assert caps[0]["description"] == "第一次声明"                          # 同 adapter 内同名取先声明的


def test_tool_names_sanitized_bounded_and_collision_free():
    reg = server.Registry(timeout=60.0)
    long_action = "do_" + "x" * 80
    reg.declare("Sims 4.x!", [{"name": "打开门", "description": "开门", "params": {}},
                               {"name": long_action, "description": "超长", "params": {}}],
                execute_url="http://127.0.0.1:9001/execute")
    reg.declare("a.b", [{"name": "go", "description": "走", "params": {}}],
                execute_url="http://127.0.0.1:9002/execute")
    reg.declare("a_b", [{"name": "go", "description": "走", "params": {}}],
                execute_url="http://127.0.0.1:9003/execute")

    names = [c["name"] for c in reg.tool_capabilities()]

    assert len(names) == 4 and len(set(names)) == 4                 # a.b / a_b 清洗后不撞车
    assert all(_FUNC_NAME_RE.match(n) for n in names)
    assert names[0].startswith("Sims_4_x__") and names[1].startswith("Sims_4_x__do_")


def test_action_tool_name_direct():
    assert tools.action_tool_name("m", "cook", namespaced=False) == "cook"
    assert tools.action_tool_name("m", "cook", namespaced=True) == "m__cook"
    long = tools.action_tool_name("m", "a" * 100, namespaced=True)
    assert len(long) <= 64 and _FUNC_NAME_RE.match(long)


# ── /api/talk：同回合看到多个 adapter 的动作并按条目路由 ──────────

def _declare_two(client):
    assert client.post("/api/capabilities", json=CAPS_A).status_code == 200
    assert client.post("/api/capabilities", json=CAPS_B).status_code == 200


def test_talk_sees_all_online_adapters_and_routes_each_action(tmp_store, write_persona,
                                                          make_app_client, make_provider):
    """两个 adapter 都有 cook：LLM 工具定义里两个都在，调用各自路由到自己的 execute_url。"""
    write_persona("cang")
    provider = make_provider(turns=[
        {"text": "", "tool_calls": [
            {"name": "weather__cook", "arguments": {"dish": "面"}}]},
        {"text": "", "tool_calls": [
            {"name": "sims4__open_door", "arguments": {}}]},
        {"text": "都办好了。"},
    ])
    executor = FakeExecutor()
    client = make_app_client(provider=provider, executor=executor)
    _declare_two(client)

    res = client.post("/api/talk", json={"npc_id": "cang", "message": "做饭再开门",
                                         "adapter": ADAPTER_A})

    tool_names = [t["function"]["name"] for t in provider.stream_calls[0]["tools"]]
    assert tool_names == ["remember", "recall", "sims4__cook", "sims4__open_door",
                          "weather__cook", "weather__rain"]

    first, second = executor.calls
    assert first["url"] == CAPS_B["execute_url"]                     # weather 的动作走 weather
    assert first["payload"]["action"] == "cook"                      # 发给 adapter 的仍是裸动作名
    assert first["payload"]["adapter"] == ADAPTER_B
    assert second["url"] == CAPS_A["execute_url"]                    # sims4 的动作走 sims4
    assert second["payload"]["action"] == "open_door"
    assert second["payload"]["adapter"] == ADAPTER_A

    records = [f["action"] for f in frames(res) if f["type"] == "action"]
    assert [(r["name"], r["action"], r["adapter"], r["status"]) for r in records] == [
        ("weather__cook", "cook", ADAPTER_B, "done"),
        ("sims4__open_door", "open_door", ADAPTER_A, "done")]
    assert kinds(res)[-1] == "done" and text_of(res) == "都办好了。"


def test_talk_adapter_field_does_not_restrict_action_scope(tmp_store, write_persona,
                                                       make_app_client, make_provider):
    """请求里的 adapter 只用于心跳 / 事件过滤；动作范围始终是全部在线 adapter。"""
    write_persona("cang")
    provider = make_provider(turns=[{"text": "嗯。"}])
    client = make_app_client(provider=provider)
    _declare_two(client)

    client.post("/api/talk", json={"npc_id": "cang", "message": "在吗", "adapter": ADAPTER_A})

    names = [t["function"]["name"] for t in provider.stream_calls[0]["tools"]]
    assert "weather__rain" in names and "sims4__cook" in names


def test_talk_single_adapter_keeps_bare_names_and_payload_shape(tmp_store, write_persona,
                                                            make_app_client, make_provider):
    """向后兼容：只有一个 adapter 时工具名仍是裸名，发给 adapter 的 payload 字段不变。"""
    write_persona("cang")
    provider = make_provider(turns=[
        {"text": "", "tool_calls": [{"name": "cook", "arguments": {"dish": "面"}}]},
        {"text": "面好了。"},
    ])
    executor = FakeExecutor()
    client = make_app_client(provider=provider, executor=executor)
    client.post("/api/capabilities", json=CAPS_A)

    res = client.post("/api/talk", json={"npc_id": "cang", "message": "做饭", "adapter": ADAPTER_A})

    names = [t["function"]["name"] for t in provider.stream_calls[0]["tools"]]
    assert names == ["remember", "recall", "cook", "open_door"]
    payload = executor.calls[0]["payload"]
    assert {k: v for k, v in payload.items() if k != "call_id"} == {
        "npc_id": "cang", "action": "cook", "params": {"dish": "面"}, "adapter": ADAPTER_A}
    record = [f["action"] for f in frames(res) if f["type"] == "action"][0]
    assert record["name"] == "cook" and record["action"] == "cook" and record["adapter"] == ADAPTER_A


# ── 去重 / 销账按 adapter 隔离 ─────────────────────────────────

def test_dedupe_isolated_by_adapter_and_still_blocks_same_adapter(tmp_store, write_persona,
                                                          make_app_client, make_provider):
    """sims4 的 cook 在途：weather 的同名同参 cook 照常下发；sims4 的才被拦。"""
    write_persona("cang")
    provider = make_provider(turns=[
        {"text": "", "tool_calls": [
            {"name": "weather__cook", "arguments": {"dish": "面"}}]},
        {"text": "", "tool_calls": [
            {"name": "sims4__cook", "arguments": {"dish": "面"}}]},
        {"text": "天气那边在做了，sims4 这边不重复。"},
    ])
    executor = FakeExecutor()
    client = make_app_client(provider=provider, executor=executor)
    _declare_two(client)
    client.app.state.pending.register("c1", "cang", "cook", {"dish": "面"}, ADAPTER_A,
                                      state="running")          # 只有 sims4 的 cook 在途

    res = client.post("/api/talk", json={"npc_id": "cang", "message": "做饭"})

    assert len(executor.calls) == 1
    assert executor.calls[0]["payload"]["adapter"] == ADAPTER_B
    records = [f["action"] for f in frames(res) if f["type"] == "action"]
    assert [(r["name"], r["adapter"]) for r in records] == [("weather__cook", ADAPTER_B)]
    tool_msg = provider.stream_calls[-1]["messages"][-1]
    assert "没有重复下达" in tool_msg["content"]


def test_pending_find_in_flight_adapter_filter_unit():
    table = pending.PendingActions()
    table.register("a1", "cang", "cook", {"dish": "面"}, ADAPTER_A, state="running")

    assert table.find_in_flight("cang", "cook", {"dish": "面"}, adapter=ADAPTER_A)["call_id"] == "a1"
    assert table.find_in_flight("cang", "cook", {"dish": "面"}, adapter=ADAPTER_B) is None
    assert table.find_in_flight("cang", "cook", {"dish": "面"})["call_id"] == "a1"  # 不给 adapter 老口径
