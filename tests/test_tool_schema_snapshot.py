"""工具定义逐字节快照（T2）—— 等价的标准写法输入生成的 OpenAI / Anthropic 工具定义与改动前完全一致。

快照 `tests/fixtures/tool_schema_snapshot.json` 的输出基线是在改动前（master@ec57292）固化的
（含键序，JSON 文本直接比较）；T2 修订后输入样例统一改用标准写法 `description`
（`desc` 别名与老字符串写法均已移除，报到端点直接 400），输出仍须与基线逐字节一致。
2026-12-22 工具名统一为 `adapter__action` 后，输入样例与输出里的工具名同步加了适配器前缀
（差异只来自改名，其余逐字节一致）。覆盖：
  · 对象参数 + description / enum / optional（standard_object_params）
  · 无参数 / params={}，含中文动作名（standard_no_params，覆盖 Anthropic 的确定性别名）

**例外（有意变更，不在本快照里）**：
  · 老字符串参数写法与 `desc` 别名已移除：capabilities 报到直接 400
  · `description` / `minimum` / `maximum` 这几个键改动前被 `_parse_param_spec` 静默忽略，
    T2 起开始生效 —— 声明了它们的 adapter 的工具定义会变（方向是变好）。见 tests/test_tools.py。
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
