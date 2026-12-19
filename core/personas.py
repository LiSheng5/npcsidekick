"""角色卡：读取 / 枚举 / 编译系统提示词（游戏面与控制台共用的唯一实现）。

约定：
  · 目录由调用方传入 —— 本模块不持有全局路径，也不知道 HTTP 是什么
  · `_` 开头的文件是模板/说明一类非 NPC 文件，不算角色（枚举跳过，读写入口也拒绝）
  · 读取失败统一抛 `PersonaError`（消息已含路径，可直接给用户看）：
    游戏面转 400、控制台按 `missing` 转 404

调用方：`server.py`（游戏面）、`console_api.py`（控制台）、`turn.py`（提示词与规则回复）。
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List

from core.paths import valid_npc_id


class PersonaError(Exception):
    """角色卡读不了：缺文件 / JSON 坏 / 文件读不动（权限/坏编码）/ 不是 JSON 对象。

    `missing` 供调用方区分"没有这张卡"（控制台回 404）与"卡坏了"（回 400）。
    """

    def __init__(self, message: str, *, missing: bool = False) -> None:
        super().__init__(message)
        self.missing = missing


def valid_persona_id(npc_id: str) -> bool:
    """角色卡 id：合法 npc_id 且不以 `_` 开头（`_` 是模板/说明/备份的保留前缀）。"""
    return valid_npc_id(npc_id) and not npc_id.startswith("_")


def require_persona_id(npc_id: str) -> str:
    """合法角色卡 id → 原样返回；非法（穿越企图 / `_` 开头）→ ValueError。"""
    if not valid_persona_id(npc_id):
        raise ValueError(f"非法的 NPC id: {npc_id!r}")
    return npc_id


def persona_path(persona_dir: Path, npc_id: str) -> Path:
    """一张角色卡的路径（不做存在性检查）；npc_id 非法或 `_` 开头 → ValueError。"""
    return persona_dir / f"{require_persona_id(npc_id)}.json"


def persona_files(persona_dir: Path) -> List[Path]:
    """目录里的角色卡文件（`_` 开头的不算），按文件名排序。"""
    if not persona_dir.exists():
        return []
    return sorted(p for p in persona_dir.glob("*.json") if not p.name.startswith("_"))


def persona_ids(persona_dir: Path) -> List[str]:
    """目录里的角色卡 id（`_` 开头的模板/备份/说明不算）。"""
    return [path.stem for path in persona_files(persona_dir)]


def read_persona(path: Path) -> Dict[str, Any]:
    """读一张角色卡；缺文件 / JSON 坏 / 读不动（权限/坏编码）/ 不是对象 → `PersonaError`。"""
    if not path.exists():
        raise PersonaError(f"未找到 NPC 角色卡: {path}", missing=True)
    try:
        data = json.loads(path.read_text("utf-8"))
    except json.JSONDecodeError as exc:
        raise PersonaError(f"角色卡 JSON 损坏: {path} ({exc})") from exc
    except (OSError, UnicodeDecodeError) as exc:
        raise PersonaError(f"角色卡读不了: {path} ({exc})") from exc
    if not isinstance(data, dict):
        raise PersonaError(f"角色卡必须是 JSON 对象: {path}")
    return data


def _profile_text(persona: Dict[str, Any]) -> str:
    """自由人设文本（`profile` 字段）：字符串原样；字符串列表按行拼。其它类型当没写。"""
    raw = persona.get("profile")
    if isinstance(raw, str):
        return raw.strip()
    if isinstance(raw, list):
        return "\n".join(str(item).strip() for item in raw if str(item).strip()).strip()
    return ""


def persona_blurb(persona: Dict[str, Any]) -> str:
    """一句话简介（控制台列表/关系网展示用，不进提示词）：优先 identity，其次 profile 首行。"""
    identity = str(persona.get("identity") or "").strip()
    if identity:
        return identity
    profile = _profile_text(persona)
    return profile.splitlines()[0].strip() if profile else ""


# 规矩段：整场不变的固定层，措辞在这里集中维护（scripts/prompt_compare.py 靠「规矩:」切分）。
# 现行 6 条：输出形式 / 台词与工具同轮给出 / 工具结果是事实 / 事实接地与 recall /
# 台词长度与【最近发生】状态 / 资料缺失不编造。含运行时锚点（recall、【最近发生】、
# 进行中/待确认），别再删。
# 注意：这是喂给模型的规则，不是普通注释 —— 改措辞属于行为变更，必须跑
# scripts/prompt_compare.py 做 A/B 回归（对比回复长度、句数、工具调用率），并同步更新
# 测试锚点；单元测试只断言锚点存在，不锁死整段文案。
_RULES = """规矩:
1. 只输出角色说的话（台词），不写旁白或舞台说明，也不要提“调用工具/函数/参数”。
2. 决定要做一件事，就在这一次回复里把台词和工具调用一起给出来：先说台词，紧接着调工具。只说“我去煮饭”“拿去吧”却不调工具，等于没做。不想做、不该做或做不到就别调工具，直接用台词回绝。
3. 工具返回的结果就是事实。说不说收尾也由你判断：台词已经说清了就直接结束；只有结果和台词说的不一样（没做成、做失败了）才补一句说明。
4. 只说上文里有的事实；不知道就说不知道，绝不编造。涉及往事或答应过的事，先 recall 查记忆，查到就按原文回答。
5. 台词要短：一到三句，别长篇大论。【最近发生】里标“进行中/待确认”的事还没有结果：别重复下达，也别说成已经做成了。
6. 上文资料里没有的细节（谁在场、发生了什么、昨晚/刚才怎么样）直接说不知道或没看见，别顺着玩家的话或气氛往下编。"""

# 人设三字段的标签（标签式而不是"你是{identity}。"：第一人称/第三人称都写得下，不会拼出病句）
_PERSONA_FIELDS = (("identity", "身份"), ("personality", "性格"), ("speech_style", "说话风格"))


def build_system_prompt(persona: Dict[str, Any]) -> str:
    """角色卡 JSON 编译成系统提示词（人设段 + 规矩段，含"查不到就说不知道"的接地要求）。

    人设段两种写法，二选一：
      · 写了 `profile`（自由文本）→ **原样注入**，其余 identity/personality/speech_style/
        voice_samples/taboos 全部忽略 —— 玩家想怎么写就怎么写；
      · 没写 `profile` → 按老字段拼（标签式），老卡 100% 兼容，不用迁移。

    观测不进这里（system 是整场不变的固定层，利于前缀缓存）——
    游戏观测由 context.assemble 放进最后一条 user 的【当前情况】块。
    """
    profile = _profile_text(persona)
    lines: List[str] = []
    if profile:
        lines.append(profile)
    else:
        for key, label in _PERSONA_FIELDS:
            value = str(persona.get(key) or "").strip()
            if value:
                lines.append(f"{label}：{value}")
        samples = persona.get("voice_samples") or []
        if isinstance(samples, list) and samples:
            lines.append("你说过的台词（语气和用词严格按这些来）:")
            lines.extend(f"- 「{s}」" for s in samples)
        taboos = persona.get("taboos") or []
        if isinstance(taboos, list) and taboos:
            lines.append("禁忌（绝不会做、也不会说）:")
            lines.extend(f"- {t}" for t in taboos)
        if not lines:                      # 一张完全空白的卡也给个身份，别让模型裸奔
            lines.append("你是一个游戏角色。")
    lines.append(_RULES)
    return "\n".join(lines)


def rule_reply(persona: Dict[str, Any], message: str) -> str:
    """LLM 不可用时的规则回复（按角色卡 rules.replies 的关键词命中，兜底用 rules.fallback）。

    角色卡字段类型写错（如 `rules` 写成字符串/数组）不崩：当没写处理，回默认「……」。
    """
    rules = persona.get("rules")
    if not isinstance(rules, dict):
        rules = {}
    replies = rules.get("replies") or {}
    if isinstance(replies, dict):
        for keyword, reply in replies.items():
            if keyword and keyword in message:
                return str(reply)
    fallback = rules.get("fallback")
    return str(fallback) if fallback else "……"
