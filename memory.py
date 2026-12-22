"""记忆卡 — 条目 + 相关度检索。

记忆卡的写入口有三条：remember 工具（remember_entry）、控制台的条目级增删改
（add_entry / update_entry / delete_entry）、人工手改 JSON 文件。本模块不开别的写通道。
动作结果不写卡（约定见 docs/spec/protocol.md §3.3）：只作为工具消息回到本轮上下文。

存储格式：store/{id}_memory.json —— JSON 条目列表，可直接手改。
条目: {id, content, importance, category, created_at}
  · id 用 uuid
  · 缺字段的条目按默认值归一化（手改记忆卡仍会遇到）
  · 可选 origin（只读标记）：seed / player / imported —— 缺省不写该键；
    只有 remember 工具写入的新条目标 origin="player"，控制台手工新增留空。
    读卡保留一切未知字段，origin 不经 update_entry 修改。
"""
from __future__ import annotations

import json
import os
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from core.config_flags import env_float
from core.logging_config import log
from core.paths import require_npc_id, resolve_store

# ── recall 检索参数（相关度门槛 + 排序权重）──
RECALL_MIN_REL = 0.2        # 环境变量 NPC_MEM_RECALL_MIN_REL，现读可热切
_W_REL, _W_IMP = 1.0, 0.3   # 排序权重：相关度为主、重要度为辅

# 条目短编号（id 前 6 位）：模型用它填 remember 的 replaces
_SHORT_ID_LEN = 6

DEFAULT_IMPORTANCE = 5
DEFAULT_CATEGORY = "general"

# 来源标记（只读可选字段 origin）：种子分享 / 玩家互动记住 / 外部导入。
# 只约束写入入口；读卡照旧保留一切未知字段（手改的卡不因取值未知而读不了）。
ORIGINS = ("seed", "player", "imported")

# 写入口硬闸：category == "action"（旧版动作结果卡）不再接受写入。
REJECTED_CATEGORY = "action"

# "参数未显式传入"哨兵（与显式传默认值区分开，remember_entry 用）
_UNSET: Any = object()

# ── 分词（jieba 是可选依赖，缺失时自动降级到内置切词）──────
try:                                    # pragma: no cover - 取决于环境
    import jieba  # type: ignore
except ImportError:                     # pragma: no cover
    jieba = None  # type: ignore

_PUNCT = "，。？！、；：,.;:!? \t\r\n（）()「」『』\"'“”‘’—…·/\\"


def _runs_of(segment: str) -> List[Tuple[str, str]]:
    """把一段文本切成连续的同类片段：("ascii", 字母数字串) / ("cjk", 连续非 ASCII 字符)。

    规则：ASCII 字母数字归为 ("ascii", …)，其余非 ASCII 字符归为 ("cjk", …)；
    其它 ASCII 标点/符号充当分隔符并丢弃（中文标点在 `_tokenize` 里已先换成空格）。
    返回值如 `"AI助手v2"` → `[("ascii", "AI"), ("cjk", "助手"), ("ascii", "v2")]`。
    """
    runs: List[Tuple[str, str]] = []
    kind = ""
    buf = ""
    for ch in segment:
        if ch.isascii() and ch.isalnum():
            ch_kind = "ascii"
        elif not ch.isascii():
            ch_kind = "cjk"
        else:
            ch_kind = ""
        if not ch_kind:                 # 标点/符号：收束当前片段
            if buf:
                runs.append((kind, buf))
                buf = ""
            continue
        if ch_kind == kind:
            buf += ch
        else:
            if buf:
                runs.append((kind, buf))
            kind, buf = ch_kind, ch
    if buf:
        runs.append((kind, buf))
    return runs


def _fallback_tokens(text: str) -> List[str]:
    """没装 jieba 时的兜底切词：按空白切段后——
    连续的 ASCII 字母数字当一个词，连续的中日韩字符取字二元组
    （长度 1 的片段保留该单字）。
    """
    tokens: List[str] = []
    for seg in text.split():
        for kind, chunk in _runs_of(seg):
            if kind == "ascii" or len(chunk) == 1:
                tokens.append(chunk)
            else:
                tokens.extend(chunk[i:i + 2] for i in range(len(chunk) - 1))
    return tokens


