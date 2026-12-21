"""工具定义与执行 —— remember / recall / check_player_log + 动作工具。

三类工具都以标准工具形态进 LLM 上下文（台词纪律：模型只输出角色说的话，不暴露工具痕迹）：
  · remember / recall —— 记忆通道，本模块**直接执行**（memory.py）
  · check_player_log —— 玩家行为记录查询（只读，events.py 按 NPC 可见性过滤），
    服务端保留工具，按回合条件提供（该 NPC 有可见行为时才进工具定义）
  · 动作工具 —— 由 server **同步转发** mod 的 execute_url 执行（协议 §3）；
    本模块只负责"把声明变成工具定义"，不碰 HTTP

白名单即唯一闸门：只有 mod 在 /api/capabilities 声明过的动作才会
变成工具定义，LLM 不可能调用未声明的动作。

多 mod：`capabilities` 条目由 Registry.tool_capabilities() 合并而来 ——
`name` 是进 LLM 的工具名（单 mod 裸名；多 mod 为 `mod__action`，见 action_tool_name），
`action` 是发给 mod 的原始动作名，`mod` / `execute_url` 标明路由目标。
老调用方只传裸声明（name/description/params）+ 回合级 execute_url 时照旧工作。
"""
from __future__ import annotations

import hashlib
import json
import math
import re
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

from core import config
from core.logging_config import log
from core.schema import ToolResult, ToolResultStatus, ToolSchema
from core.warnings import (CODE_BOUND_IGNORED, join_path, make_warning,
                           unknown_key_warnings)

import events
import memory

# 记忆/查询工具名（保留字：mod 不能声明同名动作来遮蔽它们）
TOOL_REMEMBER = "remember"
TOOL_RECALL = "recall"
TOOL_CHECK_LOG = "check_player_log"
_RESERVED_TOOLS = frozenset({TOOL_REMEMBER, TOOL_RECALL, TOOL_CHECK_LOG})
RESERVED_TOOLS = _RESERVED_TOOLS        # 公开别名（server.Registry 过滤保留字动作用）

# LLM 工具名限制：OpenAI / Anthropic 的函数名只认 [A-Za-z0-9_-]，最长 64
_TOOL_NAME_MAX = 64
_TOOL_NAME_BAD = re.compile(r"[^A-Za-z0-9_-]+")


def _safe_tool_part(text: str) -> str:
    """任意文本 → 函数名合法片段（非法字符压成下划线；全被清掉时用哈希兜底，保证可区分）。"""
    safe = _TOOL_NAME_BAD.sub("_", str(text)).strip("_")
    if safe:
        return safe
    return "x" + hashlib.sha1(str(text).encode("utf-8")).hexdigest()[:6]


def action_tool_name(mod: str, action: str, namespaced: bool,
                     taken: Optional[Set[str]] = None) -> str:
    """mod 声明的动作 → 进 LLM 的工具名。

    - 单 mod（namespaced=False）：裸动作名（老行为，向后兼容）
    - 多 mod（namespaced=True）：`mod__action` —— 不同 mod 的同名动作可共存
    - 超长截断并加 6 位哈希（确定性）；与 `taken` 撞名时再加 mod 的 4 位哈希后缀
    """
    if namespaced:
        base = f"{_safe_tool_part(mod)}__{_safe_tool_part(action)}"
    else:
        base = str(action).strip()
    if len(base) > _TOOL_NAME_MAX:
        digest = hashlib.sha1(base.encode("utf-8")).hexdigest()[:6]
        base = f"{base[:_TOOL_NAME_MAX - 7]}_{digest}"
    if taken is not None and base in taken:
        digest = hashlib.sha1(str(mod).encode("utf-8")).hexdigest()[:4]
        candidate = f"{base[:_TOOL_NAME_MAX - 5]}_{digest}"
        n = 2
        while candidate in taken:
            candidate = f"{base[:_TOOL_NAME_MAX - 6]}_{digest}{n}"
            n += 1
        base = candidate
    return base


def action_execute_url(action: Optional[Dict[str, Any]],
                       fallback: Optional[str] = None) -> Optional[str]:
    """动作条目的执行接口：条目自带优先，缺省回落回合级 execute_url（老调用方兼容）。"""
    url = (action or {}).get("execute_url") or fallback
    return url or None


# 静默工具：调用完不必再逼模型开口（NPC_SILENT_REMEMBER 开启时可提前收尾）。
# 目前只有 remember —— 它是"顺手记一笔"，不影响台词输出义务。
# check_player_log 不是静默工具：占用工具轮数，调完照常要多跑一轮拿台词。
_SILENT_TOOLS = frozenset({TOOL_REMEMBER})

