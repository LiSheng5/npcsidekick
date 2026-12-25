"""T3 —— 角色卡元字段（schema_version / summary / author / license / rating / tags / requires）
与记忆条目可选字段 origin 的读写口径、只读约束与提示词隔离。
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

import console_api
import memory
import tools
from core import personas
from core.paths import valid_npc_id
from core.schema import ToolResultStatus


META = {
    "schema_version": 1,
    "summary": "部落里话不多的老猎手",
    "author": "老周",
    "license": "CC-BY-4.0",
    "rating": "全年龄",
    "tags": ["奇幻", "村落"],
    "requires": {"adapter": "sims4", "protocol": ">=1.0"},
}
BASE_CARD = {
    "id": "cang",
    "name": "苍",
    "identity": "部落的老猎手",
    "personality": "寡言直接",
    "speech_style": "短句，不废话",
    "voice_samples": ["嗯。"],
    "taboos": ["不撒谎"],
}


# ── 角色卡元字段：原样读写 / 读取容忍 ──────────────────────

def test_persona_meta_fields_roundtrip_via_console(tmp_store, persona_dir, make_app_client):
    """整份覆盖写：元字段跟其它字段一起原样存盘、原样读回。"""
    client = make_app_client()

    res = client.put("/api/personas/cang", json={**BASE_CARD, **META})
    assert res.status_code == 200

    on_disk = json.loads((persona_dir / "cang.json").read_text("utf-8"))
    assert {k: on_disk[k] for k in META} == META
    fetched = client.get("/api/personas/cang").json()["persona"]
    assert {k: fetched[k] for k in META} == META

    # 再次保存（整份覆盖）也不丢
    client.put("/api/personas/cang", json={**fetched, "name": "苍二"})
    again = client.get("/api/personas/cang").json()["persona"]
    assert again["name"] == "苍二"
    assert {k: again[k] for k in META} == META


def test_read_persona_tolerates_meta_fields(tmp_store, persona_dir):
    path = persona_dir / "cang.json"
    path.write_text(json.dumps({**BASE_CARD, **META}, ensure_ascii=False), encoding="utf-8")

    data = personas.read_persona(path)

    assert {k: data[k] for k in META} == META


def test_meta_fields_do_not_enter_system_prompt():
    """元字段不进提示词：加不加它们，编出来的系统提示词逐字节一致（两条路线都测）。"""
    structured = {**BASE_CARD}
    assert (personas.build_system_prompt({**structured, **META})
            == personas.build_system_prompt(structured))
    for value in ("老周", "CC-BY-4.0", "全年龄", "奇幻", "sims4"):
        assert value not in personas.build_system_prompt({**structured, **META})

    free = {"id": "cang", "name": "苍", "profile": "你是部落的老猎手，话少。"}
    prompt = personas.build_system_prompt({**free, **META})
    assert prompt == personas.build_system_prompt(free)
    assert "老周" not in prompt and "CC-BY-4.0" not in prompt


def test_meta_fields_not_added_to_console_field_help():
    """元字段不进 PERSONA_FIELD_HELP（那是用户字段表，与文档同步测试绑定）。"""
    keys = {key for key, _, _ in console_api.PERSONA_FIELD_HELP}
    assert keys.isdisjoint(META)


def test_npc_id_rule_unchanged():
    """运行时的 npc_id 规则不动：元字段里的 author/id 命名空间只写进规范。"""
    assert valid_npc_id("cang")
    assert valid_npc_id("张三")
    assert not valid_npc_id("../evil")


def test_summary_meta_field_in_schema_and_panel():
    """summary 是可选字符串元字段：schema 收录、只读面板与空态提示列出、不进字段帮助表、不进提示词。"""
    root = Path(__file__).resolve().parents[1]
    schema = json.loads((root / "spec" / "schemas" / "persona-card.json").read_text("utf-8"))
    assert schema["properties"]["summary"]["type"] == "string"
    assert "summary" not in schema["required"]

    card = {**BASE_CARD, "summary": "一句话简介"}
    assert personas.build_system_prompt(card) == personas.build_system_prompt(BASE_CARD)

    js = (root / "web" / "console" / "pages" / "personas.js").read_text("utf-8")
    meta_line = next(line for line in js.splitlines() if line.startswith("const PERSONA_META_KEYS"))
    assert "'summary'" in meta_line
    assert "schema_version / summary / author" in js
    help_keys = {key for key, _, _ in console_api.PERSONA_FIELD_HELP}
    assert "summary" not in help_keys


def test_console_meta_panel_is_readonly():
    """控制台只读展示面板存在；元字段只展示，不提供写入控件。"""
    js = (Path(__file__).resolve().parents[1] / "web" / "console" / "pages" / "personas.js").read_text("utf-8")
    for key in META:
        assert key in js
    assert "元数据（只读）" in js
    assert "personaMetaPanel" in js
    # 面板本身不发起任何写请求（写仍走既有的 PUT /api/personas/{id}）
    panel = js.split("function personaMetaPanel()", 1)[1].split("\n}\n", 1)[0]
    assert "api(" not in panel and "method" not in panel


# ── 记忆条目 origin：缺省不写键 / remember 标 player / 只读 ──

def test_add_entry_default_omits_origin(tmp_store):
    entry = memory.add_entry("cang", "玩家爱吃面", store_dir=tmp_store)

    assert "origin" not in entry
    assert "origin" not in memory.load_card("cang", store_dir=tmp_store)[0]


def test_add_entry_origin_roundtrip_and_validation(tmp_store):
    entry = memory.add_entry("cang", "种子记忆", store_dir=tmp_store, origin="seed")

    assert entry["origin"] == "seed"
    assert memory.load_card("cang", store_dir=tmp_store)[0]["origin"] == "seed"

    with pytest.raises(ValueError):
        memory.add_entry("cang", "乱标来源", store_dir=tmp_store, origin="随便")


def test_unknown_origin_on_hand_edited_card_is_tolerated(tmp_store):
    """手改的卡里 origin 取值不在枚举内也照常能读（读卡保留未知字段）。"""
    memory.card_path("cang", store_dir=tmp_store).write_text(json.dumps([
        {"id": "a" * 32, "content": "手改条目", "importance": 5,
         "category": "general", "created_at": 1.0, "origin": "手工"},
    ], ensure_ascii=False), encoding="utf-8")

    entries = memory.load_card("cang", store_dir=tmp_store)
    assert entries[0]["origin"] == "手工"


def test_remember_tool_marks_origin_player(tmp_store):
    res = tools.run_tool("remember", {"content": "玩家爱吃面", "importance": 7},
                         "cang", store_dir=tmp_store)

    assert res.status == ToolResultStatus.SUCCESS
    entries = memory.load_card("cang", store_dir=tmp_store)
    assert len(entries) == 1 and entries[0]["origin"] == "player"


def test_remember_replaces_keeps_existing_origin(tmp_store):
    """replaces 更新旧条目不动它的 origin（origin 只读，不是每次 remember 都重写）。"""
    seed = memory.add_entry("cang", "玩家爱吃面", store_dir=tmp_store, origin="seed")

    res = tools.run_tool("remember", {"content": "玩家爱喝汤",
                                      "replaces": seed["id"][:6]}, "cang",
                         store_dir=tmp_store)

    assert res.status == ToolResultStatus.SUCCESS
    entries = memory.load_card("cang", store_dir=tmp_store)
    assert len(entries) == 1
    assert entries[0]["content"] == "玩家爱喝汤" and entries[0]["origin"] == "seed"


def test_update_entry_cannot_change_origin(tmp_store):
    entry = memory.update_entry(
        "cang", memory.add_entry("cang", "原样", store_dir=tmp_store, origin="seed")["id"],
        store_dir=tmp_store, content="改了内容", origin="player")

    assert entry["content"] == "改了内容"
    assert entry["origin"] == "seed"


def test_console_add_memory_leaves_origin_empty(tmp_store, write_persona, make_app_client):
    """控制台手工新增的条目：没有 origin 键（不是 player，也不是空串）。"""
    write_persona("cang")
    client = make_app_client()

    res = client.post("/api/npcs/cang/memory", json={"content": "玩家爱吃面"})

    assert res.status_code == 200
    assert "origin" not in res.json()["entry"]
    assert "origin" not in memory.load_card("cang", store_dir=tmp_store)[0]


def test_console_update_memory_cannot_change_origin(tmp_store, write_persona, make_app_client):
    write_persona("cang")
    entry = memory.add_entry("cang", "玩家爱吃面", store_dir=tmp_store, origin="seed")
    client = make_app_client()

    # 只给 origin → 没有可改字段 → 400（origin 不在 _EDITABLE_FIELDS）
    assert client.put(f"/api/npcs/cang/memory/{entry['id']}",
                      json={"origin": "player"}).status_code == 400

    # 带着可改字段一起给 → 只改可改字段，origin 原样不动
    res = client.put(f"/api/npcs/cang/memory/{entry['id']}",
                     json={"content": "改了内容", "origin": "player"})
    assert res.status_code == 200
    assert res.json()["entry"]["content"] == "改了内容"
    assert res.json()["entry"]["origin"] == "seed"


def test_console_memory_page_displays_origin_readonly():
    js = (Path(__file__).resolve().parents[1] / "web" / "console" / "pages" / "memory.js").read_text("utf-8")
    assert "entry.origin" in js
    assert "只读" in js
