"""T4 —— spec/ 规范文件与 JSON Schema：examples 校验、schema 与服务端判定对齐、openapi 快照。

对齐口径（见 spec/README.md）：在**精选用例矩阵**上要求 schema 判定与服务端 HTTP 判定一致，
不宣称语义等价。JSON Schema 表达不了的服务端规则（detail 序列化字节上限、witnesses 去重）
单独断言。
"""
from __future__ import annotations

import json
import sqlite3
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List, Tuple

import pytest
from jsonschema import Draft202012Validator

import events

ROOT = Path(__file__).resolve().parents[1]
SCHEMA_DIR = ROOT / "spec" / "schemas"
EXAMPLE_DIR = ROOT / "spec" / "examples"

SCHEMA_NAMES = (
    "capabilities.request",
    "execute.request",
    "execute.response",
    "events.request",
    "sse.delta",
    "sse.action",
    "sse.audio",
    "sse.done",
    "persona-card",
    "memory-entry",
    "memory-seed",
)


def _load(path: Path) -> Any:
    return json.loads(path.read_text("utf-8"))


def _validator(name: str) -> Draft202012Validator:
    schema = _load(SCHEMA_DIR / f"{name}.json")
    Draft202012Validator.check_schema(schema)       # 先确认它自己是合法 schema
    return Draft202012Validator(schema)


# ── 文件齐全 + examples 校验 ──────────────────────────────

def test_all_schemas_declared_and_valid():
    on_disk = {p.stem for p in SCHEMA_DIR.glob("*.json")}
    assert set(SCHEMA_NAMES) <= on_disk
    for name in SCHEMA_NAMES:
        _validator(name)                             # check_schema 不抛即合法


@pytest.mark.parametrize("name", SCHEMA_NAMES)
def test_examples_valid_passes_and_invalid_fails(name):
    validator = _validator(name)

    valid = EXAMPLE_DIR / f"{name}.valid.json"
    invalid = EXAMPLE_DIR / f"{name}.invalid.json"
    assert valid.exists() and invalid.exists(), f"缺少 {name} 的 examples"

    assert validator.is_valid(_load(valid)), f"{valid.name} 应通过 {name}"
    assert not validator.is_valid(_load(invalid)), f"{invalid.name} 应被 {name} 拒绝"


# ── capabilities.request：schema 判定 == 服务端判定 ────────

CAPS_POSITIVE: List[Tuple[str, Dict[str, Any]]] = [
    ("minimal", {"mod": "m", "actions": [{"name": "cook", "description": "做饭"}]}),
    ("params_null", {"mod": "m", "actions": [
        {"name": "cook", "description": "做饭", "params": None}]}),
    ("param_object_full", {"mod": "m", "actions": [
        {"name": "give", "description": "给钱", "params": {"amount": {
            "type": "integer", "description": "金额", "minimum": 1, "maximum": 99,
            "optional": True}}}]}),
    ("param_type_uppercase", {"mod": "m", "actions": [
        {"name": "give", "description": "给钱", "params": {"amount": {"type": "STRING"}}}]}),
    ("param_type_null", {"mod": "m", "actions": [
        {"name": "give", "description": "给钱", "params": {"amount": {"type": None}}}]}),
    ("param_bounds_null", {"mod": "m", "actions": [
        {"name": "give", "description": "给钱", "params": {"amount": {
            "type": "integer", "minimum": None, "maximum": None}}}]}),
    ("param_optional_null", {"mod": "m", "actions": [
        {"name": "give", "description": "给钱", "params": {"amount": {
            "type": "string", "optional": None}}}]}),
    ("param_unknown_key", {"mod": "m", "actions": [
        {"name": "give", "description": "给钱", "params": {"amount": {
            "type": "string", "x-custom": True}}}]}),
    ("action_unknown_field", {"mod": "m", "actions": [
        {"name": "cook", "description": "做饭", "extra": 1}]}),        # K5：服务端忽略但放行
    ("execute_url_http", {"mod": "m", "execute_url": "http://127.0.0.1:8766/execute",
                          "actions": [{"name": "cook", "description": "做饭"}]}),
    ("execute_url_empty", {"mod": "m", "execute_url": "",
                           "actions": [{"name": "cook", "description": "做饭"}]}),
    ("protocol_incompatible_still_200", {"mod": "m", "protocol_version": "2.0",
                                         "actions": [{"name": "cook", "description": "做饭"}]}),
    ("protocol_unparseable_still_200", {"mod": "m", "protocol_version": {"v": 1},
                                        "actions": [{"name": "cook", "description": "做饭"}]}),
]

