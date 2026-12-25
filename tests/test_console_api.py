"""console_api.py 测试 —— 控制台（调试面）端点 + 静态挂载。"""
from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

import chatlog
import console_api
import memory
import server
from conftest import CAPS


# ── 静态挂载 ─────────────────────────────────────────────

def test_root_redirects_to_console(tmp_store, persona_dir, make_app_client):
    client = make_app_client()
    res = client.get("/", follow_redirects=False)
    assert res.status_code in (307, 308)
    assert res.headers["location"] == "/console/"


def test_console_assets_served(tmp_store, persona_dir, make_app_client):
    client = make_app_client()
    for path in ("/console/", "/console/index.html", "/console/app.js", "/console/base.js",
                 "/console/graph.js", "/console/model_page.js", "/console/pages/play.js",
                 "/console/styles.css"):
        res = client.get(path)
        assert res.status_code == 200, path
    assert "失控NPC" in client.get("/console/index.html").text


def test_persona_field_help_doc_stays_in_sync():
    """角色卡字段说明单一来源（console_api.PERSONA_FIELD_HELP）与用户文档字段表必须同步。"""
    doc = (Path(__file__).resolve().parents[1] / "docs" / "creator-guide.md").read_text("utf-8")
    section = doc.split("## 字段一览", 1)[1].split("\n## ", 1)[0]
    doc_fields = {}
    for line in section.splitlines():
        m = re.match(r"^\|\s*`([^`]+)`\s*\|\s*([^|]+?)\s*\|", line)
        if m:
            doc_fields[m.group(1)] = m.group(2)
    assert doc_fields == {key: cn for key, cn, _ in console_api.PERSONA_FIELD_HELP}


# ── 角色卡读写 ─────────────────────────────────────────────

def test_list_personas(tmp_store, write_persona, make_app_client):
    write_persona("cang")
    write_persona("ali", name="阿黎")
    client = make_app_client()

    items = client.get("/api/personas").json()["personas"]

    assert [i["id"] for i in items] == ["ali", "cang"]
    assert items[1]["name"] == "苍"


def test_list_personas_shows_profile_when_no_identity(tmp_store, write_persona, make_app_client):
    """只写 profile（自由人设）的卡：列表/关系网的简介取 profile 首行，不留空。"""
    write_persona("cang", identity="", personality="", speech_style="",
                  profile="你是钟表匠。\n说话爱用比喻。")
    client = make_app_client()

    item = client.get("/api/personas").json()["personas"][0]
    assert item["identity"] == "你是钟表匠。"

    node = client.get("/api/relationships").json()["nodes"][0]
    assert node["identity"] == "你是钟表匠。"


def test_list_personas_reports_broken_file(tmp_store, persona_dir, make_app_client):
    (persona_dir / "bad.json").write_text("{坏", encoding="utf-8")
    client = make_app_client()

    item = client.get("/api/personas").json()["personas"][0]
    assert item["id"] == "bad" and "error" in item


def test_underscore_template_is_not_an_npc(tmp_store, persona_dir, write_persona, make_app_client):
    """personas/_模板.json 是空白模板：不该出现在角色列表 / NPC 列表 / 关系网里。"""
    write_persona("cang")
    (persona_dir / "_模板.json").write_text(
        json.dumps({"name": "模板", "identity": "说明文字"}, ensure_ascii=False), encoding="utf-8")
    client = make_app_client()

    assert [i["id"] for i in client.get("/api/personas").json()["personas"]] == ["cang"]
    assert [n["npc_id"] for n in client.get("/api/npcs").json()["npcs"]] == ["cang"]
    assert [n["id"] for n in client.get("/api/relationships").json()["nodes"]] == ["cang"]


def test_underscore_persona_is_not_readable_or_writable(tmp_store, persona_dir,
                                                        make_app_client):
    """`_` 开头的文件是保留前缀：控制台读 / 写 / 删与按 NPC 定位的端点一律 400。"""
    (persona_dir / "_模板.json").write_text(
        json.dumps({"id": "my_npc", "name": "模板"}, ensure_ascii=False), encoding="utf-8")
    client = make_app_client()

    assert client.get("/api/personas/_模板").status_code == 400
    assert client.put("/api/personas/_隐藏", json={"name": "藏起来"}).status_code == 400
    assert not (persona_dir / "_隐藏.json").exists()
    assert client.delete("/api/personas/_模板").status_code == 400
    assert client.get("/api/npcs/_模板/memory").status_code == 400
    assert client.get("/api/npcs/_模板/chat").status_code == 400
    assert (persona_dir / "_模板.json").exists()