# 动作参数的声明形态（mod 报到的 params 值必须是对象）：
#   · 对象写法：{type, description, enum, minimum, maximum, optional,
#               default, examples, minLength, maxLength, pattern,
#               exclusiveMinimum, exclusiveMaximum}
#     type ∈ string / integer / number / boolean（精确小写，缺省 string；null 视为未提供）
#     只认 description（desc 别名已移除）；未知键忽略并告警（x- 开头静默）
#     optional 真 = 不进 required
#   归一为 JSON Schema 子集，键序固定：
#     type → description → enum → default → examples
#          → minLength → maxLength → pattern
#          → minimum → exclusiveMinimum → maximum → exclusiveMaximum
#   （不加 additionalProperties，个别网关不认）
#   运行时宽容、开发期严格：
#     · 未知键 → 忽略 + warning unknown_key（x- 开头静默）
#     · 可选键写 null → 视为未提供（type: null → 默认 string）
#     · 约束写在不适用的类型上（minimum/maximum/exclusive* 对非数值；
#       minLength/maxLength/pattern 对非字符串）→ 忽略 + warning bound_ignored
#     · default / examples 只写进工具定义供模型参考，大脑不替 mod 自动补默认值
#     · pattern 防 ReDoS：长度 ≤ 200、静态拒绝反向引用与嵌套量词、
#       被匹配值 ≤ 256 字符、用 re.fullmatch 整串匹配
_PARAM_TYPES = frozenset({"string", "integer", "number", "boolean"})
PARAM_SPEC_KEYS = frozenset({
    "type", "description", "enum", "minimum", "maximum", "optional",
    "default", "examples", "minLength", "maxLength", "pattern",
    "exclusiveMinimum", "exclusiveMaximum",
})
_PARAM_KEYS_TEXT = " / ".join(sorted(PARAM_SPEC_KEYS))
_PATTERN_MAX_CHARS = 200
_PATTERN_VALUE_MAX_CHARS = 256
_QUANT_BODY_RE = re.compile(r"(?:\d+(?:,\d*)?|\d*,\d+)")


def _is_finite_number(value: Any) -> bool:
    """有限数值（bool 不算）。"""
    return (isinstance(value, (int, float)) and not isinstance(value, bool)
            and math.isfinite(value))


def _is_nonneg_int(value: Any) -> bool:
    """非负整数（bool 不算）。"""
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def timeout_seconds_error(value: Any) -> Optional[str]:
    """动作级 timeout_seconds 校验 → 错误文本；None = 合法（不写 / null 视为未提供）。

    只校验声明形态（正数）；上限在运行时按全局 NPC_EXECUTE_TIMEOUT 钳制（现读可热切）。
    """
    if value is None:
        return None
    if not _is_finite_number(value) or value <= 0:
        return "timeout_seconds 必须是正数（秒）"
    return None


def _pattern_has_backref(pattern: str) -> bool:
    """是否含反向引用（\\1…\\9 或 (?P=name)）—— 静态拒绝，防 ReDoS。"""
    i = 0
    n = len(pattern)
    while i < n:
        ch = pattern[i]
        if ch == "\\":
            if i + 1 < n and pattern[i + 1] in "123456789":
                return True
            i += 2
            continue
        if ch == "(" and pattern.startswith("(?P=", i):
            return True
        i += 1
    return False


def _pattern_has_nested_quantifier(pattern: str) -> bool:
    """是否含嵌套量词（如 (a+)+、(a*)*、(a{1,3})+、(?:a+)?）—— 静态拒绝，防 ReDoS。

    轻量扫描：用栈记每层分组内是否出现过量词；分组闭合后若紧跟量词且组内已有量词
    即判嵌套（宁可误拒，不放过）。字符类与转义字符跳过。
    """
    stack: List[bool] = []
    i = 0
    n = len(pattern)
    in_class = False
    while i < n:
        ch = pattern[i]
        if ch == "\\":
            i += 2
            continue
        if in_class:
            if ch == "]":
                in_class = False
            i += 1
            continue
        if ch == "[":
            in_class = True
            i += 1
            continue
        if ch == "(":
            stack.append(False)
            i += 1
            continue
        if ch == ")":
            inner = stack.pop() if stack else False
            j = i + 1
            end_pos = j
            quantified = False
            if j < n and pattern[j] in "*+?":
                quantified, end_pos = True, j + 1
            elif j < n and pattern[j] == "{":
                end = pattern.find("}", j)
                if end != -1 and _QUANT_BODY_RE.fullmatch(pattern[j + 1:end]):
                    quantified, end_pos = True, end + 1
            if quantified and inner:
                return True
            if stack:
                stack[-1] = stack[-1] or inner or quantified
            i = end_pos
            continue
        if ch in "*+":
            if stack:
                stack[-1] = True
            i += 1
            continue
        if ch == "?":
            prev = pattern[i - 1] if i > 0 else ""
            if prev not in ("(", "*", "+", "?", "}") and stack:
                stack[-1] = True
            i += 1
            continue
        if ch == "{":
            end = pattern.find("}", i)
            if end != -1 and _QUANT_BODY_RE.fullmatch(pattern[i + 1:end]):
                if stack:
                    stack[-1] = True
                i = end + 1
                continue
        i += 1
    return False


