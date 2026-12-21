"""tools.py 测试 —— 含白名单红线：未声明的动作不会成为工具。"""
from __future__ import annotations

import pytest

from core.schema import ToolResultStatus

import memory
import tools
from conftest import ACTIONS


def _defs_by_name(defs):
    return {d["function"]["name"]: d for d in defs}


# ── 声明形态 ──────────────────────────────────────────

def test_memory_tool_schemas():
    rem = tools.REMEMBER_TOOL.to_openai_function()
    assert rem["type"] == "function"
    assert rem["function"]["name"] == "remember"
    assert rem["function"]["parameters"]["required"] == ["content"]
    assert set(rem["function"]["parameters"]["properties"]) == {
        "content", "importance", "category", "replaces"}
    assert rem["function"]["parameters"]["properties"]["replaces"]["type"] == "string"
    assert "replaces" in rem["function"]["description"]

    rec = tools.RECALL_TOOL.to_openai_function()
    assert rec["function"]["name"] == "recall"
    assert rec["function"]["parameters"]["required"] == ["query"]


def test_action_tool_schema_from_declaration():
    schema = tools.action_tool_schema(ACTIONS[0])
    assert schema.name == "cook" and schema.description == "用厨房做饭"
    fn = schema.to_openai_function()["function"]
    assert fn["parameters"]["properties"]["dish"] == {
        "type": "string", "description": "菜名"}
    assert fn["parameters"]["required"] == ["dish"]


def test_action_without_params():
    fn = tools.action_tool_schema({"name": "wait", "description": "等一会"}).to_openai_function()["function"]
    assert fn["parameters"]["properties"] == {} and fn["parameters"]["required"] == []


# ── 对象形态 params（type / enum / description / optional）─────

def test_action_tool_schema_object_params():
    """对象写法生效：type / enum 进 schema，optional 的不进 required。"""
    schema = tools.action_tool_schema({
        "name": "give", "description": "给钱",
        "params": {
            "amount": {"type": "integer", "description": "金额"},
            "kind": {"type": "string", "enum": ["coin", "gem"]},
            "reason": {"type": "string", "description": "缘由", "optional": True},
        }})
    fn = schema.to_openai_function()["function"]
    props = fn["parameters"]["properties"]
    assert props["amount"] == {"type": "integer", "description": "金额"}
    assert props["kind"] == {"type": "string", "enum": ["coin", "gem"]}
    assert props["reason"] == {"type": "string", "description": "缘由"}
    assert fn["parameters"]["required"] == ["amount", "kind"]      # optional 不进 required
    assert "additionalProperties" not in fn["parameters"]           # 不加，个别网关不认


def test_action_tool_schema_string_params_not_legacy():
    """老字符串写法已移除：字符串声明不再被当成必填 string 接受（报到端点会 400）。"""
    assert tools.param_spec_error("菜名") is not None
    assert "对象" in tools.param_spec_error("菜名")
    assert tools.param_spec_error(None) is not None


def test_param_spec_error_shape():
    """形态校验：只认对象与精确小写 type；非 null 的错误类型仍是 400 原因。"""
    assert tools.param_spec_error({"type": "integer", "description": "x", "optional": True}) is None
    assert tools.param_spec_error({"type": "STRING", "enum": ["a"]}) is not None
    assert tools.param_spec_error({"type": "string "}) is not None
    assert tools.param_spec_error({"type": None}) is None          # null 视为未提供 → 默认 string
    assert tools.param_spec_error("菜名") is not None
    assert tools.param_spec_error(123) is not None
    assert tools.param_spec_error(None) is not None
    assert tools.param_spec_error({"type": "money"}) is not None
    assert tools.param_spec_error({"enum": "不是数组"}) is not None
    assert tools.param_spec_error({"enum": None}) is None          # null 视为未提供
    assert tools.param_spec_error({"description": 5}) is not None
    assert tools.param_spec_error({"description": None}) is None   # null 视为未提供
    assert tools.param_spec_error({"optional": "yes"}) is not None
    assert tools.param_spec_error({"optional": None}) is None      # null 视为未提供


def test_param_spec_error_new_keys():
    """description / minimum / maximum 校验；未知键忽略并告警（不再 400）。"""
    assert tools.param_spec_error({"type": "string", "description": "菜名"}) is None
    assert tools.param_spec_error({"description": "金额"}) is None              # type 缺省 string
    assert tools.param_spec_error({"description": 5}) is not None
    assert tools.param_spec_error({"type": "integer", "minimum": 0, "maximum": 10.5}) is None
    assert tools.param_spec_error({"minimum": "1"}) is not None
    assert tools.param_spec_error({"minimum": None}) is None        # null 视为未提供
    assert tools.param_spec_error({"maximum": True}) is not None               # bool 不是数值
    assert tools.param_spec_error({"minimum": float("nan")}) is not None
    assert tools.param_spec_error({"maximum": float("inf")}) is not None
    assert tools.param_spec_error({"unknown_key": [1, 2]}) is None   # 未知键忽略 + warning