def test_get_persona_and_404(tmp_store, write_persona, make_app_client):
    write_persona("cang")
    client = make_app_client()

    assert client.get("/api/personas/cang").json()["persona"]["id"] == "cang"
    assert client.get("/api/personas/nobody").status_code == 404


def test_delete_persona_keeps_memory_and_chat(tmp_store, persona_dir, write_persona,
                                              make_app_client):
    """删卡只删 personas/{id}.json —— 记忆与聊天留在 store/（重建同名卡还能接着用）。"""
    write_persona("cang")
    memory.add_entry("cang", "玩家爱吃面", store_dir=tmp_store)
    chatlog.append_turn("cang", "在吗", "嗯。", store_dir=tmp_store)
    client = make_app_client()

    res = client.delete("/api/personas/cang")

    assert res.status_code == 200 and res.json()["ok"] is True
    assert not (persona_dir / "cang.json").exists()
    assert [i["id"] for i in client.get("/api/personas").json()["personas"]] == []
    assert len(memory.load_card("cang", store_dir=tmp_store)) == 1        # 记忆还在
    assert len(chatlog.load_turns("cang", store_dir=tmp_store)) == 2      # 聊天还在

    # 后端必须把"保留了什么"讲清楚（前端 confirm 用同一句话）
    kept = res.json()["kept"]
    assert "删卡不该连带删记忆" in kept["note"]
    assert kept["memory_entries"] == 1 and kept["chat_messages"] == 2
    assert kept["store_dir"]

    assert client.delete("/api/personas/cang").status_code == 404


def test_delete_persona_tolerates_broken_memory_card(tmp_store, persona_dir, write_persona,
                                                     make_app_client):
    """坏记忆卡不许拖挂删卡 —— 数字点不清就置空（前端显示 '?'），删除照常。"""
    write_persona("cang")
    (tmp_store / "cang_memory.json").write_text("{坏掉的卡", encoding="utf-8")
    client = make_app_client()

    res = client.delete("/api/personas/cang")

    assert res.status_code == 200 and res.json()["ok"] is True
    kept = res.json()["kept"]
    assert kept["memory_entries"] is None
    assert kept["chat_messages"] == 0


def test_delete_persona_rejects_template_and_traversal(tmp_store, persona_dir, write_persona,
                                                       make_app_client):
    write_persona("cang")
    (persona_dir / "_模板.json").write_text("{}", encoding="utf-8")
    client = make_app_client()

    assert client.delete("/api/personas/_模板").status_code == 400      # 模板/说明不许删
    # 路径穿越：要么被 id 正则挡掉(400)，要么路由压根不匹配(404) —— 关键是文件不能少
    assert client.delete("/api/personas/..%2F..%2Fserver.py").status_code in (400, 404)
    assert (persona_dir / "_模板.json").exists()
    assert (persona_dir / "cang.json").exists()


def test_console_rejects_traversal_npc_id(tmp_store, write_persona, make_app_client):
    """角色卡/记忆/聊天各入口的 npc_id 同一口径：穿越企图一律 400。"""
    write_persona("cang")
    client = make_app_client()
    evil = "..%5C..%5Cevil"

    assert client.get(f"/api/personas/{evil}").status_code == 400
    assert client.put(f"/api/personas/{evil}", json={"name": "x"}).status_code == 400
    assert client.get(f"/api/npcs/{evil}/memory").status_code == 400
    assert client.post(f"/api/npcs/{evil}/memory",
                       json={"content": "x"}).status_code == 400
    assert client.get(f"/api/npcs/{evil}/chat").status_code == 400