def _pattern_problem(pattern: Any) -> Optional[str]:
    """pattern 声明的静态校验（类型 / 长度 / 可编译 / ReDoS 静态检查）→ 错误文本。"""
    if not isinstance(pattern, str):
        return "pattern 必须是字符串"
    if len(pattern) > _PATTERN_MAX_CHARS:
        return f"pattern 不能超过 {_PATTERN_MAX_CHARS} 个字符"
    try:
        re.compile(pattern)
    except re.error as exc:
        return f"pattern 不是合法的正则表达式（{exc}）"
    if _pattern_has_backref(pattern):
        return "pattern 不能包含反向引用（ReDoS 风险）"
    if _pattern_has_nested_quantifier(pattern):
        return "pattern 不能包含嵌套量词（如 (a+)+，ReDoS 风险）"
    return None

# 下面三个工具描述是喂给模型的规则（不是普通注释）：改措辞属于行为变更，
# 必须跑 scripts/prompt_compare.py 做 A/B 回归（回复长度 / 句数 / 工具调用率），
# 并同步更新测试锚点；测试只断言关键锚点，不锁死整段文案。
REMEMBER_TOOL = ToolSchema(
    name=TOOL_REMEMBER,
    description=("把值得记住的事写进记忆卡。只在确实值得记时才调用（玩家说的重要信息、"
                 "承诺、长期偏好、发生过的关键事件）；寒暄和废话不要记。"
                 "只记玩家明说的话和确实发生过的事，不要记你自己的猜测、推断或对玩家的评价。"
                 "怀疑同一件事已经记过时，先 recall 确认，再用 `replaces` 填它方括号里的编号"
                 "来更新，不要重复记。"),
    parameters={
        "properties": {
            "content": {"type": "string", "description": "要记住的事，一句话写清关键事实"},
            "importance": {"type": "integer",
                           "description": "重要性 0-9，由你此刻判断（8 以上 = 玩家的正事/长期要求）"},
            "category": {"type": "string",
                         "description": "分类，例如 preference / event / promise"},
            "replaces": {"type": "string",
                         "description": "要更新的旧记忆编号（方括号里的 6 位字符）；没有就不填"},
        },
        "required": ["content"],
    },
    category="memory",
)

RECALL_TOOL = ToolSchema(
    name=TOOL_RECALL,
    description=("回忆与此前对话、事件有关的记忆。需要确认细节或想不起来时调用，"
                 "返回按相关度排序的原始记忆条目。"),
    parameters={
        "properties": {
            "query": {"type": "string", "description": "要回忆的关键词或问题"},
        },
        "required": ["query"],
    },
    category="memory",
)

PLAYER_LOG_TOOL = ToolSchema(
    name=TOOL_CHECK_LOG,
    description=("查你亲眼看到或公开的玩家行为记录。只在话题涉及「玩家做过什么」、"
                 "或想判断玩家为人时才查；日常寒暄别查。你只能想起自己亲眼看到"
                 "的事和公开发生的事，看不到的不会出现在结果里。"
                 "查记录这件事不要对玩家说出来。"),
    parameters={
        "properties": {
            "keyword": {"type": "string",
                        "description": "关键词（匹配行为类型/短名/描述的子串）；没有就不填"},
            "minutes": {"type": "integer",
                        "description": "只看最近多少分钟内的记录；不填看全部"},
            "limit": {"type": "integer",
                      "description": "最多返回几条（默认 8，最多 20）"},
        },
        "required": [],
    },
    category="log",
)


def tool_def_name(definition: Any) -> str:
    """OpenAI 工具定义（`{type, function: {name, ...}}`）→ 工具名；缺字段 / 形状不对 → ""。"""
    if not isinstance(definition, dict):
        return ""
    function = definition.get("function")
    if not isinstance(function, dict):
        return ""
    return str(function.get("name") or "")