def test_param_spec_warnings_unknown_key_and_bound_ignored():
    """未知键 → unknown_key（x- 静默）；minimum/maximum 写在非数值类型 → bound_ignored。"""
    err, warnings = tools.check_param_spec(
        {"type": "integer", "x-cooldown": 5, "unit": "元"}, "actions[0].params.amount")
    assert err is None
    assert [w["code"] for w in warnings] == ["unknown_key"]
    assert warnings[0]["path"] == "actions[0].params.amount.unit"
    assert "允许的键" in warnings[0]["message"]

    err, warnings = tools.check_param_spec({"x-only": 1}, "p")
    assert err is None and warnings == []

    err, warnings = tools.check_param_spec(
        {"type": "string", "minimum": 1, "maximum": 9}, "actions[0].params.note")
    assert err is None
    assert [w["code"] for w in warnings] == ["bound_ignored", "bound_ignored"]
    assert [w["path"] for w in warnings] == ["actions[0].params.note.minimum",
                                            "actions[0].params.note.maximum"]

    err, warnings = tools.check_param_spec(
        {"type": "boolean", "minimum": 0}, "actions[0].params.flag")
    assert err is None and [w["code"] for w in warnings] == ["bound_ignored"]
    # 数值类型上的边界合法、无告警
    err, warnings = tools.check_param_spec(
        {"type": "number", "minimum": 0, "maximum": 1}, "p")
    assert err is None and warnings == []


def test_param_spec_error_removed_aliases_are_rejected():
    """desc 别名已移除：出现即拒绝（即使同时给了 description）；老字符串给出实际改法示例。"""
    alias = tools.param_spec_error({"type": "integer", "desc": "数量"})
    assert alias is not None and "desc 别名已移除" in alias
    assert '{"type": "integer", "description": "说明"}' in alias
    both = tools.param_spec_error({"type": "string", "desc": "旧", "description": "新"})
    assert both is not None and "desc 别名已移除" in both
    legacy = tools.param_spec_error("菜名")
    assert legacy is not None and "老字符串写法已移除" in legacy
    assert '{"type": "string", "description": "菜名"}' in legacy


def test_action_desc_only_accepts_description():
    """动作级描述只认 description；desc 别名不再被识别，空白/非法 → 空串。"""
    assert tools.action_desc({"description": "甲"}) == "甲"
    assert tools.action_desc({"desc": "甲"}) == ""
    assert tools.action_desc({"description": "  "}) == ""
    assert tools.action_desc({"description": 5}) == ""
    assert tools.action_desc({}) == ""
    assert tools.action_desc("不是对象") == ""


def test_action_tool_schema_description_only():
    fn = tools.action_tool_schema({"name": "give", "description": "给钱"}).to_openai_function()
    assert fn["function"]["description"] == "给钱"

    # desc 别名不再被识别（报到端点会直接 400）；工具定义构造层面得到空描述
    fn2 = tools.action_tool_schema({"name": "give", "desc": "旧描述"}).to_openai_function()
    assert fn2["function"]["description"] == ""


def test_param_new_keys_take_effect_with_fixed_key_order():
    """description / minimum / maximum 进 schema；键序 type→description→enum→minimum→maximum。"""
    fn = tools.action_tool_schema({
        "name": "give", "description": "给钱",
        "params": {
            "level": {"type": "integer", "description": "档位", "enum": [1, 2],
                      "minimum": 1, "maximum": 2},
            "amount": {"type": "integer", "description": "金额", "minimum": 10},
            "ratio": {"type": "number", "description": "比例", "optional": True},
        }}).to_openai_function()["function"]
    props = fn["parameters"]["properties"]
    assert props["level"] == {"type": "integer", "description": "档位", "enum": [1, 2],
                              "minimum": 1, "maximum": 2}
    assert list(props["level"].keys()) == ["type", "description", "enum", "minimum", "maximum"]
    assert props["amount"] == {"type": "integer", "description": "金额", "minimum": 10}
    assert props["ratio"] == {"type": "number", "description": "比例"}        # 未声明的键不出现
    assert fn["parameters"]["required"] == ["level", "amount"]               # optional 不进