def test_put_persona_creates_and_updates(tmp_store, persona_dir, make_app_client):
    client = make_app_client()

    res = client.put("/api/personas/cang", json={"name": "苍", "identity": "老猎手"})
    assert res.status_code == 200
    saved = json.loads((persona_dir / "cang.json").read_text("utf-8"))
    assert saved["id"] == "cang" and saved["name"] == "苍"

    client.put("/api/personas/cang", json={"name": "苍二"})
    assert json.loads((persona_dir / "cang.json").read_text("utf-8"))["name"] == "苍二"


def test_put_persona_id_mismatch_400(tmp_store, persona_dir, make_app_client):
    client = make_app_client()
    res = client.put("/api/personas/cang", json={"id": "ali", "name": "x"})
    assert res.status_code == 400
    assert not (persona_dir / "cang.json").exists()


def test_put_persona_bad_body_400(tmp_store, persona_dir, make_app_client):
    client = make_app_client()
    assert client.put("/api/personas/cang", content=b"{bad",
                      headers={"Content-Type": "application/json"}).status_code == 400
    assert client.put("/api/personas/cang", json=["不是对象"]).status_code == 400


# ── 记忆卡 CRUD ──────────────────────────────────────────

def test_memory_list_decorates_age_only(tmp_store, write_persona, make_app_client):
    write_persona("cang")
    memory.add_entry("cang", "一条记下的话", importance=1, store_dir=tmp_store)
    client = make_app_client()

    data = client.get("/api/npcs/cang/memory").json()

    assert data["count"] == 1
    entry = data["entries"][0]
    assert "strength" not in entry and "exempt" not in entry
    assert entry["age_hours"] == pytest.approx(0.0, abs=0.1)
    assert set(data) == {"npc_id", "entries", "count"}   # 旧的阈值字段已删


def test_memory_add_update_delete(tmp_store, write_persona, make_app_client):
    write_persona("cang")
    client = make_app_client()

    added = client.post("/api/npcs/cang/memory",
                        json={"content": "玩家爱吃面", "importance": 7,
                              "category": "preference"})
    assert added.status_code == 200
    entry = added.json()["entry"]
    assert entry["importance"] == 7 and entry["category"] == "preference"

    updated = client.put(f"/api/npcs/cang/memory/{entry['id']}",
                         json={"content": "玩家最爱吃面", "importance": 9})
    assert updated.status_code == 200
    assert updated.json()["entry"]["content"] == "玩家最爱吃面"
    assert updated.json()["entry"]["importance"] == 9

    # pinned 已废弃：只给这个字段 → 无可用字段 → 400
    assert client.put(f"/api/npcs/cang/memory/{entry['id']}",
                      json={"pinned": True}).status_code == 400

    assert client.delete(f"/api/npcs/cang/memory/{entry['id']}").status_code == 200
    assert memory.load_card("cang", store_dir=tmp_store) == []


def test_memory_endpoint_validation(tmp_store, write_persona, make_app_client):
    write_persona("cang")
    client = make_app_client()

    assert client.post("/api/npcs/cang/memory", json={"content": "  "}).status_code == 400
    assert client.put("/api/npcs/cang/memory/不存在", json={"importance": 5}).status_code == 404
    assert client.delete("/api/npcs/cang/memory/不存在").status_code == 404


def test_memory_endpoint_rejects_action_category(tmp_store, write_persona, make_app_client):
    """硬闸：控制台记忆 add / update 拒绝 category == "action"（旧版动作结果卡）。"""
    write_persona("cang")
    client = make_app_client()
    entry = memory.add_entry("cang", "一条", store_dir=tmp_store)

    added = client.post("/api/npcs/cang/memory",
                        json={"content": "完成: 面煮好了", "category": "action"})
    assert added.status_code == 400
    updated = client.put(f"/api/npcs/cang/memory/{entry['id']}",
                         json={"category": "action"})
    assert updated.status_code == 400
    assert [e["category"] for e in memory.load_card("cang", store_dir=tmp_store)] == [
        "general"]                                        # 一条都没写进去 / 改掉


def test_memory_update_needs_a_field(tmp_store, write_persona, make_app_client):
    write_persona("cang")
    entry = memory.add_entry("cang", "一条", store_dir=tmp_store)
    client = make_app_client()

    res = client.put(f"/api/npcs/cang/memory/{entry['id']}", json={"unknown": 1})
    assert res.status_code == 400