CAPS_NEGATIVE: List[Tuple[str, Dict[str, Any]]] = [
    ("missing_mod", {"actions": [{"name": "cook", "description": "做饭"}]}),
    ("blank_mod", {"mod": "   ", "actions": [{"name": "cook", "description": "做饭"}]}),
    ("missing_actions", {"mod": "m"}),
    ("actions_empty", {"mod": "m", "actions": []}),
    ("actions_not_array", {"mod": "m", "actions": "cook"}),
    ("action_not_object", {"mod": "m", "actions": ["cook"]}),
    ("action_missing_name", {"mod": "m", "actions": [{"description": "做饭"}]}),
    ("action_blank_name", {"mod": "m", "actions": [{"name": "  ", "description": "做饭"}]}),
    ("action_missing_description", {"mod": "m", "actions": [{"name": "cook"}]}),
    ("action_blank_description", {"mod": "m", "actions": [
        {"name": "cook", "description": "  "}]}),
    ("action_description_number", {"mod": "m", "actions": [
        {"name": "cook", "description": 5}]}),
    ("action_description_null", {"mod": "m", "actions": [
        {"name": "cook", "description": None}]}),
    ("action_desc_alias_only", {"mod": "m", "actions": [
        {"name": "cook", "desc": "做饭"}]}),
    ("action_desc_alias_with_description", {"mod": "m", "actions": [
        {"name": "cook", "desc": "旧", "description": "新"}]}),
    ("params_not_object", {"mod": "m", "actions": [
        {"name": "cook", "description": "做饭", "params": "x"}]}),
    ("param_spec_string_legacy", {"mod": "m", "actions": [
        {"name": "cook", "description": "做饭", "params": {"dish": "菜名"}}]}),
    ("param_spec_number", {"mod": "m", "actions": [
        {"name": "cook", "description": "做饭", "params": {"dish": 123}}]}),
    ("param_spec_null", {"mod": "m", "actions": [
        {"name": "cook", "description": "做饭", "params": {"dish": None}}]}),
    ("param_type_invalid", {"mod": "m", "actions": [
        {"name": "give", "description": "给钱", "params": {"amount": {"type": "money"}}}]}),
    ("param_enum_not_array", {"mod": "m", "actions": [
        {"name": "give", "description": "给钱", "params": {"amount": {"enum": "a"}}}]}),
    ("param_desc_alias_only", {"mod": "m", "actions": [
        {"name": "give", "description": "给钱", "params": {"amount": {"desc": "金额"}}}]}),
    ("param_desc_alias_with_description", {"mod": "m", "actions": [
        {"name": "give", "description": "给钱", "params": {"amount": {
            "desc": "旧", "description": "新"}}}]}),
    ("param_description_number", {"mod": "m", "actions": [
        {"name": "give", "description": "给钱", "params": {"amount": {"description": 5}}}]}),
    ("param_minimum_string", {"mod": "m", "actions": [
        {"name": "give", "description": "给钱", "params": {"amount": {"minimum": "1"}}}]}),
    ("param_minimum_bool", {"mod": "m", "actions": [
        {"name": "give", "description": "给钱", "params": {"amount": {"minimum": True}}}]}),
    ("param_optional_string", {"mod": "m", "actions": [
        {"name": "give", "description": "给钱", "params": {"amount": {"optional": "yes"}}}]}),
    ("execute_url_file_scheme", {"mod": "m", "execute_url": "file:///etc/passwd",
                                 "actions": [{"name": "cook", "description": "做饭"}]}),
    ("execute_url_no_host", {"mod": "m", "execute_url": "http://",
                             "actions": [{"name": "cook", "description": "做饭"}]}),
    ("execute_url_number", {"mod": "m", "execute_url": 5,
                            "actions": [{"name": "cook", "description": "做饭"}]}),
]