def test_tool_schema_ignores_bounds_on_non_numeric_types():
    """minimum / maximum 只对 integer / number 生效：写在 string / boolean 上不进工具定义。"""
    fn = tools.action_tool_schema({
        "name": "f", "description": "d",
        "params": {
            "note": {"type": "string", "minimum": 1, "maximum": 2},
            "flag": {"type": "boolean", "minimum": 0},
            "amount": {"type": "integer", "minimum": 1},
        }}).to_openai_function()["function"]
    assert fn["parameters"]["properties"]["note"] == {"type": "string"}
    assert fn["parameters"]["properties"]["flag"] == {"type": "boolean"}
    assert fn["parameters"]["properties"]["amount"] == {"type": "integer", "minimum": 1}


def test_build_tool_definitions_sorted():
    """remember / recall 恒在前，动作按名排序（前缀稳定）。"""
    names = [d["function"]["name"] for d in tools.build_tool_definitions(ACTIONS)]
    assert names == ["remember", "recall", "chat", "cook", "goto"]


# ── 动作参数校验（validate_action_args）─────────

DECL = {"name": "give", "description": "给钱", "params": {
    "amount": {"type": "integer", "description": "金额"},
    "kind": {"type": "string", "enum": ["coin", "gem"], "optional": True},
    "note": {"type": "string", "description": "备注"},
}}


def test_validate_action_args_coerces_lossless_strings():
    """integer / number / boolean 接受可无损转换的字符串并转型。"""
    cleaned, err = tools.validate_action_args(DECL, {"amount": "3", "note": "辛苦", "kind": "coin"})
    assert err is None
    assert cleaned == {"amount": 3, "kind": "coin", "note": "辛苦"}

    decl = {"name": "f", "description": "", "params": {
        "flag": {"type": "boolean"}, "ratio": {"type": "number"}, "n": {"type": "integer"}}}
    cleaned, err = tools.validate_action_args(decl, {"flag": "true", "ratio": "0.5", "n": "2"})
    assert err is None
    assert cleaned == {"flag": True, "ratio": 0.5, "n": 2}


def test_validate_action_args_missing_required():
    _, err = tools.validate_action_args(DECL, {"amount": 3})
    assert err and "缺少必填参数 note" in err


def test_validate_action_args_bad_type():
    _, err = tools.validate_action_args(DECL, {"amount": "三", "note": "x"})
    assert err and "amount" in err
    # 数字进 string 参数现已合法（见下面的 string 用例），这里用真正非法的类型
    _, err = tools.validate_action_args(DECL, {"amount": 3, "note": [1, 2]})
    assert err and "note" in err
    _, err = tools.validate_action_args(DECL, {"amount": 3, "note": True})
    assert err and "note" in err


def test_validate_action_args_string_accepts_numbers():
    """string 参数收到数字无损转字符串；bool / nan 仍拒绝；枚举校验在转换之后。"""
    cleaned, err = tools.validate_action_args(DECL, {"amount": 3, "note": 3})
    assert err is None
    assert cleaned["note"] == "3"

    cleaned, err = tools.validate_action_args(DECL, {"amount": 3, "note": 2.5})
    assert err is None
    assert cleaned["note"] == "2.5"

    _, err = tools.validate_action_args(DECL, {"amount": 3, "note": True})
    assert err and "note" in err                  # bool 不转 "True"

    _, err = tools.validate_action_args(DECL, {"amount": 3, "note": float("nan")})
    assert err and "note" in err                  # nan 不是可用的字符串

    enum_decl = {"name": "f", "description": "", "params": {
        "level": {"type": "string", "enum": ["1", "2"]}}}
    cleaned, err = tools.validate_action_args(enum_decl, {"level": 1})
    assert err is None
    assert cleaned["level"] == "1"                # 先转字符串再查枚举 → 命中


def test_validate_action_args_enum():
    _, err = tools.validate_action_args(DECL, {"amount": 3, "note": "x", "kind": "元宝"})
    assert err and "kind" in err and "允许的取值" in err