def test_removed_cleanup_endpoint_is_404(tmp_store, write_persona, make_app_client):
    """已移除的手动清理端点不再匹配任何路由：POST 返回 404。"""
    write_persona("cang")
    client = make_app_client()
    gone = "pru" + "une"

    assert client.post(f"/api/npcs/cang/{gone}").status_code == 404


# ── 聊天记录 ─────────────────────────────────────────────

def test_chat_endpoint_paging_and_summary(tmp_store, write_persona, make_app_client):
    write_persona("cang")
    for i in range(5):
        chatlog.append_turn("cang", f"问{i}", f"答{i}", store_dir=tmp_store)
    chatlog._save_summary("cang", "此前聊过吃饭的事", 4, store_dir=tmp_store)
    client = make_app_client()

    data = client.get("/api/npcs/cang/chat?limit=2").json()

    assert data["total"] == 10
    assert [m["content"] for m in data["turns"]] == ["问4", "答4"]
    assert data["summary"]["summary"] == "此前聊过吃饭的事"
    assert data["summary"]["covered"] == 4
    assert data["estimated_tokens"] > 0
    assert data["summary_threshold"] == chatlog.summary_limit(store_dir=tmp_store)

    older = client.get("/api/npcs/cang/chat?limit=2&offset=2").json()
    assert [m["content"] for m in older["turns"]] == ["问3", "答3"]


def test_chat_endpoint_empty(tmp_store, write_persona, make_app_client):
    write_persona("cang")
    client = make_app_client()

    data = client.get("/api/npcs/cang/chat").json()
    assert data["total"] == 0 and data["turns"] == [] and data["summary"]["summary"] == ""


def test_chat_endpoint_returns_tool_records(tmp_store, write_persona, make_app_client):
    write_persona("cang")
    chatlog.append_turn("cang", "做饭", "好了。", store_dir=tmp_store, tools=[
        {"name": "cook", "kind": "action", "ok": True, "status": "done", "ms": 88.0}])
    client = make_app_client()

    turns = client.get("/api/npcs/cang/chat").json()["turns"]

    assert turns[0]["tools"] == []
    assert turns[1]["tools"][0]["name"] == "cook" and turns[1]["tools"][0]["ok"] is True


def test_chat_archive_list_view_restore_and_delete(tmp_store, write_persona, make_app_client):
    write_persona("cang")
    for i in range(3):
        chatlog.append_turn("cang", f"问{i}", f"答{i}", store_dir=tmp_store)
    chatlog._save_summary("cang", "旧摘要", 4, store_dir=tmp_store)
    client = make_app_client()

    res = client.post("/api/npcs/cang/chat/archive")
    assert res.status_code == 200
    archive_id = res.json()["archive"]["id"]
    assert res.json()["archive"]["messages"] == 6

    current = client.get("/api/npcs/cang/chat").json()
    assert current["total"] == 0 and current["summary"]["summary"] == ""

    listed = client.get("/api/npcs/cang/chat/archives").json()
    assert listed["count"] == 1 and listed["archives"][0]["id"] == archive_id

    view = client.get(f"/api/npcs/cang/chat/archives/{archive_id}?limit=2").json()
    assert view["total"] == 6
    assert [m["content"] for m in view["turns"]] == ["问2", "答2"]
    assert view["summary"]["summary"] == "旧摘要"

    chatlog.append_turn("cang", "新话", "新答", store_dir=tmp_store)
    restored = client.post(f"/api/npcs/cang/chat/archives/{archive_id}/restore")
    assert restored.status_code == 200
    assert restored.json()["restored"]["messages"] == 6
    current = client.get("/api/npcs/cang/chat").json()
    assert current["total"] == 6 and current["summary"]["summary"] == "旧摘要"

    deleted = client.delete("/api/npcs/cang/chat")
    assert deleted.status_code == 200
    assert deleted.json()["messages"] == 6 and deleted.json()["summary_removed"] is True
    assert client.get("/api/npcs/cang/chat").json()["total"] == 0
    assert client.delete("/api/npcs/cang/chat").status_code == 404
    assert client.post("/api/npcs/cang/chat/archive").status_code == 404
    # 归档本身还在（删除只清当前记录）
    assert client.get("/api/npcs/cang/chat/archives").json()["count"] == 1

    # 归档也可以单独永久删除
    removed = client.delete(f"/api/npcs/cang/chat/archives/{archive_id}")
    assert removed.status_code == 200 and removed.json()["ok"] is True
    assert client.get("/api/npcs/cang/chat/archives").json()["count"] == 0
    assert client.delete(f"/api/npcs/cang/chat/archives/{archive_id}").status_code == 404