def is_player_log_tool(name: str) -> bool:
    """check_player_log（玩家行为记录查询，服务端保留工具，只读）。"""
    return name == TOOL_CHECK_LOG


def action_desc(action: Any) -> str:
    """动作级描述的单一来源：只认 `description`（非空字符串）；缺失/非法 → 空串。

    报到校验（server）与工具定义（action_tool_schema）都走这里，不各写一份判断。
    """
    if not isinstance(action, dict):
        return ""
    value = action.get("description")
    return value if isinstance(value, str) and value.strip() else ""


def check_param_spec(value: Any, path: str = ""
                     ) -> Tuple[Optional[str], List[Dict[str, str]]]:
    """params 值的形态校验（报到端点用）→ (非法原因文本, warnings)；原因 None = 合法。

    运行时宽容、开发期严格（见 docs/spec/protocol.md §2.1）：
      · 未知键 → 忽略 + 告警 unknown_key（x- 开头的键静默忽略）
      · 可选键写 null → 视为未提供（type: null → 默认 string）
      · 约束写在不适用的类型上（minimum / maximum / exclusiveMinimum / exclusiveMaximum
        对非数值；minLength / maxLength / pattern 对非字符串）→ 忽略 + 告警 bound_ignored
    仍然 400 的（响亮失败）：
      · 老字符串写法 / 非对象 / desc 别名
      · type 非小写四选一（非 null）、enum / examples 非数组、description 非字符串、
        边界非有限数值、minLength / maxLength 非非负整数、optional 非布尔
      · pattern 非字符串 / 超过 200 字符 / 不能编译 / 含反向引用或嵌套量词（ReDoS 防护）
    """
    if isinstance(value, str):
        return ("老字符串写法已移除，请改为对象（例如 "
                + json.dumps({"type": "string", "description": value},
                             ensure_ascii=False) + "）"), []
    if not isinstance(value, dict):
        return '必须是对象（例如 {"type": "string", "description": "说明"}）', []
    if "desc" in value:
        ptype = value.get("type")
        if not isinstance(ptype, str) or ptype not in _PARAM_TYPES:
            ptype = "string"
        return ("desc 别名已移除，请改用 description（例如 "
                + json.dumps({"type": ptype, "description": "说明"},
                             ensure_ascii=False) + "）"), []
    warnings: List[Dict[str, str]] = []
    warnings.extend(unknown_key_warnings(
        value, PARAM_SPEC_KEYS, prefix=path, hint=f"允许的键：{_PARAM_KEYS_TEXT}"))
    raw_type = value.get("type")
    if raw_type is None:
        ptype = "string"
    elif not isinstance(raw_type, str) or raw_type not in _PARAM_TYPES:
        return ("type 必须是 string / integer / number / boolean（小写；不写默认 string）",
                warnings)
    else:
        ptype = raw_type
    if value.get("enum") is not None and not isinstance(value["enum"], list):
        return "enum 必须是数组", warnings
    if value.get("description") is not None and not isinstance(value["description"], str):
        return "description 必须是字符串", warnings
    if value.get("examples") is not None and not isinstance(value["examples"], list):
        return "examples 必须是数组", warnings
    for key in ("minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum"):
        bound = value.get(key)
        if bound is None:
            continue
        if not _is_finite_number(bound):
            return f"{key} 必须是数值", warnings
        if ptype not in ("integer", "number"):
            warnings.append(make_warning(
                CODE_BOUND_IGNORED, join_path(path, key),
                f"{key} 对 {ptype} 类型参数无效，已忽略"))
    lengths: Dict[str, int] = {}
    for key in ("minLength", "maxLength"):
        raw_len = value.get(key)
        if raw_len is None:
            continue
        if not _is_nonneg_int(raw_len):
            return f"{key} 必须是非负整数", warnings
        if ptype != "string":
            warnings.append(make_warning(
                CODE_BOUND_IGNORED, join_path(path, key),
                f"{key} 对 {ptype} 类型参数无效，已忽略"))
        else:
            lengths[key] = raw_len
    if (ptype == "string" and "minLength" in lengths and "maxLength" in lengths
            and lengths["minLength"] > lengths["maxLength"]):
        warnings.append(make_warning(
            CODE_BOUND_IGNORED, join_path(path, "minLength"),
            "minLength 大于 maxLength，两者已忽略"))
    raw_pattern = value.get("pattern")
    if raw_pattern is not None:
        problem = _pattern_problem(raw_pattern)
        if problem:
            return problem, warnings
        if ptype != "string":
            warnings.append(make_warning(
                CODE_BOUND_IGNORED, join_path(path, "pattern"),
                f"pattern 对 {ptype} 类型参数无效，已忽略"))
    if value.get("optional") is not None and not isinstance(value["optional"], bool):
        return "optional 必须是布尔值", warnings
    return None, warnings


