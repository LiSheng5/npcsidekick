"""
模型档案卡目录 —— 「这个模型多大窗口、多少钱、认不认图、吃不吃思考档」的单一来源。

为什么要这个模块（而不是自己维护一张静态表）:
  · 静态表一定会过期。把模型目录在构建期固化成一个快照，新款模型上市就落后；
    这里改为**运行时拉取 + 本地缓存**：拉一次落盘，之后离线也能用，过期了再刷。
  · 数据源用 OpenRouter 的公开目录（`GET /api/v1/models`，无需 key），
    它覆盖 460+ 模型、含国内主流厂商，且每条都带 context_length / pricing /
    input_modalities / supported_parameters —— 正好是档案卡需要的全部字段。
  · 价格是 **OpenRouter 挂牌价（USD / 百万 token）**，与厂商官网直连价可能有差；
    展示时必须标注来源，别让用户拿它当账单。这里只做数据，不做换算。

降级契约（重要）:
  拉不到 + 没缓存 → 返回空列表，所有查询 miss。调用方（vendor / factory）
  必须能退回原来的「按模型名关键词猜厂商」逻辑，行为与没这个模块时完全一致。
  这个模块**绝不能**因为网络问题让服务起不来。

缓存位置: store/model_catalog.json（运行时数据，gitignore）
"""

from __future__ import annotations

import json
import re
import threading
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

from core.logging_config import log
from core.paths import resolve_store

# 数据源（公开、免费、无需鉴权）。换源只改这一处。
CATALOG_URL = "https://openrouter.ai/api/v1/models"
CACHE_NAME = "model_catalog.json"

# 缓存多久算「过期」。过期不阻塞使用，只是提醒该刷了（控制台显示）。
STALE_AFTER_DAYS = 7

# 精简后落盘的字段（全量 465 条约 1MB，裁掉 description 等无关字段后约 120KB）
_KEEP_INPUTS = ("text", "image", "audio", "video")


@dataclass(frozen=True)
class ModelCard:
    """一张模型档案卡。

    价格单位统一为 **USD / 百万 token**（已从 per-token 换算），
    None = 未知或动态定价（别当 0 用）。
    """

    id: str                      # 目录内的唯一 id，如 deepseek/deepseek-v4.1-flash
    name: str                    # 展示名，如 DeepSeek: DeepSeek V4.1 Flash
    provider: str               # id 前缀，如 deepseek
    context_window: Optional[int] = None
    max_output: Optional[int] = None
    price_in: Optional[float] = None
    price_out: Optional[float] = None
    vision: bool = False
    reasoning: bool = False
    tools: bool = False
    json_mode: bool = False
    inputs: List[str] = field(default_factory=list)

    @property
    def bare(self) -> str:
        """去掉 provider 前缀和 :free/:batch 后缀的名字（用户通常填这个）。"""
        return _strip_variant(self.id.split("/", 1)[-1])

    def to_public(self) -> Dict[str, Any]:
        """给前端/API 的精简形状（字段名短，省带宽）。

        带 summary 是为了让所有展示面（下拉、状态卡、档案行）用同一句话，
        不用各自拼一遍"多大窗口多少钱"——口径只能有一份。
        """
        return {
            "id": self.id,
            "name": self.name,
            "provider": self.provider,
            "context_window": self.context_window,
            "max_output": self.max_output,
            "price_in": self.price_in,
            "price_out": self.price_out,
            "vision": self.vision,
            "reasoning": self.reasoning,
            "tools": self.tools,
            "json": self.json_mode,
            "inputs": self.inputs,
            "summary": self.summary(),
        }

    def summary(self) -> str:
        """一行人类可读摘要，给控制台当副标题用。"""
        bits: List[str] = []
        if self.context_window:
            bits.append(f"{_human_tokens(self.context_window)} 上下文")
        if self.price_in is not None or self.price_out is not None:
            # 这里存的是已换算好的 USD/百万，不能再走 _price（那是 per-token 换算器）
            bits.append(f"${_price_text(self.price_in)}/${_price_text(self.price_out)} 每百万")
        if self.reasoning:
            bits.append("支持思考")
        if self.vision:
            bits.append("支持看图")
        return " · ".join(bits)