@pytest.mark.parametrize("case", CAPS_POSITIVE + CAPS_NEGATIVE,
                         ids=[c[0] for c in CAPS_POSITIVE + CAPS_NEGATIVE])
def test_capabilities_schema_matches_server(tmp_store, write_persona, make_app_client, case):
    name, payload = case
    expected_ok = any(name == c[0] for c in CAPS_POSITIVE)
    validator = _validator("capabilities.request")
    client = make_app_client()

    schema_ok = validator.is_valid(payload)
    res = client.post("/api/capabilities", json=payload)
    server_ok = res.status_code == 200

    assert schema_ok == expected_ok, f"{name}: schema 判定 {schema_ok} != 预期 {expected_ok}"
    assert server_ok == expected_ok, f"{name}: 服务端回 {res.status_code}：{res.text[:200]}"


# ── events.request：schema 判定 == 服务端判定 ──────────────

def _ev(*items: Dict[str, Any], **top: Any) -> Dict[str, Any]:
    return {**top, "events": list(items)}


_EVT = {"kind": "to_npc", "npc_id": "cang", "type": "hug", "summary": "玩家给了你一个拥抱"}
_BY = {"kind": "by_player", "type": "visit", "summary": "有人来过"}

EVENTS_POSITIVE: List[Tuple[str, Dict[str, Any]]] = [
    ("to_npc_minimal", _ev(dict(_EVT))),
    ("to_npc_null_defaults", _ev({**_EVT, "severity": None, "label": None,
                                  "visibility": None, "game_time": None,
                                  "merge_key": None, "location": None, "detail": None})),
    ("by_player_minimal", _ev(dict(_BY))),
    ("by_player_witnesses", _ev({**_BY, "witnesses": ["cang"], "visibility": "public"})),
    ("by_player_witnesses_null", _ev({**_BY, "witnesses": None})),
    ("both_kinds_one_batch", _ev(
        dict(_EVT),
        {**_BY, "mod": "sims4", "save_id": "default", "location": "厨房", "witnesses": ["cang"]},
        mod="sims4", save_id="default")),
    ("severity_zero", _ev({**_EVT, "severity": 0})),
    ("severity_nine", _ev({**_EVT, "severity": 9})),
    ("label_8_chars", _ev({**_EVT, "label": "一二三四五六七八"})),
    ("type_chinese", _ev({**_EVT, "type": "拥抱玩家"})),
    ("npc_id_chinese", _ev({**_EVT, "npc_id": "苍"})),
    ("type_punctuation_set", _ev({**_EVT, "type": "cook.meal-x_1"})),
    ("summary_200_chars", _ev({**_EVT, "summary": "字" * 200})),
    ("detail_nested", _ev({**_EVT, "detail": {"a": {"b": [1, 2]}}})),
    ("detail_4092_bytes", _ev({**_EVT, "detail": {"note": "汉" * 1360}})),
    ("event_unknown_field", _ev({**_EVT, "extra": 1})),        # 服务端忽略未知字段但放行
    ("save_id_chinese", _ev(dict(_EVT), save_id="存档一")),
    ("mod_empty_string", _ev(dict(_EVT), mod="")),
    ("events_50", _ev(*[_EVT] * 50)),
]