def param_spec_error(value: Any) -> Optional[str]:
    """只要错误文本的兼容包装（报到端点用 check_param_spec 同时拿 warnings）。"""
    return check_param_spec(value)[0]


def _parse_param_spec(value: Any) -> Tuple[Dict[str, Any], bool]:
    """params 值 → (schema 属性, 是否必填)。只认对象写法（非对象按空对象兜底）。

    对象写法归一为 JSON Schema 子集，键序固定：
      type → description → enum → default → examples
           → minLength → maxLength → pattern
           → minimum → exclusiveMinimum → maximum → exclusiveMaximum
    未声明的键不出现；只认 `description`（desc 别名已移除）；
    optional 真 = 不进 required。
    可选键写 null 视为未提供；约束只对适用的类型生效（写在不适用的类型上忽略，
    不进工具定义）；default / examples 只是给模型参考的注解，不改变 required。
    """
    if not isinstance(value, dict):
        value = {}
    raw_type = value.get("type")
    ptype = raw_type if isinstance(raw_type, str) and raw_type in _PARAM_TYPES else "string"
    prop: Dict[str, Any] = {"type": ptype}
    desc = value.get("description")
    if isinstance(desc, str) and desc.strip():
        prop["description"] = desc
    enum = value.get("enum")
    if isinstance(enum, list) and enum:
        prop["enum"] = list(enum)
    if value.get("default") is not None:
        prop["default"] = value["default"]
    examples = value.get("examples")
    if isinstance(examples, list) and examples:
        prop["examples"] = list(examples)
    if ptype == "string":
        min_len = value.get("minLength")
        max_len = value.get("maxLength")
        valid_min = _is_nonneg_int(min_len)
        valid_max = _is_nonneg_int(max_len)
        if valid_min and valid_max and min_len > max_len:
            valid_min = valid_max = False        # 矛盾组合：忽略两者（与 check_param_spec 同口径）
        if valid_min:
            prop["minLength"] = min_len
        if valid_max:
            prop["maxLength"] = max_len
        pattern = value.get("pattern")
        if isinstance(pattern, str) and _pattern_problem(pattern) is None:
            prop["pattern"] = pattern
    if ptype in ("integer", "number"):
        for key in ("minimum", "exclusiveMinimum", "maximum", "exclusiveMaximum"):
            bound = value.get(key)
            if _is_finite_number(bound):
                prop[key] = bound
    return prop, not bool(value.get("optional"))


def action_tool_schema(action: Dict[str, Any]) -> ToolSchema:
    """把 mod 声明的动作变成工具定义（只认 /api/capabilities 报上来的动作）。

    描述只认 `description`。params 的值统一是对象
    `{type, description, enum, minimum, maximum, optional, default, examples,
      minLength, maxLength, pattern, exclusiveMinimum, exclusiveMaximum}`
    （optional 的不进 required，其余键按 JSON Schema 子集写进 schema；不加
    additionalProperties，个别网关不认）。动作级 `timeout_seconds` 不写进工具定义。
    """
    params = action.get("params") or {}
    if not isinstance(params, dict):
        params = {}
    properties: Dict[str, Any] = {}
    required: List[str] = []
    for key, spec in params.items():
        prop, is_required = _parse_param_spec(spec)
        properties[str(key)] = prop
        if is_required:
            required.append(str(key))
    return ToolSchema(
        name=str(action.get("name", "")),
        description=action_desc(action),
        parameters={"properties": properties, "required": required},
        category="action",
    )


def declared_action_names(capabilities: Optional[List[dict]]) -> List[str]:
    """声明过的动作名（保留字除外）。"""
    names = []
    for action in capabilities or []:
        name = str((action or {}).get("name", "")).strip()
        if name and name not in _RESERVED_TOOLS:
            names.append(name)
    return names


def is_action_tool(name: str, capabilities: Optional[List[dict]]) -> bool:
    """该工具名是不是 mod 声明过的动作。"""
    return name in declared_action_names(capabilities)


def is_silent_tool(name: str) -> bool:
    """静默工具：调用完不必再让模型补台词（目前只有 remember）。

    收尾判断用它区分"顺手记一笔"（可提前收尾）与要出结果的调用
    （recall / 动作，照常继续多轮）。
    """
    return name in _SILENT_TOOLS