# ── 小工具 ───────────────────────────────────────────────


def _strip_variant(name: str) -> str:
    """去掉 `:free` / `:batch` / `:extended` 这类变体后缀。"""
    return name.split(":", 1)[0].strip()


def _norm(name: str) -> str:
    """归一化用于比对：小写、去 provider 前缀、去变体后缀、只留字母数字。

    `deepseek/deepseek-v4.1-flash:free` → `deepseekv41flash`
    用户填 `DeepSeek-V4.1-Flash` → 同一个键。
    """
    text = _strip_variant((name or "").strip().lower())
    if "/" in text:
        text = text.split("/", 1)[-1]
    return re.sub(r"[^0-9a-z\u4e00-\u9fff]", "", text)


def _price(value: Any) -> Optional[float]:
    """per-token 字符串 → USD/百万 token 的 float。

    OpenRouter 用 "0" 表示免费、负数表示动态定价、也有 "0.0000014" 这种正常值。
    负数和解析不了的一律 None（未知），绝不当成 0 —— 0 会让人以为白用。
    """
    try:
        num = float(value)
    except (TypeError, ValueError):
        return None
    if num < 0:
        return None
    return round(num * 1_000_000, 4)


def _price_text(num: Optional[float]) -> str:
    if num is None:
        return "?"
    if num == 0:
        return "0"
    if num < 0.01:
        return f"{num:.4f}"
    return f"{num:.2f}"


def _human_tokens(num: Optional[int]) -> str:
    if not num:
        return "?"
    if num >= 1_000_000:
        # 1048576 → "1M"（.1f 得 1.0，去掉尾巴），1500000 → "1.5M"
        return f"{num / 1_000_000:.1f}".rstrip("0").rstrip(".") + "M"
    if num >= 1000:
        return f"{num / 1000:.0f}k"
    return str(num)


def _int_or_none(value: Any) -> Optional[int]:
    try:
        num = int(value)
    except (TypeError, ValueError):
        return None
    return num if num > 0 else None


def _card_from_row(row: Dict[str, Any]) -> Optional[ModelCard]:
    """OpenRouter 的一条记录 → 档案卡。形状不对返回 None（跳过，不炸）。"""
    if not isinstance(row, dict):
        return None
    model_id = str(row.get("id") or "").strip()
    if not model_id:
        return None
    # batch 变体是异步半价通道，不能用于实时对话 —— 混进下拉只会让人选错
    if model_id.endswith(":batch"):
        return None

    arch = row.get("architecture") or {}
    inputs = [m for m in (arch.get("input_modalities") or []) if m in _KEEP_INPUTS]
    params = row.get("supported_parameters") or []
    pricing = row.get("pricing") or {}
    top = row.get("top_provider") or {}

    return ModelCard(
        id=model_id,
        name=str(row.get("name") or model_id),
        provider=model_id.split("/", 1)[0],
        context_window=_int_or_none(row.get("context_length") or top.get("context_length")),
        max_output=_int_or_none(top.get("max_completion_tokens")),
        price_in=_price(pricing.get("prompt")),
        price_out=_price(pricing.get("completion")),
        vision="image" in inputs,
        reasoning="reasoning" in params or "include_reasoning" in params,
        tools="tools" in params,
        json_mode="response_format" in params or "structured_outputs" in params,
        inputs=inputs,
    )


# ── 内存缓存（按文件 mtime 失效，多进程写文件也能看到）─────────

_lock = threading.RLock()
_mem: Dict[str, Any] = {"key": None, "cards": [], "fetched_at": None}


def _cache_path(store_dir: Optional[Path]) -> Path:
    return resolve_store(store_dir) / CACHE_NAME


def _file_key(path: Path) -> Any:
    """文件指纹：mtime + size。换了文件就重读。"""
    try:
        stat = path.stat()
        return (stat.st_mtime_ns, stat.st_size)
    except OSError:
        return None