def test_validate_action_args_minimum_maximum_bounds():
    """minimum / maximum：转型后比较；越界回错误（不静默放行）；边界值本身合法。"""
    decl = {"name": "give", "description": "给钱", "params": {
        "amount": {"type": "integer", "description": "金额", "minimum": 1, "maximum": 10},
        "ratio": {"type": "number", "minimum": 0.5, "maximum": 2.5, "optional": True},
        "score": {"type": "integer", "minimum": -5, "maximum": 5, "optional": True},
    }}

    # 边界值合法；字符串可无损转型后再判边界
    cases = [
        ({"amount": 1}, {"amount": 1}),
        ({"amount": 10}, {"amount": 10}),
        ({"amount": "5"}, {"amount": 5}),
        ({"amount": 2, "ratio": 0.5}, {"amount": 2, "ratio": 0.5}),
        ({"amount": 2, "ratio": "2.5"}, {"amount": 2, "ratio": 2.5}),
        ({"amount": 2, "score": -5}, {"amount": 2, "score": -5}),
    ]
    for args, expected in cases:
        cleaned, err = tools.validate_action_args(decl, args)
        assert err is None, args
        assert cleaned == expected

    # 越界：报错带参数名与边界值
    _, err = tools.validate_action_args(decl, {"amount": 0})
    assert err and "amount" in err and "不能小于 1" in err
    _, err = tools.validate_action_args(decl, {"amount": 11})
    assert err and "amount" in err and "不能大于 10" in err
    _, err = tools.validate_action_args(decl, {"amount": 3, "ratio": 0.49})
    assert err and "ratio" in err and "不能小于 0.5" in err
    _, err = tools.validate_action_args(decl, {"amount": 3, "ratio": 2.6})
    assert err and "ratio" in err and "不能大于 2.5" in err
    _, err = tools.validate_action_args(decl, {"amount": 3, "score": -6})
    assert err and "score" in err and "不能小于 -5" in err


def test_validate_action_args_bounds_with_enum_and_non_numeric():
    """边界与类型/枚举共同生效；非数值类型上的 minimum / maximum 被忽略。"""
    decl = {"name": "f", "description": "", "params": {
        "level": {"type": "integer", "enum": [1, 2, 3], "minimum": 2, "maximum": 3},
    }}
    cleaned, err = tools.validate_action_args(decl, {"level": 2})
    assert err is None and cleaned == {"level": 2}
    _, err = tools.validate_action_args(decl, {"level": 1})        # 越下界
    assert err and "不能小于 2" in err
    _, err = tools.validate_action_args(decl, {"level": 4})        # 越上界
    assert err and "不能大于 3" in err
    _, err = tools.validate_action_args(decl, {"level": "x"})      # 类型先拦
    assert err and "必须是整数" in err

    # 非数值类型：声明了边界也不比较、不报错
    loose = {"name": "f", "description": "", "params": {
        "note": {"type": "string", "minimum": 1, "maximum": 2},
        "flag": {"type": "boolean", "minimum": 0, "maximum": 1},
    }}
    cleaned, err = tools.validate_action_args(loose, {"note": "随便多长", "flag": True})
    assert err is None
    assert cleaned == {"note": "随便多长", "flag": True}


def test_validate_action_args_optional_ok_and_extra_dropped():
    cleaned, err = tools.validate_action_args(DECL, {"amount": 3, "note": "x", "没声明的": 1})
    assert err is None
    assert cleaned == {"amount": 3, "note": "x"}       # optional 缺席合法；多余参数丢弃不拒绝


def test_build_tool_definitions_includes_declared_actions():
    defs = _defs_by_name(tools.build_tool_definitions(ACTIONS))
    assert set(defs) == {"remember", "recall", "cook", "goto", "chat"}
    assert defs["chat"]["function"]["parameters"]["required"] == ["target", "topic"]


def test_whitelist_red_line():
    """未声明的动作不可能出现在工具定义里（白名单是唯一闸门）。"""
    defs = _defs_by_name(tools.build_tool_definitions([ACTIONS[0]]))
    assert "cook" in defs
    assert "goto" not in defs and "chat" not in defs
    assert not tools.is_action_tool("goto", [ACTIONS[0]])
    assert tools.is_action_tool("cook", ACTIONS)


def test_offline_mod_gets_memory_tools_only():
    defs = _defs_by_name(tools.build_tool_definitions([]))
    assert set(defs) == {"remember", "recall"}
    assert set(_defs_by_name(tools.build_tool_definitions(None))) == {"remember", "recall"}


def test_reserved_names_not_shadowed():
    caps = [{"name": "remember", "description": "假装是记忆工具", "params": {}}]
    assert tools.is_action_tool("remember", caps) is False
    assert set(_defs_by_name(tools.build_tool_definitions(caps))) == {"remember", "recall"}


# ── 执行 ─────────────────────────────────────────────────

def test_run_remember_writes_card(tmp_store):
    res = tools.run_tool("remember", {"content": "玩家爱吃面", "importance": 7}, "cang",
                         store_dir=tmp_store)

    assert res.status == ToolResultStatus.SUCCESS
    assert res.data == "已记住（重要性 7）"                 # 新增：旧文案
    entries = memory.load_card("cang", store_dir=tmp_store)
    assert [e["content"] for e in entries] == ["玩家爱吃面"]