def find_action(name: str, capabilities: Optional[List[dict]]) -> Optional[Dict[str, Any]]:
    """按名字取 mod 声明的动作定义（validate_action_args 拿它当校验依据）；没声明 → None。"""
    for action in capabilities or []:
        if str((action or {}).get("name", "")).strip() == name:
            return action
    return None


def build_tool_definitions(capabilities: Optional[List[dict]] = None,
                          include_player_log: bool = False) -> List[dict]:
    """组装进 LLM 上下文的工具数组：remember + recall (+ check_player_log) + 声明过的动作。

    固定顺序（remember / recall 恒在前，check_player_log 紧随 recall、动作之前，
    动作按名排序）让工具定义前缀稳定，同一套能力反复出现时利于前缀缓存。
    capabilities 为空（mod 离线 / 未报到 / 没给执行接口）→ 只给记忆工具（不给动作工具）。
    include_player_log 由调用方（turn 装配段）按 events.digest_info 的可见性决定 ——
    该 NPC 没有任何可见玩家行为时不带查询工具。
    多 mod 时动作条目已由 Registry 起好不重名的工具名（`mod__action`）；
    这里仍按 name 去重（同名取先声明的，白名单口径）。
    """
    tools = [REMEMBER_TOOL.to_openai_function(), RECALL_TOOL.to_openai_function()]
    if include_player_log:
        tools.append(PLAYER_LOG_TOOL.to_openai_function())
    declared: Dict[str, Dict[str, Any]] = {}
    for action in capabilities or []:
        name = str((action or {}).get("name", "")).strip()
        if name and name not in _RESERVED_TOOLS and name not in declared:
            declared[name] = action          # 同名取先声明的（白名单口径）
    for name in sorted(declared):
        tools.append(action_tool_schema(declared[name]).to_openai_function())
    return tools


# ── 执行前的参数校验──────────────────────────────────
# 开关 NPC_VALIDATE_ACTION_ARGS（现读可热切，默认开）：
#   · 缺必填、类型不符、不在枚举内、越出声明边界（minimum / maximum /
#     exclusiveMinimum / exclusiveMaximum）、字符串长度（minLength / maxLength）或
#     pattern 不匹配 → 不下发给 mod，回灌错误让模型重发
#   · integer / number / boolean 接受可无损转换的字符串并转型
#   · string 接受数字（3 → "3"、2.5 → "2.5"）；bool 与其他类型仍拒绝
#   · 未声明的多余参数丢弃并记警告，不拒绝
#   · default / examples 只是给模型看的注解：大脑不替 mod 自动补默认值，
#     模型没填的可选参数照样不出现在下发给 mod 的 params 里

def validate_action_args(action: Dict[str, Any],
                         args: Dict[str, Any]) -> Tuple[Dict[str, Any], Optional[str]]:
    """按声明校验并转型工具参数 → (清洗后的参数, 错误文本)；错误文本 None = 合法。

    失败时错误文本给模型重发（调用方据此不调 execute_url）；成功时多余参数已丢弃、
    字符串已按声明转型。
    """
    params = action.get("params") or {}
    if not isinstance(params, dict):
        params = {}
    raw = args if isinstance(args, dict) else {}
    for key in raw:
        if key not in params:
            log.warning("action_args_extra_dropped", action=str(action.get("name", "")),
                        param=str(key)[:40])
    cleaned: Dict[str, Any] = {}
    errors: List[str] = []
    for key, spec in params.items():
        prop, required = _parse_param_spec(spec)
        if key not in raw or raw[key] is None:
            if required:
                errors.append(f"缺少必填参数 {key}")
            continue
        value, err = _coerce_arg(raw[key], prop, str(key))
        if err:
            errors.append(err)
        else:
            cleaned[key] = value
    return (cleaned, None) if not errors else (raw, "；".join(errors))