def _read_cache(path: Path) -> Dict[str, Any]:
    try:
        with path.open("r", encoding="utf-8") as fp:
            data = json.load(fp)
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _write_cache(path: Path, cards: List[ModelCard]) -> None:
    payload = {
        "source": "openrouter",
        "source_url": CATALOG_URL,
        "price_note": "USD / 百万 token，OpenRouter 挂牌价，与厂商直连价可能有差",
        "fetched_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "count": len(cards),
        "models": [asdict(card) for card in cards],
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    with tmp.open("w", encoding="utf-8") as fp:
        json.dump(payload, fp, ensure_ascii=False, separators=(",", ":"))
    tmp.replace(path)   # 原子替换，别让半个文件被读到


def load(store_dir: Optional[Path] = None) -> List[ModelCard]:
    """读档案卡：内存 → 缓存文件 → 空。

    默认**不联网**（服务启动不该等网络）。要刷新显式调 refresh()。
    返回的列表可能是空 —— 调用方必须能优雅降级。
    """
    path = _cache_path(store_dir)
    key = _file_key(path)
    with _lock:
        if _mem["key"] == key and _mem["key"] is not None:
            return _mem["cards"]

    if key is None:
        with _lock:
            _mem.update({"key": None, "cards": [], "fetched_at": None})
        return []

    raw = _read_cache(path)
    rows = raw.get("models") or []
    cards: List[ModelCard] = []
    for row in rows:
        if not isinstance(row, dict) or not row.get("id"):
            continue
        try:
            # 用 row[k] 而非 row.get(k)：下面已经判过 `k in row`，下标取值不会 KeyError，
            # 且类型是 Any（不是 Any | None）—— .get() 的 None 分支会让 pyright 报
            # 「None 不能赋给 str/bool」，而这里的 None 本来就是不可能出现的。
            fields: Dict[str, Any] = {
                k: row[k] for k in ModelCard.__dataclass_fields__ if k in row
            }
            cards.append(ModelCard(**fields))
        except TypeError:
            continue

    with _lock:
        _mem.update({"key": key, "cards": cards, "fetched_at": raw.get("fetched_at")})
    return cards


def refresh(store_dir: Optional[Path] = None, timeout: float = 15.0) -> Dict[str, Any]:
    """从数据源拉一次全量目录并落盘。

    失败一律返回 ok=False + error，**不抛异常** —— 控制台点刷新失败只该提示，
    不该把服务弄挂。
    """
    import httpx

    try:
        resp = httpx.get(CATALOG_URL, timeout=timeout,
                         headers={"Accept": "application/json"})
        resp.raise_for_status()
        payload = resp.json()
    except Exception as exc:
        # 网络/证书/超时都走这里；把异常压成一行，别把 traceback 甩给前端
        msg = f"{type(exc).__name__}: {exc}"[:200]
        log.warning("model_catalog_refresh_failed", error=msg)
        return {"ok": False, "count": 0, "error": msg}

    rows = payload.get("data") if isinstance(payload, dict) else payload
    if not isinstance(rows, list):
        return {"ok": False, "count": 0, "error": "数据源返回格式不认识（没有 data 数组）"}

    cards: List[ModelCard] = []
    seen: set[str] = set()
    for row in rows:
        card = _card_from_row(row)
        if card is None or card.id in seen:
            continue
        seen.add(card.id)
        cards.append(card)

    if not cards:
        return {"ok": False, "count": 0, "error": "数据源回了 200 但一条模型都没解析出来"}

    cards.sort(key=lambda c: (c.provider, c.id))
    path = _cache_path(store_dir)
    try:
        _write_cache(path, cards)
    except OSError as exc:
        return {"ok": False, "count": 0, "error": f"写缓存失败：{exc}"}

    with _lock:
        _mem.update({"key": _file_key(path), "cards": cards,
                     "fetched_at": datetime.now(timezone.utc).isoformat(timespec="seconds")})
    log.info("model_catalog_refreshed", count=len(cards), path=str(path))
    return {"ok": True, "count": len(cards), "error": None}


def status(store_dir: Optional[Path] = None) -> Dict[str, Any]:
    """目录自身的状态（控制台显示「465 条，3 天前更新」，或提示还没拉过）。"""
    path = _cache_path(store_dir)
    cards = load(store_dir)
    raw = _read_cache(path)
    fetched_at = raw.get("fetched_at")
    age_days: Optional[float] = None
    if fetched_at:
        try:
            stamp = datetime.fromisoformat(fetched_at)
            if stamp.tzinfo is None:
                stamp = stamp.replace(tzinfo=timezone.utc)
            age_days = round((datetime.now(timezone.utc) - stamp).total_seconds() / 86400, 1)
        except ValueError:
            age_days = None
    return {
        "count": len(cards),
        "fetched_at": fetched_at,
        "age_days": age_days,
        "stale": bool(age_days is None or age_days > STALE_AFTER_DAYS) if cards else True,
        "source": "openrouter",
        "source_url": CATALOG_URL,
        "price_note": "USD / 百万 token，OpenRouter 挂牌价",
        "providers": len({c.provider for c in cards}),
    }


# ── 查询 ─────────────────────────────────────────────────


def by_id(model_id: str, store_dir: Optional[Path] = None) -> Optional[ModelCard]:
    """按完整 id 精确查（大小写不敏感）。"""
    target = (model_id or "").strip().lower()
    if not target:
        return None
    for card in load(store_dir):
        if card.id.lower() == target:
            return card
    return None


def best_match(model_name: str, store_dir: Optional[Path] = None) -> Optional[ModelCard]:
    """用户填的模型名 → 最可能的那张卡；猜不准返回 None。

    用户配的是 `deepseek-v4.1-flash` 这种裸名，目录里是
    `deepseek/deepseek-v4.1-flash` —— 所以按「归一化后全等 → 前缀 → 包含」
    三级匹配，且**取最短 id**（避免 `qwen3` 匹配到 `qwen3.8-max-prime` 这种长尾）。
    宁可返回 None 让人退回关键词逻辑，也不瞎猜一个贵模型。
    """
    name = (model_name or "").strip()
    if not name:
        return None
    cards = load(store_dir)
    if not cards:
        return None

    key = _norm(name)
    if not key:
        return None

    exact = [c for c in cards if _norm(c.id) == key]
    if exact:
        return min(exact, key=lambda c: len(c.id))

    starts = [c for c in cards if _norm(c.id).startswith(key)]
    if starts:
        return min(starts, key=lambda c: (len(c.id), c.id))

    contains = [c for c in cards if key in _norm(c.id)]
    if contains:
        return min(contains, key=lambda c: (len(c.id), c.id))
    return None


def search(query: str = "", store_dir: Optional[Path] = None,
           limit: int = 60, provider: str = "") -> List[ModelCard]:
    """模糊搜（匹配 id 和展示名），给控制台的模型选择框用。

    排序：id 以关键词开头的排前面（"deepseek" → deepseek/* 优先），
    然后按 id 长度（短的更通用），最后按字母序稳定输出。
    """
    cards = load(store_dir)
    q = (query or "").strip().lower()
    prov = (provider or "").strip().lower()

    pool: Iterable[ModelCard] = cards
    if prov:
        pool = [c for c in pool if c.provider.lower() == prov]
    if q:
        pool = [c for c in pool
                if q in c.id.lower() or q in c.name.lower() or q in _norm(c.id)]

    def rank(card: ModelCard) -> tuple:
        long_id = card.id.lower()
        return (0 if long_id.startswith(q) else 1, len(card.id), long_id)

    return sorted(pool, key=rank)[:max(1, limit)]


def providers(store_dir: Optional[Path] = None) -> List[Dict[str, Any]]:
    """厂商清单 + 各自模型数（给下拉分组用）。"""
    counts: Dict[str, int] = {}
    for card in load(store_dir):
        counts[card.provider] = counts.get(card.provider, 0) + 1
    return [{"provider": name, "count": num}
            for name, num in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))]


def context_window_for(model_name: str, store_dir: Optional[Path] = None) -> Optional[int]:
    """按模型名查上下文窗口；查不到 None（调用方用自己的兜底值）。"""
    card = best_match(model_name, store_dir)
    return card.context_window if card else None