def _tokenize(text: str) -> List[str]:
    """中文感知切词：有 jieba 用 jieba，没装用字二元组兜底。"""
    cleaned = text
    for p in _PUNCT:
        cleaned = cleaned.replace(p, " ")
    if jieba is not None:
        return [w.strip() for w in jieba.lcut(cleaned) if w.strip()]
    return _fallback_tokens(cleaned)


# ── 同义词族（声明驱动：由角色卡 entity_synonyms 声明，引擎保持游戏无关）──
# 没有进程级全局表：检索用的同义词表**每次显式传入**（取自该 NPC 的角色卡），
# 多 NPC 并发对话互不污染。


def _normalize_synonyms(synonyms: Optional[Dict[str, Any]]) -> Dict[str, frozenset]:
    """归一同义词表：{规范词: 别名列表/单个别名} → {规范词: frozenset(别名)}。

    声明方自己控制别名粒度（单字别名也会参与子串匹配）—— 引擎不预设游戏词表。
    非法条目跳过；整表不是 dict / 传 None → 空表（等于没有同义词召回）。
    """
    table: Dict[str, frozenset] = {}
    if isinstance(synonyms, dict):
        for canon, aliases in synonyms.items():
            if not isinstance(canon, str) or not canon.strip():
                continue
            if isinstance(aliases, (list, tuple, set, frozenset)):
                words = frozenset(str(a) for a in aliases if str(a).strip())
            elif isinstance(aliases, str):
                words = frozenset({aliases})
            else:
                continue
            if words:
                table[canon.strip()] = words
    return table


def _canonical_terms(text: str, table: Optional[Dict[str, Any]]) -> set:
    """抽取文本命中的规范词（同义词族归一）。table 为空 → 无同义词召回。"""
    if not table or not text:
        return set()
    found = set()
    for canon, aliases in table.items():
        if any(a in text for a in aliases):
            found.add(canon)
    return found


def _relevance_score(content: str, query: str,
                     query_tokens: Optional[List[str]] = None,
                     q_canon: Optional[set] = None,
                     c_canon: Optional[set] = None,
                     table: Optional[Dict[str, Any]] = None) -> float:
    """相关度 = 分词命中比例 + 同义词族命中比例（归一 0~1）。

    table = 本次检索用的同义词表（显式传入）；q_canon / c_canon 没预算时才在这里算。
    """
    tokens = query_tokens if query_tokens is not None else _tokenize(query)
    hit = sum(1 for w in tokens if w in content) / len(tokens) if tokens else 0.0
    if q_canon is None:
        q_canon = _canonical_terms(query, table)
    syn = 0.0
    if q_canon:
        if c_canon is None:
            c_canon = _canonical_terms(content, table)
        syn = len(q_canon & c_canon) / len(q_canon)
    return min(1.0, hit + syn)


# ── 路径与读写 ───────────────────────────────────────────

def card_path(npc_id: str, store_dir: Optional[Path] = None) -> Path:
    """记忆卡路径：store/{id}_memory.json。store_dir=None → 工程默认 store/。

    npc_id 非法（路径穿越企图）→ ValueError。
    """
    return resolve_store(store_dir) / f"{require_npc_id(npc_id)}_memory.json"


def _reject_rejected_category(category: Any) -> None:
    """写入口硬闸：category == "action"（旧版动作结果卡）→ ValueError。"""
    if isinstance(category, str) and category.strip() == REJECTED_CATEGORY:
        raise ValueError(f"category 不能是 {REJECTED_CATEGORY}"
                         f"（旧版动作结果卡已不再写入，动作结果不写记忆卡）")


def _normalize_entry(raw: Any, index: int) -> Dict[str, Any]:
    """归一单条记忆：补 uuid / 缺字段默认值（手改卡会遇到）。"""
    if not isinstance(raw, dict):
        raise ValueError(f"记忆卡第 {index} 条不是 JSON 对象: {type(raw).__name__}")
    content = raw.get("content")
    if not isinstance(content, str) or not content.strip():
        raise ValueError(f"记忆卡第 {index} 条缺少 content")
    entry = dict(raw)
    entry["content"] = content
    eid = raw.get("id")
    entry["id"] = eid if isinstance(eid, str) and eid.strip() else uuid.uuid4().hex
    imp = raw.get("importance", DEFAULT_IMPORTANCE)
    if isinstance(imp, bool) or not isinstance(imp, (int, float)):
        imp = DEFAULT_IMPORTANCE
    entry["importance"] = max(0, min(9, int(imp)))
    cat = raw.get("category")
    entry["category"] = cat if isinstance(cat, str) and cat.strip() else DEFAULT_CATEGORY
    created = raw.get("created_at", time.time())
    if isinstance(created, bool) or not isinstance(created, (int, float)):
        created = time.time()
    entry["created_at"] = float(created)
    return entry