def test_run_remember_defaults_and_clamping(tmp_store):
    r1 = tools.run_tool("remember", {"content": "随手一提"}, "cang", store_dir=tmp_store)
    r2 = tools.run_tool("remember", {"content": "超范围", "importance": 99}, "cang",
                        store_dir=tmp_store)

    assert r1.data == "已记住（重要性 5）"
    assert r2.data == "已记住（重要性 9）"


def test_run_remember_replaces_updates_old(tmp_store):
    old = memory.add_entry("cang", "玩家爱吃面", importance=7, store_dir=tmp_store)

    res = tools.run_tool("remember", {"content": "玩家喜欢面条",
                                      "replaces": old["id"][:6]}, "cang",
                         store_dir=tmp_store)

    assert res.status == ToolResultStatus.SUCCESS
    assert res.data == "已更新旧记忆"
    entries = memory.load_card("cang", store_dir=tmp_store)
    assert [e["content"] for e in entries] == ["玩家喜欢面条"]   # 更新，不是新增


def test_run_remember_replaces_unresolved_falls_back(tmp_store):
    res = tools.run_tool("remember", {"content": "玩家喜欢面条",
                                      "replaces": "zzzzzz"}, "cang",
                         store_dir=tmp_store)

    assert res.status == ToolResultStatus.SUCCESS
    assert res.data == "没找到要更新的旧记忆，已当新记忆记下（重要性 5）"
    assert len(memory.load_card("cang", store_dir=tmp_store)) == 1


def test_run_remember_rejects_empty_content(tmp_store):
    res = tools.run_tool("remember", {"content": "  "}, "cang", store_dir=tmp_store)
    assert res.status == ToolResultStatus.ERROR
    assert memory.load_card("cang", store_dir=tmp_store) == []


def test_run_recall_returns_verbatim_sorted(tmp_store):
    memory.add_entry("cang", "今天天气不错", store_dir=tmp_store)
    e = memory.add_entry("cang", "锅里煮着面", importance=9, store_dir=tmp_store)

    res = tools.run_tool("recall", {"query": "面"}, "cang", store_dir=tmp_store)

    assert res.status == ToolResultStatus.SUCCESS
    # 逐字返回（回忆结果照原文给模型），带 6 位短编号；不相关的不返回
    assert res.data == f"- [{e['id'][:6]}] 锅里煮着面"


def test_run_recall_empty_memory(tmp_store):
    res = tools.run_tool("recall", {"query": "面"}, "cang", store_dir=tmp_store)
    assert res.status == ToolResultStatus.SUCCESS
    assert res.data == "（没有想起相关的事）"


def test_run_recall_passes_synonyms(tmp_store):
    e = memory.add_entry("cang", "木材", store_dir=tmp_store)
    memory.add_entry("cang", "石头", store_dir=tmp_store)

    res = tools.run_tool("recall", {"query": "柴"}, "cang",
                         synonyms={"木材": ["木材", "柴"]}, store_dir=tmp_store)
    assert res.data == f"- [{e['id'][:6]}] 木材"     # 同义词命中召回；石头不相关不返回


def test_action_tool_is_not_executed(tmp_store):
    """动作工具不在 tools 里执行 —— 由 server 转发 mod 的 /execute（协议 §3）。"""
    res = tools.run_tool("cook", {"dish": "面"}, "cang", capabilities=ACTIONS,
                         store_dir=tmp_store)

    assert res.status == ToolResultStatus.REJECTED
    assert memory.load_card("cang", store_dir=tmp_store) == []


def test_unknown_tool_is_error_not_raise(tmp_store):
    res = tools.run_tool("乱来的工具", {}, "cang", capabilities=ACTIONS,
                         store_dir=tmp_store)
    assert res.status == ToolResultStatus.ERROR
    assert "未知工具" in res.error


def test_undeclared_action_name_is_unknown(tmp_store):
    res = tools.run_tool("goto", {"place": "河边"}, "cang", capabilities=[ACTIONS[0]],
                         store_dir=tmp_store)
    assert res.status == ToolResultStatus.ERROR


@pytest.mark.parametrize("bad", [None, "字符串", 123])
def test_run_tool_tolerates_non_dict_args(tmp_store, bad):
    res = tools.run_tool("remember", bad, "cang", store_dir=tmp_store)
    assert res.status == ToolResultStatus.ERROR