def _coerce_arg(value: Any, prop: Dict[str, Any], key: str) -> Tuple[Any, Optional[str]]:
    """单个参数按声明的 type / enum / 边界 / 长度 / pattern 校验并转型 → (值, 错误)。"""
    ptype = prop.get("type", "string")
    out: Any
    if ptype == "string":
        # string 参数收到数字（`note: 3`）时无损转字符串，别为这个多花一轮。
        # bool 仍拒绝 —— 它是 int 的子类，转成 "True" 语义不明；其余类型照旧拒绝。
        if isinstance(value, bool):
            return None, f"参数 {key} 必须是字符串"
        if isinstance(value, str):
            out = value
        elif isinstance(value, int):
            out = str(value)
        elif isinstance(value, float) and math.isfinite(value):
            out = str(value)
        else:
            return None, f"参数 {key} 必须是字符串"
    elif ptype == "integer":
        out = _as_integer(value)
        if out is None:
            return None, f"参数 {key} 必须是整数"
    elif ptype == "number":
        out = _as_number(value)
        if out is None:
            return None, f"参数 {key} 必须是数字"
    else:                                       # boolean
        out = _as_boolean(value)
        if out is None:
            return None, f"参数 {key} 必须是布尔值"
    if ptype == "string":
        min_len = prop.get("minLength")
        if _is_nonneg_int(min_len) and len(out) < min_len:
            return None, f"参数 {key} 长度不能小于 {min_len}"
        max_len = prop.get("maxLength")
        if _is_nonneg_int(max_len) and len(out) > max_len:
            return None, f"参数 {key} 长度不能大于 {max_len}"
        pattern = prop.get("pattern")
        if isinstance(pattern, str):
            # ReDoS 防护：被匹配值限长（超过直接判不通过），再用 fullmatch 整串匹配
            if len(out) > _PATTERN_VALUE_MAX_CHARS:
                return None, f"参数 {key} 超过 {_PATTERN_VALUE_MAX_CHARS} 字符，无法校验格式"
            try:
                matched = re.fullmatch(pattern, out) is not None
            except re.error:
                matched = True                  # 非法 pattern 声明期已拦截；此处不拦合法调用
            if not matched:
                return None, f"参数 {key} 格式不合法"
    if ptype in ("integer", "number"):
        # 数值边界只在转型之后比较（"5" 先转 5 再判边界）；非数值类型上的边界
        # 已在声明期忽略，不在这里比较。
        minimum = prop.get("minimum")
        if _is_finite_number(minimum) and out < minimum:
            return None, f"参数 {key} 不能小于 {minimum}"
        exclusive_min = prop.get("exclusiveMinimum")
        if _is_finite_number(exclusive_min) and out <= exclusive_min:
            return None, f"参数 {key} 必须大于 {exclusive_min}"
        maximum = prop.get("maximum")
        if _is_finite_number(maximum) and out > maximum:
            return None, f"参数 {key} 不能大于 {maximum}"
        exclusive_max = prop.get("exclusiveMaximum")
        if _is_finite_number(exclusive_max) and out >= exclusive_max:
            return None, f"参数 {key} 必须小于 {exclusive_max}"
    enum = prop.get("enum")
    if isinstance(enum, list) and enum and out not in enum:
        return None, f"参数 {key} 不在允许的取值内"
    return out, None


def _as_integer(value: Any) -> Optional[int]:
    """→ 整数（bool 不算；浮点/字符串仅无损可转时转）。"""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value) if value.is_integer() else None
    if isinstance(value, str):
        text = value.strip()
        try:
            return int(text)
        except ValueError:
            pass
        try:
            number = float(text)
        except ValueError:
            return None
        return int(number) if number.is_integer() else None
    return None


def _as_number(value: Any) -> Optional[float]:
    """→ 数字（bool 不算；拒收 nan / inf）。"""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, str):
        try:
            number = float(value.strip())
        except ValueError:
            return None
        return number if math.isfinite(number) else None
    return None


def _as_boolean(value: Any) -> Optional[bool]:
    """→ 布尔（字符串只认 true / false —— 无损可转的那两个）。"""
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        text = value.strip().lower()
        if text == "true":
            return True
        if text == "false":
            return False
    return None


# ── check_player_log（玩家行为记录查询：只读，不改任何状态）─────

def _run_check_player_log(args: Dict[str, Any], npc_id: str, started: float,
                          store_dir: Optional[Path], game: Optional[str] = None,
                          save_id: str = events.DEFAULT_SAVE_ID) -> ToolResult:
    """执行查询：keyword/minutes/limit 可选；只返回对该 NPC 可见的行（SQL 过滤）。

    game / save_id 由服务端传入（不暴露给模型）；NPC_PLAYER_LOG 关闭 → 明确错误，
    任何硬调用都不能绕过开关读取数据。
    查询失败 → 明确错误且不修改数据（只读，天然不改）。
    """
    def fail(error: str) -> ToolResult:
        return _result(TOOL_CHECK_LOG, ToolResultStatus.ERROR, error=error, started=started)

    if not config.player_log_enabled():
        return fail("玩家行为记录查询未开启")
    keyword = args.get("keyword")
    if keyword is not None and not isinstance(keyword, str):
        return fail("keyword 必须是字符串")
    keyword = keyword.strip() if isinstance(keyword, str) else None
    minutes: Optional[int] = None
    if args.get("minutes") is not None:
        minutes = _as_integer(args.get("minutes"))
        if minutes is None or minutes < 1:
            return fail("minutes 必须是正整数")
    limit = 8
    if args.get("limit") is not None:
        limit = _as_integer(args.get("limit"))
        if limit is None or limit < 1:
            return fail("limit 必须是正整数")
    limit = min(20, limit)                    # 上限 20
    try:
        rows, total = events.visible_acts(npc_id, keyword=keyword or None, minutes=minutes,
                                          limit=limit, store_dir=store_dir,
                                          game=game, save_id=save_id)
    except Exception as exc:                  # 查询失败不改数据，回明确错误
        log.warning("player_log_query_failed", npc_id=npc_id, error=type(exc).__name__)
        return fail(f"查询玩家行为记录失败（{type(exc).__name__}）")
    data = events.format_log_lines(rows, total - len(rows))
    log.debug("player_log_queried", npc_id=npc_id, hits=len(rows), total=total)
    return _result(TOOL_CHECK_LOG, ToolResultStatus.SUCCESS, data=data, started=started)