def load_card(npc_id: str, store_dir: Optional[Path] = None) -> List[Dict[str, Any]]:
    """读记忆卡。文件不存在 → 空列表；内容损坏（含非法 UTF-8）→ 响亮失败（ValueError）。"""
    path = card_path(npc_id, store_dir)
    if not path.exists():
        return []
    try:
        data = json.loads(path.read_text("utf-8"))
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise ValueError(f"记忆卡 JSON 损坏，无法解析: {path} ({exc})") from exc
    if not isinstance(data, list):
        raise ValueError(f"记忆卡必须是 JSON 数组: {path}")
    return [_normalize_entry(e, i) for i, e in enumerate(data)]


def save_card(npc_id: str, entries: List[Dict[str, Any]],
              store_dir: Optional[Path] = None) -> None:
    """原子写记忆卡（先写临时文件再替换），保持可手改的缩进格式。"""
    path = card_path(npc_id, store_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(entries, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)


# ── 写入口（remember 工具 / 控制台增删改 / 人工手改 JSON）─

def add_entry(npc_id: str, content: str, importance: int = DEFAULT_IMPORTANCE,
              category: str = DEFAULT_CATEGORY,
              store_dir: Optional[Path] = None,
              origin: Optional[str] = None) -> Dict[str, Any]:
    """记一条记忆（remember 工具 / 人工调用）。importance 0-9。

    origin 缺省（None）→ 不写该键（旧卡字节兼容）；给了必须是 ORIGINS 之一
    （seed / player / imported）。remember 工具写入时由调用方传 "player"。
    """
    if not isinstance(content, str) or not content.strip():
        raise ValueError("记忆内容不能为空")
    _reject_rejected_category(category)
    if origin is not None and origin not in ORIGINS:
        raise ValueError(f"非法的 origin: {origin!r}（只能是 {' / '.join(ORIGINS)}）")
    payload: Dict[str, Any] = {
        "id": uuid.uuid4().hex,
        "content": content,
        "importance": importance,
        "category": category,
        "created_at": time.time(),
    }
    if origin is not None:
        payload["origin"] = origin
    entry = _normalize_entry(payload, 0)
    entries = load_card(npc_id, store_dir=store_dir)
    entries.append(entry)
    save_card(npc_id, entries, store_dir=store_dir)
    log.debug("memory_added", npc_id=npc_id, entry_id=entry["id"],
              importance=entry["importance"], category=entry["category"])
    return entry


# ── 条目短编号与 replaces（remember 工具的更新通道）────────

def resolve_id(npc_id: str, prefix: str,
               store_dir: Optional[Path] = None) -> Optional[Dict[str, Any]]:
    """按短编号前缀找条目：**恰好唯一匹配**才返回。

    没有匹配 / 多个匹配 → None（调用方自行决定当新记忆记）。
    """
    p = (prefix or "").strip()
    if not p:
        return None
    matches = [e for e in load_card(npc_id, store_dir=store_dir)
               if str(e["id"]).startswith(p)]
    return matches[0] if len(matches) == 1 else None


def remember_entry(npc_id: str, content: str,
                   importance: Any = _UNSET, category: Any = _UNSET,
                   replaces: Optional[str] = None,
                   store_dir: Optional[Path] = None,
                   origin: Optional[str] = None) -> Tuple[Dict[str, Any], bool]:
    """remember 工具写卡：replaces 命中旧条目就原地更新，否则新增。返回 (条目, 是否更新)。

    - replaces 能解析到条目（resolve_id 唯一命中）→ 原地更新 content；
      importance / category 仅在调用方显式传了才改；保留原 id / created_at；
      返回 (entry, True)。
    - replaces 为空 → 等同 add_entry（importance / category 未显式传时用默认值）；
      返回 (entry, False)。
    - replaces 给了但解析不到（没匹配 / 多个匹配）→ 当新记忆记下，
      返回 (entry, False)，不报错。
    - origin 只用于新增的条目（缺省不写该键）；更新旧条目不动 origin（只读）。
    """
    if not isinstance(content, str) or not content.strip():
        raise ValueError("记忆内容不能为空")
    old = resolve_id(npc_id, replaces, store_dir=store_dir) if replaces else None
    if old is not None:
        fields: Dict[str, Any] = {"content": content}
        if importance is not _UNSET:
            fields["importance"] = importance
        if category is not _UNSET:
            fields["category"] = category
        entry = update_entry(npc_id, old["id"], store_dir=store_dir, **fields)
        log.debug("memory_replaced", npc_id=npc_id, entry_id=old["id"])
        return entry, True
    return add_entry(npc_id, content,
                     importance=DEFAULT_IMPORTANCE if importance is _UNSET else importance,
                     category=DEFAULT_CATEGORY if category is _UNSET else category,
                     store_dir=store_dir, origin=origin), False


# ── 检索（相关度门槛 + 相关度为主、重要度为辅）─────────────

def _recall_min_rel() -> float:
    """recall 相关度门槛（现读，可热切）：NPC_MEM_RECALL_MIN_REL，默认 RECALL_MIN_REL。"""
    return env_float("NPC_MEM_RECALL_MIN_REL", RECALL_MIN_REL, minimum=0.0)


def retrieve(npc_id: str, query: str, top_k: int = 5,
             synonyms: Optional[Dict[str, Any]] = None,
             store_dir: Optional[Path] = None) -> List[Dict[str, Any]]:
    """相关度检索：候选 = 相关度 ≥ 门槛，排序 = 相关度为主、重要度为辅，返回前 top_k 条。

    不相关的条目不返回（哪怕重要度高）；全不相关 → 空列表。
    synonyms = 本次检索的同义词表（通常来自该 NPC 的角色卡 entity_synonyms）；
    不传 = 没有同义词召回（没有进程级全局表，多 NPC 并发互不污染）。
    """
    entries = load_card(npc_id, store_dir=store_dir)
    if not entries:
        return []
    table = _normalize_synonyms(synonyms)
    q_canon = _canonical_terms(query, table)
    tokens = _tokenize(query)
    min_rel = _recall_min_rel()

    scored = []
    for e in entries:
        rel = _relevance_score(e["content"], query, tokens, q_canon,
                               _canonical_terms(e["content"], table), table=table)
        if rel < min_rel:
            continue
        rank = rel * _W_REL + (e["importance"] / 9) * _W_IMP
        scored.append((rank, e))
    scored.sort(key=lambda x: (-x[0], -x[1]["created_at"]))
    return [e for _, e in scored[:max(0, top_k)]]


def format_for_context(entries: List[Dict[str, Any]]) -> str:
    """把检索结果格式化成给模型的逐字文本（回忆类回答照原文说，不改写）。

    每行带条目 id 的 6 位短编号，供 remember 的 replaces 使用。
    """
    if not entries:
        return "（没有想起相关的事）"
    return "\n".join(f"- [{e['id'][:_SHORT_ID_LEN]}] {e['content']}" for e in entries)


# ── 条目级增删改（控制台的程序化写通道；人工手改 JSON 文件是另一条）─

def update_entry(npc_id: str, entry_id: str,
                 store_dir: Optional[Path] = None, **fields) -> Optional[Dict[str, Any]]:
    """按 id 改一条（content / importance / category）。找不到 → None。
    """
    editable = ("content", "importance", "category")
    _reject_rejected_category(fields.get("category"))
    entries = load_card(npc_id, store_dir=store_dir)
    for i, e in enumerate(entries):
        if e["id"] != entry_id:
            continue
        merged = dict(e)
        merged.update({k: v for k, v in fields.items() if k in editable})
        entries[i] = _normalize_entry(merged, i)
        save_card(npc_id, entries, store_dir=store_dir)
        log.debug("memory_updated", npc_id=npc_id, entry_id=entry_id)
        return entries[i]
    return None


def delete_entry(npc_id: str, entry_id: str,
                 store_dir: Optional[Path] = None) -> bool:
    """按 id 删一条。删掉了 → True。"""
    entries = load_card(npc_id, store_dir=store_dir)
    keep = [e for e in entries if e["id"] != entry_id]
    if len(keep) == len(entries):
        return False
    save_card(npc_id, keep, store_dir=store_dir)
    log.debug("memory_deleted", npc_id=npc_id, entry_id=entry_id)
    return True
