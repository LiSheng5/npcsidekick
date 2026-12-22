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
    "capabilities.response",
    "execute.request",
    "execute.response",
    "events.request",
    "events.response",
    "action_result.response",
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

def _action(name: str = "cook", description: str = "做饭", **extra: Any) -> Dict[str, Any]:
    data: Dict[str, Any] = {"name": name, "description": description}
    data.update(extra)
    return data


def _caps(actions: Any = None, **over: Any) -> Dict[str, Any]:
    data: Dict[str, Any] = {
        "adapter": "m", "protocol_version": "1.0-draft",
        "actions": [_action()] if actions is None else actions,
    }
    data.update(over)
    return data


CAPS_POSITIVE: List[Tuple[str, Dict[str, Any]]] = [
    ("minimal", _caps()),
    ("protocol_minor_compatible", _caps(protocol_version="1.7")),
    ("protocol_version_with_spaces", _caps(protocol_version=" 1.5 ")),
    ("execute_url_http", _caps(execute_url="http://127.0.0.1:8766/execute")),
    ("execute_url_https", _caps(execute_url="https://adapter.example/execute")),
    ("empty_params_object", _caps([_action(params={})])),
    ("param_object_full", _caps([_action("give", "给钱", params={"amount": {
        "type": "integer", "description": "金额", "minimum": 1, "maximum": 99,
        "optional": True}})])),
    ("param_type_default", _caps([_action("give", "给钱", params={"amount": {
        "description": "金额"}})])),
    ("param_type_boolean", _caps([_action("give", "给钱", params={"flag": {
        "type": "boolean"}})])),
    ("param_enum_array", _caps([_action("give", "给钱", params={"kind": {
        "type": "string", "enum": ["coin", "gem"]}})])),
    ("param_optional_false", _caps([_action("give", "给钱", params={"amount": {
        "type": "string", "optional": False}})])),
    ("multiple_actions", _caps([_action(), _action("goto", "走到某地", params={})])),
    # 运行时宽容（A2/A3）：未知键忽略 + warning、x- 静默、可选字段 null 视为未提供
    ("top_level_unknown_key", _caps(extra=1)),
    ("top_level_x_key", _caps(**{"x-meta": {"v": 1}})),
    ("action_unknown_field", _caps([_action("cook", "做饭", cooldown=30)])),
    ("action_x_field", _caps([_action("cook", "做饭", **{"x-cooldown": 30})])),
    ("action_unknown_execute_url", _caps([
        {"name": "cook", "description": "做饭",
         "execute_url": "http://127.0.0.1:1/execute"}])),
    ("params_null", _caps([_action(params=None)])),
    ("param_unknown_key", _caps([_action("give", "给钱", params={"amount": {
        "type": "string", "x-custom": True}})])),
    ("param_unknown_key_plain", _caps([_action("give", "给钱", params={"amount": {
        "type": "string", "unit": "元"}})])),
    ("param_type_null", _caps([_action("give", "给钱", params={"amount": {
        "type": None}})])),
    ("param_description_null", _caps([_action("give", "给钱", params={"amount": {
        "description": None}})])),
    ("param_enum_null", _caps([_action("give", "给钱", params={"amount": {
        "enum": None}})])),
    ("param_minimum_null", _caps([_action("give", "给钱", params={"amount": {
        "minimum": None}})])),
    ("param_maximum_null", _caps([_action("give", "给钱", params={"amount": {
        "maximum": None}})])),
    ("param_optional_null", _caps([_action("give", "给钱", params={"amount": {
        "optional": None}})])),
    ("execute_url_null", _caps(execute_url=None)),
    # C1/C2：新参数关键字与动作级 timeout_seconds
    ("param_new_keywords", _caps([_action("cook", "做饭", timeout_seconds=2.5, params={
        "dish": {"type": "string", "description": "菜名", "default": "炒饭",
                 "examples": ["炒饭", "面"], "minLength": 1, "maxLength": 20,
                 "pattern": "[\\u4e00-\\u9fff]+"},
        "spice": {"type": "integer", "exclusiveMinimum": 0, "exclusiveMaximum": 6,
                  "default": 1, "optional": True}})])),
    ("param_new_keywords_null", _caps([_action("cook", "做饭", params={
        "dish": {"type": "string", "default": None, "examples": None,
                 "minLength": None, "maxLength": None, "pattern": None},
        "spice": {"type": "integer", "exclusiveMinimum": None,
                  "exclusiveMaximum": None}})])),
    ("param_keywords_wrong_type", _caps([_action("cook", "做饭", params={
        "n": {"type": "integer", "minLength": 1, "pattern": "[0-9]+"},
        "s": {"type": "string", "exclusiveMinimum": 1}})])),
    ("param_minLength_gt_maxLength", _caps([_action("cook", "做饭", params={
        "dish": {"type": "string", "minLength": 5, "maxLength": 2}})])),
    ("action_timeout_seconds", _caps([_action("cook", "做饭", timeout_seconds=20)])),
    ("action_timeout_seconds_null", _caps([_action("cook", "做饭", timeout_seconds=None)])),
]