def test_chat_archive_bad_id_and_missing(tmp_store, write_persona, make_app_client):
    write_persona("cang")
    client = make_app_client()

    assert client.get("/api/npcs/cang/chat/archives/missing").status_code == 404
    assert client.post("/api/npcs/cang/chat/archives/missing/restore").status_code == 404
    assert client.delete("/api/npcs/cang/chat/archives/missing").status_code == 404
    assert client.get("/api/npcs/cang/chat/archives/bad%20id").status_code == 400
    assert client.post("/api/npcs/cang/chat/archives/bad%20id/restore").status_code == 400
    assert client.delete("/api/npcs/cang/chat/archives/bad%20id").status_code == 400


def test_chat_play_channel_get_and_delete(tmp_store, write_persona, make_app_client):
    """channel=play 的查看 / 删除只动试对话记录，主聊天记录不受影响。"""
    write_persona("cang")
    chatlog.append_turn("cang", "主问", "主答", store_dir=tmp_store)
    chatlog.append_turn("cang", "试问", "试答", store_dir=tmp_store,
                        channel=chatlog.CHANNEL_PLAY)
    client = make_app_client()

    assert client.get("/api/npcs/cang/chat").json()["total"] == 2
    play = client.get("/api/npcs/cang/chat?channel=play").json()
    assert play["total"] == 2 and [m["content"] for m in play["turns"]] == ["试问", "试答"]

    assert client.get("/api/npcs/cang/chat?channel=evil").status_code == 400
    assert client.delete("/api/npcs/cang/chat?channel=evil").status_code == 400

    removed = client.delete("/api/npcs/cang/chat?channel=play")
    assert removed.status_code == 200
    assert removed.json()["messages"] == 2 and removed.json()["channel"] == "play"
    assert client.get("/api/npcs/cang/chat?channel=play").json()["total"] == 0
    assert client.delete("/api/npcs/cang/chat?channel=play").status_code == 404
    # 主聊天记录还在
    assert client.get("/api/npcs/cang/chat").json()["total"] == 2


# ── 关系网（persona 的 relations 字段驱动）────────────────

def test_relationships_empty_is_honest(tmp_store, write_persona, make_app_client):
    """没人填 relations → source="none" + 空 edges，并给出怎么加，绝不编造。"""
    write_persona("cang")
    write_persona("ali", name="阿黎")
    client = make_app_client()

    data = client.get("/api/relationships").json()

    assert data["source"] == "none"
    assert data["edges"] == []
    assert [n["id"] for n in data["nodes"]] == ["ali", "cang"]
    assert data["note"]


def test_relationships_from_persona_field(tmp_store, write_persona, make_app_client):
    write_persona("cang", relations=[
        {"who": "ali", "how": "师徒", "weight": 0.8, "since": "入冬前"},
        {"who": "玩家", "how": "信任"},
    ])
    write_persona("ali", name="阿黎")
    client = make_app_client()

    data = client.get("/api/relationships").json()

    assert data["source"] == "persona"
    assert len(data["edges"]) == 2
    first = data["edges"][0]
    assert (first["source"], first["target"], first["type"]) == ("cang", "ali", "师徒")
    assert first["weight"] == 0.8
    assert first["metadata"] == {"since": "入冬前"}
    assert data["note"] == ""


def test_relationships_synthesizes_unknown_endpoints(tmp_store, write_persona, make_app_client):
    """边里出现但不在角色卡里的对象 → 补合成节点（类型不假设）。"""
    write_persona("cang", relations=[{"who": "玩家", "how": "信任"}])
    client = make_app_client()

    nodes = {n["id"]: n for n in client.get("/api/relationships").json()["nodes"]}

    assert nodes["玩家"]["type"] == "custom"
    assert nodes["玩家"]["synthetic"] is True
    assert nodes["cang"]["type"] == "npc" and "synthetic" not in nodes["cang"]


