"""工具定义逐字节快照（T2）—— 旧写法生成的 OpenAI / Anthropic 工具定义与改动前完全一致。

快照 `tests/fixtures/tool_schema_snapshot.json` 是在改动前（master@ec57292）用同一段
生成逻辑固化下来的（含键序，JSON 文本直接比较）。覆盖的旧写法：
  · 对象参数 + desc / enum / optional（old_object_params）
  · 无参数 / params={}，含中文动作名（old_no_params，覆盖 Anthropic 的确定性别名）

**例外（有意变更，不在本快照里）**：
  · 老字符串参数写法已移除（原 old_string_params 用例删除；old_object_params 里混合的
    字符串参数也去掉后重算），现在 capabilities 报到会把字符串参数直接 400
  · `description` / `minimum` / `maximum` 这几个键改动前被 `_parse_param_spec` 静默忽略，
    T2 起开始生效 —— 声明了它们的 mod 的工具定义会变（方向是变好）。见 tests/test_tools.py。
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

import tools
from core.anthropic_provider import AnthropicProvider

SNAPSHOT = Path(__file__).resolve().parent / "fixtures" / "tool_schema_snapshot.json"
CASES = json.loads(SNAPSHOT.read_text(encoding="utf-8"))["cases"]


def _anthropic():
    return AnthropicProvider(api_key="sk-snapshot", base_url="http://127.0.0.1:9",
                             model="claude-snapshot")


@pytest.mark.parametrize("case", CASES, ids=[c["name"] for c in CASES])
def test_openai_tool_definitions_byte_identical(case):
    defs = tools.build_tool_definitions(case["capabilities"],
                                        include_player_log=case["include_player_log"])
    assert json.dumps(defs, ensure_ascii=False) == case["openai_json"]


@pytest.mark.parametrize("case", CASES, ids=[c["name"] for c in CASES])
def test_anthropic_tools_byte_identical(case):
    defs = tools.build_tool_definitions(case["capabilities"],
                                        include_player_log=case["include_player_log"])
    converted = _anthropic()._tools(defs)
    assert json.dumps(converted, ensure_ascii=False) == case["anthropic_json"]