CAPS_NEGATIVE: List[Tuple[str, Dict[str, Any]]] = [
    ("missing_adapter", {"protocol_version": "1.0-draft", "actions": [_action()]}),
    ("blank_adapter", _caps(adapter="   ")),
    ("missing_protocol_version", {"adapter": "m", "actions": [_action()]}),
    ("protocol_version_null", _caps(protocol_version=None)),
    ("protocol_version_number", _caps(protocol_version=1)),
    ("protocol_version_boolean", _caps(protocol_version=True)),
    ("protocol_version_unparseable", _caps(protocol_version="abc")),
    ("protocol_version_prefixed", _caps(protocol_version="v1.0")),
    ("protocol_version_empty", _caps(protocol_version="")),
    ("protocol_version_incompatible", _caps(protocol_version="2.0")),
    ("missing_actions", {"adapter": "m", "protocol_version": "1.0-draft"}),
    ("actions_empty", _caps(actions=[])),
    ("actions_not_array", _caps(actions="cook")),
    ("action_not_object", _caps(actions=["cook"])),
    ("action_missing_name", _caps([{"description": "做饭"}])),
    ("action_blank_name", _caps([{"name": "  ", "description": "做饭"}])),
    ("action_missing_description", _caps([{"name": "cook"}])),
    ("action_blank_description", _caps([{"name": "cook", "description": "  "}])),
    ("action_description_number", _caps([{"name": "cook", "description": 5}])),
    ("action_description_null", _caps([{"name": "cook", "description": None}])),
    ("action_desc_alias_only", _caps([{"name": "cook", "desc": "做饭"}])),
    ("action_desc_alias_with_description", _caps([
        {"name": "cook", "desc": "旧", "description": "新"}])),
    ("params_not_object", _caps([_action(params="x")])),
    ("params_array", _caps([_action(params=[])])),
    ("param_spec_string_legacy", _caps([_action(params={"dish": "菜名"})])),
    ("param_spec_number", _caps([_action(params={"dish": 123})])),
    ("param_spec_null", _caps([_action(params={"dish": None})])),
    ("param_desc_alias_only", _caps([_action("give", "给钱", params={"amount": {
        "desc": "金额"}})])),
    ("param_desc_alias_with_description", _caps([_action("give", "给钱", params={
        "amount": {"desc": "旧", "description": "新"}})])),
    ("param_type_uppercase", _caps([_action("give", "给钱", params={"amount": {
        "type": "STRING"}})])),
    ("param_type_with_spaces", _caps([_action("give", "给钱", params={"amount": {
        "type": " string "}})])),
    ("param_type_invalid", _caps([_action("give", "给钱", params={"amount": {
        "type": "money"}})])),
    ("param_enum_not_array", _caps([_action("give", "给钱", params={"amount": {
        "enum": "a"}})])),
    ("param_enum_null", _caps([_action("give", "给钱", params={"amount": {
        "enum": None}})])),
    ("param_description_number", _caps([_action("give", "给钱", params={"amount": {
        "description": 5}})])),
    ("param_minimum_string", _caps([_action("give", "给钱", params={"amount": {
        "minimum": "1"}})])),
    ("param_minimum_bool", _caps([_action("give", "给钱", params={"amount": {
        "minimum": True}})])),
    ("param_maximum_bool", _caps([_action("give", "给钱", params={"amount": {
        "maximum": False}})])),
    ("param_optional_string", _caps([_action("give", "给钱", params={"amount": {
        "optional": "yes"}})])),
    ("execute_url_empty", _caps(execute_url="")),
    ("execute_url_whitespace", _caps(execute_url="   ")),
    ("execute_url_number", _caps(execute_url=5)),
    ("execute_url_file_scheme", _caps(execute_url="file:///etc/passwd")),
    ("execute_url_no_host", _caps(execute_url="http://")),
    # C1/C2：新关键字与 timeout_seconds 的错误形态
    ("param_examples_not_array", _caps([_action("cook", "做饭", params={
        "dish": {"type": "string", "examples": "x"}})])),
    ("param_minLength_negative", _caps([_action("cook", "做饭", params={
        "dish": {"type": "string", "minLength": -1}})])),
    ("param_minLength_bool", _caps([_action("cook", "做饭", params={
        "dish": {"type": "string", "minLength": True}})])),
    ("param_minLength_float", _caps([_action("cook", "做饭", params={
        "dish": {"type": "string", "minLength": 1.5}})])),
    ("param_maxLength_negative", _caps([_action("cook", "做饭", params={
        "dish": {"type": "string", "maxLength": -1}})])),
    ("param_pattern_number", _caps([_action("cook", "做饭", params={
        "dish": {"type": "string", "pattern": 5}})])),
    ("param_pattern_too_long", _caps([_action("cook", "做饭", params={
        "dish": {"type": "string", "pattern": "a" * 201}})])),
    ("param_exclusiveMinimum_string", _caps([_action("cook", "做饭", params={
        "n": {"type": "integer", "exclusiveMinimum": "0"}})])),
    ("param_exclusiveMinimum_bool", _caps([_action("cook", "做饭", params={
        "n": {"type": "integer", "exclusiveMinimum": True}})])),
    ("param_exclusiveMaximum_bool", _caps([_action("cook", "做饭", params={
        "n": {"type": "integer", "exclusiveMaximum": False}})])),
    ("action_timeout_zero", _caps([_action("cook", "做饭", timeout_seconds=0)])),
    ("action_timeout_negative", _caps([_action("cook", "做饭", timeout_seconds=-1)])),
    ("action_timeout_string", _caps([_action("cook", "做饭", timeout_seconds="5")])),
    ("action_timeout_bool", _caps([_action("cook", "做饭", timeout_seconds=True)])),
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
        {**_BY, "adapter": "sims4", "save_id": "default", "location": "厨房", "witnesses": ["cang"]},
        adapter="sims4", save_id="default")),
    ("severity_zero", _ev({**_EVT, "severity": 0})),
    ("severity_nine", _ev({**_EVT, "severity": 9})),
    ("label_8_chars", _ev({**_EVT, "label": "一二三四五六七八"})),
    ("label_9_chars_truncated", _ev({**_EVT, "label": "一二三四五六七八九"})),
    ("to_npc_phase_finished", _ev({**_EVT, "phase": "finished"})),
    ("to_npc_phase_interrupted", _ev({**_EVT, "phase": "interrupted"})),
    ("by_player_phase_failed", _ev({**_BY, "phase": "failed"})),
    ("phase_null_default", _ev({**_EVT, "phase": None})),
    ("top_level_unknown_key", _ev(dict(_EVT), extra=1)),
    ("top_level_x_key", _ev(dict(_EVT), **{"x-note": "private"})),
    ("type_chinese", _ev({**_EVT, "type": "拥抱玩家"})),
    ("npc_id_chinese", _ev({**_EVT, "npc_id": "苍"})),
    ("type_punctuation_set", _ev({**_EVT, "type": "cook.meal-x_1"})),
    ("summary_200_chars", _ev({**_EVT, "summary": "字" * 200})),
    ("detail_nested", _ev({**_EVT, "detail": {"a": {"b": [1, 2]}}})),
    ("detail_4092_bytes", _ev({**_EVT, "detail": {"note": "汉" * 1360}})),
    ("event_unknown_field", _ev({**_EVT, "extra": 1})),        # 服务端忽略未知字段但放行
    ("save_id_chinese", _ev(dict(_EVT), save_id="存档一")),
    ("adapter_empty_string", _ev(dict(_EVT), adapter="")),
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
    ("visibility_invalid", _ev({**_EVT, "visibility": "hidden"})),
    ("phase_invalid", _ev({**_EVT, "phase": "done"})),
    ("phase_number", _ev({**_EVT, "phase": 1})),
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
    ("adapter_number", _ev(dict(_EVT), adapter=5)),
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