def test_relationships_accepts_aliases_and_skips_junk(tmp_store, write_persona,
                                                      make_app_client):
    """target / type / score 是 who / how / weight 的别名；坏条目静默跳过。"""
    write_persona("cang", relations=[
        {"target": "ali", "type": "同族", "score": 3},
        {"who": "   "},          # 空目标 → 跳过
        "不是对象",                # 非对象 → 跳过
        {"how": "没有目标"},        # 缺 who/target → 跳过
    ])
    client = make_app_client()

    data = client.get("/api/relationships").json()

    assert len(data["edges"]) == 1
    assert (data["edges"][0]["target"], data["edges"][0]["type"]) == ("ali", "同族")
    assert data["edges"][0]["weight"] == 3


def test_relationships_reports_broken_persona(tmp_store, persona_dir, write_persona,
                                              make_app_client):
    write_persona("cang")
    (persona_dir / "bad.json").write_text("{坏", encoding="utf-8")
    client = make_app_client()

    nodes = {n["id"]: n for n in client.get("/api/relationships").json()["nodes"]}

    assert "error" in nodes["bad"]
    assert nodes["cang"]["name"] == "苍"


def test_relationships_ignores_non_list_relations(tmp_store, write_persona, make_app_client):
    write_persona("cang", relations={"who": "ali"})
    client = make_app_client()

    data = client.get("/api/relationships").json()
    assert data["source"] == "none" and data["edges"] == []


# ── 关系网按游戏分组 ──────────────────────────────────────

def test_relationships_group_by_game_field(tmp_store, write_persona, make_app_client):
    """game 字段决定分组：不传 game 仍是全部；传 game 只看该游戏，不跨游戏连线。"""
    write_persona("cang", name="贝拉", game="模拟人生4", relations=[
        {"who": "玩家", "how": "朋友"},
        {"who": "lydia", "how": "异世界熟人"},      # 跨游戏边 → 分组视图里应被丢掉
    ])
    write_persona("lydia", name="莱迪亚", game="上古卷轴5天际", relations=[
        {"who": "玩家", "how": "追随者"},
    ])
    write_persona("nobody")                          # 没填 game → 未分组
    client = make_app_client()

    all_data = client.get("/api/relationships").json()
    assert all_data["game"] == ""
    assert all_data["games"] == [
        {"key": "上古卷轴5天际", "label": "上古卷轴5天际", "count": 1},
        {"key": "模拟人生4", "label": "模拟人生4", "count": 1},
        {"key": console_api.UNGROUPED_GAME_KEY, "label": "未分组", "count": 1},
    ]
    assert {n["id"] for n in all_data["nodes"]} == {"cang", "lydia", "nobody", "玩家"}
    assert len(all_data["edges"]) == 3

    sims = client.get("/api/relationships", params={"game": "模拟人生4"}).json()
    assert sims["game"] == "模拟人生4"
    assert {n["id"] for n in sims["nodes"]} == {"cang", "玩家"}
    assert [(e["source"], e["target"]) for e in sims["edges"]] == [("cang", "玩家")]

    skyrim = client.get("/api/relationships", params={"game": "上古卷轴5天际"}).json()
    assert {n["id"] for n in skyrim["nodes"]} == {"lydia", "玩家"}
    assert [(e["source"], e["target"]) for e in skyrim["edges"]] == [("lydia", "玩家")]

    ungrouped = client.get("/api/relationships",
                           params={"game": console_api.UNGROUPED_GAME_KEY}).json()
    assert [n["id"] for n in ungrouped["nodes"]] == ["nobody"]
    assert ungrouped["edges"] == [] and ungrouped["source"] == "none"

    # 不存在的游戏 → 空图，不编造
    ghost = client.get("/api/relationships", params={"game": "不存在的游戏"}).json()
    assert ghost["nodes"] == [] and ghost["edges"] == []