EVENTS_NEGATIVE: List[Tuple[str, Dict[str, Any]]] = [
    ("missing_events", {}),
    ("events_empty", {"events": []}),
    ("events_not_array", {"events": {}}),
    ("events_51", _ev(*[_EVT] * 51)),
    ("event_not_object", {"events": ["x"]}),
    ("missing_kind", {"events": [{"npc_id": "cang", "type": "hug", "summary": "x"}]}),
    ("invalid_kind", _ev({**_EVT, "kind": "other"})),
    ("missing_type", {"events": [{"kind": "to_npc", "npc_id": "cang", "summary": "x"}]}),
    ("type_blank", _ev({**_EVT, "type": ""})),
    ("type_with_space", _ev({**_EVT, "type": "bad type"})),
    ("type_41_chars", _ev({**_EVT, "type": "a" * 41})),
    ("type_with_slash", _ev({**_EVT, "type": "a/b"})),
    ("missing_summary", {"events": [{"kind": "to_npc", "npc_id": "cang", "type": "hug"}]}),
    ("summary_blank", _ev({**_EVT, "summary": "  "})),
    ("summary_201_chars", _ev({**_EVT, "summary": "字" * 201})),
    ("summary_number", _ev({**_EVT, "summary": 5})),
    ("severity_10", _ev({**_EVT, "severity": 10})),
    ("severity_negative", _ev({**_EVT, "severity": -1})),
    ("severity_float", _ev({**_EVT, "severity": 1.5})),
    ("severity_bool", _ev({**_EVT, "severity": True})),
    ("severity_string", _ev({**_EVT, "severity": "3"})),
    ("label_9_chars", _ev({**_EVT, "label": "一二三四五六七八九"})),
    ("visibility_invalid", _ev({**_EVT, "visibility": "hidden"})),
    ("visibility_number", _ev({**_EVT, "visibility": 3})),
    ("to_npc_missing_npc_id", _ev({k: v for k, v in _EVT.items() if k != "npc_id"})),
    ("to_npc_traversal_id", _ev({**_EVT, "npc_id": "../evil"})),
    ("to_npc_dot_id", _ev({**_EVT, "npc_id": "."})),
    ("to_npc_id_65_chars", _ev({**_EVT, "npc_id": "a" * 65})),
    ("to_npc_id_number", _ev({**_EVT, "npc_id": 5})),
    ("witnesses_not_array", _ev({**_BY, "witnesses": "cang"})),
    ("witnesses_bad_item", _ev({**_BY, "witnesses": ["../x"]})),
    ("witnesses_number_item", _ev({**_BY, "witnesses": [5]})),
    ("detail_not_object", _ev({**_EVT, "detail": [1, 2]})),
    ("detail_string", _ev({**_EVT, "detail": "x"})),
    ("game_time_65_chars", _ev({**_EVT, "game_time": "a" * 65})),
    ("merge_key_129_chars", _ev({**_EVT, "merge_key": "a" * 129})),
    ("location_129_chars", _ev({**_EVT, "location": "a" * 129})),
    ("game_time_number", _ev({**_EVT, "game_time": 5})),
    ("mod_number", _ev(dict(_EVT), mod=5)),
    ("save_id_bad_char", _ev(dict(_EVT), save_id="bad/save")),
    ("save_id_65_chars", _ev(dict(_EVT), save_id="a" * 65)),
    ("save_id_number", _ev(dict(_EVT), save_id=5)),
]


@pytest.mark.parametrize("case", EVENTS_POSITIVE + EVENTS_NEGATIVE,
                         ids=[c[0] for c in EVENTS_POSITIVE + EVENTS_NEGATIVE])
def test_events_schema_matches_server(tmp_store, write_persona, make_app_client, case):
    name, payload = case
    expected_ok = any(name == c[0] for c in EVENTS_POSITIVE)
    validator = _validator("events.request")
    client = make_app_client()

    schema_ok = validator.is_valid(payload)
    res = client.post("/api/events", json=payload)
    server_ok = res.status_code == 200

    assert schema_ok == expected_ok, f"{name}: schema 判定 {schema_ok} != 预期 {expected_ok}"
    assert server_ok == expected_ok, f"{name}: 服务端回 {res.status_code}：{res.text[:200]}"


# ── 服务端附加约束（schema 表达不了）───────────────────────