def run_tool(name: str, args: Dict[str, Any], npc_id: str,
             capabilities: Optional[List[dict]] = None,
             top_k: int = 5,
             synonyms: Optional[Dict[str, Any]] = None,
             store_dir: Optional[Path] = None,
             game: Optional[str] = None,
             save_id: str = events.DEFAULT_SAVE_ID) -> ToolResult:
    """执行一次**非动作**工具调用（server 侧只把记忆/查询工具送到这里）。

    remember / recall / check_player_log 由本模块执行；动作工具走 server 的
    同步转发（协议 §3），误送进来只返回 REJECTED；未知工具返回 ERROR（不抛异常）。
    game / save_id 供 check_player_log 做归属过滤（服务端传入，不进工具定义）。
    """
    started = time.perf_counter()
    args = args if isinstance(args, dict) else {}

    if name == TOOL_REMEMBER:
        content = args.get("content")
        if not isinstance(content, str) or not content.strip():
            return _result(name, ToolResultStatus.ERROR, error="remember 缺少 content", started=started)
        # importance / category 仅在模型显式给了才传（replaces 更新时没给就保留原值）
        extra: Dict[str, Any] = {}
        if args.get("importance") is not None:
            extra["importance"] = _as_importance(args.get("importance"))
        raw_cat = args.get("category")
        if isinstance(raw_cat, str) and raw_cat.strip():
            extra["category"] = raw_cat
        raw_rep = args.get("replaces")
        replaces = raw_rep.strip() if isinstance(raw_rep, str) and raw_rep.strip() else None
        entry, updated = memory.remember_entry(npc_id, content, replaces=replaces,
                                               store_dir=store_dir, origin="player",
                                               **extra)
        if updated:
            data = "已更新旧记忆"
        elif replaces:
            data = (f"没找到要更新的旧记忆，已当新记忆记下（重要性 {entry['importance']}）")
        else:
            data = f"已记住（重要性 {entry['importance']}）"
        return _result(name, ToolResultStatus.SUCCESS, data=data, started=started)

    if name == TOOL_RECALL:
        query = args.get("query")
        if not isinstance(query, str) or not query.strip():
            return _result(name, ToolResultStatus.ERROR, error="recall 缺少 query", started=started)
        entries = memory.retrieve(npc_id, query, top_k=top_k, synonyms=synonyms,
                                  store_dir=store_dir)
        log.debug("recall_done", npc_id=npc_id, hits=len(entries))
        return _result(name, ToolResultStatus.SUCCESS,
                       data=memory.format_for_context(entries), started=started)

    if name == TOOL_CHECK_LOG:
        return _run_check_player_log(args, npc_id, started, store_dir, game, save_id)

    if is_action_tool(name, capabilities):
        # 动作执行由 server 同步转发 mod 的 execute_url（协议 §3）；本模块不碰 HTTP
        return _result(name, ToolResultStatus.REJECTED,
                       error="动作由 server 转发给 mod 执行，本模块不代劳", started=started)

    return _result(name, ToolResultStatus.ERROR, error=f"未知工具: {name}", started=started)


def _as_importance(raw: Any) -> int:
    if isinstance(raw, bool) or not isinstance(raw, (int, float, str)):
        return memory.DEFAULT_IMPORTANCE
    try:
        return max(0, min(9, int(float(raw))))
    except (TypeError, ValueError):
        return memory.DEFAULT_IMPORTANCE


def _result(name: str, status: ToolResultStatus, data: Any = None,
            error: Optional[str] = None, started: float = 0.0) -> ToolResult:
    return ToolResult(
        tool=name,
        status=status,
        data=data,
        error=error,
        duration_ms=(time.perf_counter() - started) * 1000.0,
    )