def test_relationships_game_field_type_tolerance(tmp_store, write_persona, make_app_client):
    """game 写成非字符串 / 空白 → 当作没填，归入未分组（读取容忍）。"""
    write_persona("cang", game=123)
    write_persona("ali", game="   ")
    client = make_app_client()

    games = client.get("/api/relationships").json()["games"]
    assert games == [{"key": console_api.UNGROUPED_GAME_KEY, "label": "未分组", "count": 2}]


# ── 头像（关系网节点）────────────────────────────────────

def _png_data_uri(extra: bytes = b"\x89PNG\r\n\x1a\n") -> str:
    import base64
    return "data:image/png;base64," + base64.b64encode(extra).decode("ascii")


def test_avatar_upload_then_served_and_listed(tmp_store, write_persona, make_app_client):
    write_persona("cang")
    client = make_app_client()

    res = client.post("/api/npcs/cang/avatar", json={"image": _png_data_uri(b"\x89PNG\r\n\x1a\n" + b"a" * 40)})

    assert res.status_code == 200
    body = res.json()
    assert body["bytes"] == 48
    assert body["avatar"].startswith("/avatars/cang.png?v=")

    # 静态挂载能取到（浏览器就是靠它显示）
    served = client.get(body["avatar"])
    assert served.status_code == 200
    assert served.content[:4] == b"\x89PNG"

    # relationships 里带上头像
    node = {n["id"]: n for n in client.get("/api/relationships").json()["nodes"]}["cang"]
    assert node["avatar"] == body["avatar"]


def test_avatar_replaces_previous_extension(tmp_store, write_persona, avatar_dir, make_app_client):
    write_persona("cang")
    client = make_app_client()

    client.post("/api/npcs/cang/avatar", json={"image": _png_data_uri()})
    assert (avatar_dir / "cang.png").exists()

    import base64
    jpg = "data:image/jpeg;base64," + base64.b64encode(b"\xff\xd8\xff\xe0" + b"b" * 20).decode("ascii")
    res = client.post("/api/npcs/cang/avatar", json={"image": jpg})

    assert res.json()["avatar"].startswith("/avatars/cang.jpg?v=")
    assert sorted(p.name for p in avatar_dir.iterdir()) == ["cang.jpg"]   # 旧 png 已清掉


def test_avatar_rejects_bad_payload(tmp_store, write_persona, make_app_client):
    write_persona("cang")
    client = make_app_client()

    assert client.post("/api/npcs/cang/avatar", json={}).status_code == 400
    assert client.post("/api/npcs/cang/avatar", json={"image": 123}).status_code == 400
    assert client.post("/api/npcs/cang/avatar",
                       json={"image": "https://example.com/a.png"}).status_code == 400
    assert client.post("/api/npcs/cang/avatar",
                       json={"image": "data:image/png;base64,!!!不是base64"}).status_code == 400
    assert client.post("/api/npcs/cang/avatar",
                       json={"image": "data:image/png;base64,"}).status_code == 400
    assert client.post("/api/npcs/cang/avatar",
                       json={"image": "data:text/plain;base64," + "YQ=="}).status_code == 400


def test_avatar_rejects_oversize(tmp_store, write_persona, make_app_client):
    import base64
    write_persona("cang")
    client = make_app_client()

    big = "data:image/png;base64," + base64.b64encode(b"x" * (2 * 1024 * 1024 + 1)).decode("ascii")
    res = client.post("/api/npcs/cang/avatar", json={"image": big})

    assert res.status_code == 400
    assert "太大" in res.json()["detail"]


def test_avatar_rejects_traversal_id(tmp_store, write_persona, avatar_dir, make_app_client):
    write_persona("cang")
    client = make_app_client()

    assert client.post("/api/npcs/%2E%2E/avatar", json={"image": _png_data_uri()}).status_code == 400
    assert not avatar_dir.exists() or not list(avatar_dir.iterdir())


def test_avatar_delete(tmp_store, write_persona, avatar_dir, make_app_client):
    write_persona("cang")
    client = make_app_client()

    assert client.delete("/api/npcs/cang/avatar").status_code == 404      # 还没有

    client.post("/api/npcs/cang/avatar", json={"image": _png_data_uri()})
    res = client.delete("/api/npcs/cang/avatar")

    assert res.status_code == 200 and res.json()["removed"] == 1
    assert list(avatar_dir.iterdir()) == []
    node = {n["id"]: n for n in client.get("/api/relationships").json()["nodes"]}["cang"]
    assert node["avatar"] is None