def test_detail_byte_limit_is_server_only_constraint(tmp_store, write_persona, make_app_client):
    """detail 按 UTF-8 序列化后 ≤4096 字节：schema 放行超限对象，服务端 400。"""
    validator = _validator("events.request")
    client = make_app_client()

    too_big = _ev({**_EVT, "detail": {"note": "汉" * 1366}})     # 12 + 3*1366 = 4110 字节
    assert validator.is_valid(too_big)                         # schema 表达不了序列化体积
    res = client.post("/api/events", json=too_big)
    assert res.status_code == 400 and "4096" in res.json()["detail"]

    just_ok = _ev({**_EVT, "detail": {"note": "汉" * 1360}})     # 4092 字节
    assert validator.is_valid(just_ok)
    assert client.post("/api/events", json=just_ok).status_code == 200


def test_witnesses_are_deduped_by_server_but_not_schema(tmp_store, write_persona,
                                                       make_app_client):
    """witnesses 去重是服务端约定：schema 允许重复，服务端按首次出现去重（保序）。"""
    validator = _validator("events.request")
    payload = _ev({**_BY, "type": "dedupe_evt",
                   "witnesses": ["cang", "cang", "ali", "cang"]})
    assert validator.is_valid(payload)

    client = make_app_client()
    assert client.post("/api/events", json=payload).status_code == 200

    conn = sqlite3.connect(str(events.db_path(tmp_store)))
    try:
        event_id = conn.execute(
            "SELECT id FROM world_events WHERE type='dedupe_evt'").fetchone()[0]
        got = [r[0] for r in conn.execute(
            "SELECT npc_id FROM event_witnesses WHERE event_id=? ORDER BY npc_id",
            (event_id,)).fetchall()]
    finally:
        conn.close()
    assert got == ["ali", "cang"]


def test_unicode_regex_note_chinese_type_accepted_by_both(tmp_store, write_persona,
                                                          make_app_client):
    """中文 type / npc_id：服务端用 Unicode \\w；Python jsonschema 用 Python re，判定一致。

    （JSON Schema 规范文本要求 ECMA-262 正则，其 \\w 仅 ASCII —— 这一方言差异写在
    spec/README.md，本项目以 Python 校验器口径为准。）
    """
    validator = _validator("events.request")
    payload = _ev({"kind": "to_npc", "npc_id": "苍", "type": "拥抱", "summary": "玩家拥抱了你"},
                  save_id="存档一")

    assert validator.is_valid(payload)
    assert make_app_client().post("/api/events", json=payload).status_code == 200


# ── openapi.json：可重复生成 + 端点覆盖 ────────────────────

def _run_export(out: Path) -> None:
    subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "export_openapi.py"), "--out", str(out)],
        cwd=str(ROOT), check=True, capture_output=True, text=True)


def test_openapi_export_reproducible_and_matches_snapshot(tmp_path):
    first = tmp_path / "first.json"
    second = tmp_path / "second.json"

    _run_export(first)
    _run_export(second)

    assert first.read_bytes() == second.read_bytes()          # 重复生成字节一致
    generated = first.read_text("utf-8").replace("\r\n", "\n")
    committed = (ROOT / "spec" / "openapi.json").read_text("utf-8").replace("\r\n", "\n")
    assert generated == committed                              # 仓内快照与脚本输出一致


def test_openapi_covers_all_mod_face_endpoints_only():
    doc = _load(ROOT / "spec" / "openapi.json")
    got = {(method, path) for path, ops in doc["paths"].items() for method in ops}
    expected = {
        ("post", "/api/capabilities"),
        ("post", "/api/talk"),
        ("post", "/api/action_result"),
        ("post", "/api/events"),
        ("get", "/api/events"),
        ("post", "/api/tts"),
        ("get", "/api/state"),
        ("get", "/api/npcs"),
        ("post", "/api/usage/reset"),
    }
    assert got == expected
    # 控制台端点（调试面）不进 mod 面快照
    assert "/api/personas" not in doc["paths"]
    assert "/api/llm" not in doc["paths"]
    assert "/api/relationships" not in doc["paths"]
    assert not any(p.startswith("/api/npcs/{") for p in doc["paths"])
    # 标明它只是端点清单，不是契约
    assert doc["x-contract-source"] == "spec/schemas/*.json"