def test_pattern_compile_and_redos_are_server_only_constraints(tmp_store, write_persona,
                                                               make_app_client):
    """pattern 必须可编译且无 ReDoS 风险：schema 只看类型与长度，服务端 400。"""
    validator = _validator("capabilities.request")
    client = make_app_client()
    for pattern in ("(", "(a+)+", r"(a)\1"):
        payload = _caps([_action("cook", "做饭", params={
            "dish": {"type": "string", "pattern": pattern}})])
        assert validator.is_valid(payload), pattern
        res = client.post("/api/capabilities", json=payload)
        assert res.status_code == 400 and "params.dish" in res.json()["detail"], pattern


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


# ── 响应 schema：真实响应必须通过（warnings 形态 code / path / message）──

def test_capabilities_response_matches_schema(tmp_store, write_persona, make_app_client):
    validator = _validator("capabilities.response")
    client = make_app_client()
    res = client.post("/api/capabilities", json=_caps([_action("cook", "做饭", cooldown=30)]))
    assert res.status_code == 200
    data = res.json()
    assert validator.is_valid(data)
    assert data["warnings"][0]["code"] == "unknown_key"
    assert set(data["warnings"][0]) == {"code", "path", "message"}


def test_events_response_matches_schema(tmp_store, write_persona, make_app_client):
    validator = _validator("events.response")
    client = make_app_client()
    payload = _ev({**_EVT, "label": "超过八个字符的名字"}, extra=1)
    res = client.post("/api/events", json=payload)
    assert res.status_code == 200
    data = res.json()
    assert validator.is_valid(data)
    assert [w["code"] for w in data["warnings"]] == ["unknown_key", "label_truncated"]


def test_action_result_response_matches_schema(tmp_store, write_persona, make_app_client):
    validator = _validator("action_result.response")
    client = make_app_client()
    res = client.post("/api/action_result", json={
        "npc_id": "cang", "action": "cook", "ok": True, "call_id": "abc"})
    assert res.status_code == 200
    assert validator.is_valid(res.json())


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


def test_openapi_covers_all_adapter_face_endpoints_only():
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
    # 控制台端点（调试面）不进 adapter 面快照
    assert "/api/personas" not in doc["paths"]
    assert "/api/llm" not in doc["paths"]
    assert "/api/relationships" not in doc["paths"]
    assert not any(p.startswith("/api/npcs/{") for p in doc["paths"])
    # 标明它只是端点清单，不是契约
    assert doc["x-contract-source"] == "spec/schemas/*.json"