def test_avatar_on_synthetic_node(tmp_store, write_persona, make_app_client):
    """合成节点（不在 personas 里，如"玩家"）也能挂头像。"""
    write_persona("cang", relations=[{"who": "玩家", "how": "信任"}])
    client = make_app_client()

    res = client.post("/api/npcs/玩家/avatar", json={"image": _png_data_uri()})

    assert res.status_code == 200
    nodes = {n["id"]: n for n in client.get("/api/relationships").json()["nodes"]}
    assert nodes["玩家"]["synthetic"] is True and nodes["玩家"]["avatar"] == res.json()["avatar"]


def test_relationships_avatar_null_without_file(tmp_store, write_persona, make_app_client):
    write_persona("cang")
    client = make_app_client()

    nodes = {n["id"]: n for n in client.get("/api/relationships").json()["nodes"]}
    assert nodes["cang"]["avatar"] is None


# ── 能力清单只读视图 ─────────────────────────────────────

def test_get_capabilities_view(tmp_store, write_persona, make_app_client):
    write_persona("cang")
    client = make_app_client()
    client.post("/api/capabilities", json=CAPS)

    data = client.get("/api/capabilities").json()

    assert data["adapters"]["mygame"]["online"] is True
    assert data["adapters"]["mygame"]["actions"][0]["name"] == "cook"
    assert data["heartbeat_timeout_s"] == 60.0


def test_get_capabilities_empty(tmp_store, write_persona, make_app_client):
    client = make_app_client()
    assert client.get("/api/capabilities").json()["adapters"] == {}


# ── 与游戏面互不干扰 ─────────────────────────────────────

def test_console_router_does_not_shadow_game_endpoints(tmp_store, write_persona,
                                                       make_app_client, make_provider):
    """调试面新增端点不影响协议四端点（adapter 契约不变）。"""
    write_persona("cang")
    client = make_app_client(provider=make_provider(turns=[{"text": "嗯。"}]))

    assert client.post("/api/capabilities", json=CAPS).status_code == 200
    assert client.post("/api/action_result",
                       json={"npc_id": "cang", "action": "cook", "ok": True,
                             "call_id": "call-1"}).status_code == 200
    assert client.post("/api/talk",
                       json={"npc_id": "cang", "message": "在吗"}).status_code == 200
    assert client.get("/api/state").status_code == 200
    assert client.get("/api/npcs").status_code == 200
    assert server.CONSOLE_DIR.is_dir()


# ── 事件循环不被控制台端点占住（文件 IO 走线程池）─────────

def test_console_read_endpoint_does_not_block_event_loop(tmp_store, paths, write_persona,
                                                         avatar_dir, make_client, monkeypatch):
    """控制台只读端点跑在线程池里（FastAPI 对**同步 def** 端点自动如此）。

    回归：这些端点以前是 async def + 直接同步读文件 —— 记忆卡变大后，用户在控制台
    点开一次「记忆卡」就能把正在进行的对话卡住。给这类端点加回 async 就会重新踩坑。
    """
    import asyncio
    import time

    import httpx

    write_persona("cang")
    memory.add_entry("cang", "一条记忆", store_dir=tmp_store)

    real_load_card = memory.load_card

    def slow_load_card(npc_id: str, store_dir=None):
        time.sleep(0.4)                       # 模拟记忆卡变大后的读盘耗时
        return real_load_card(npc_id, store_dir=store_dir)

    monkeypatch.setattr(memory, "load_card", slow_load_card)

    app = server.create_app(llm_client=make_client(), paths=paths)

    async def main() -> float:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as ac:
            started = time.perf_counter()
            reading = asyncio.create_task(ac.get("/api/npcs/cang/memory"))
            await asyncio.sleep(0.1)          # 循环若被读盘占住，这一觉会被一起拖长
            drift = time.perf_counter() - started - 0.1
            assert (await reading).status_code == 200
        return drift

    drift = asyncio.run(main())

    assert drift < 0.2, f"控制台端点把事件循环占住了 {drift:.2f}s"
