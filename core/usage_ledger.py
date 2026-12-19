"""成本计量 —— 按模型累计 token 用量与估算费用。

为什么需要：换脑是这个项目的核心功能（控制台「模型」页随时切厂商），但切完之后
用户没有任何客观依据判断"这个模型比那个贵多少"。这里把每次调用的 usage 累加起来，
让 `/api/state` 能报出「今天花了多少、累计花了多少」。

三个设计决定：

1. **价格是估算，不是账单。** 价格来自 `model_catalog`（OpenRouter 挂牌价，
   USD/百万 token），与厂商直连价可能有差；目录里查不到就**不算钱**（cost=None），
   只报 token 数 —— 宁可少报，不能凭空捏造一个数让用户以为很便宜。

2. **落盘用 JSONL 追加，不重写整个文件。** 每回合一行，进程重启不丢；
   读的时候按需聚合。文件在 store/（运行时数据，已 gitignore）。

3. **记账失败绝不影响对话。** 所有入口都吞异常 —— 记账是旁路，
   写不进去就少记一条，不能让回合因此失败。
"""
from __future__ import annotations

import json
import os
import threading
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from core.logging_config import log
from core.paths import resolve_store
from core.types import Usage

LEDGER_NAME = "usage_ledger.jsonl"

# 读账本时最多扫多少行 —— 账本是只追加的，跑久了会很大。
# 超过就只读最近这么多行（今日数据几乎总在尾部，够用）。
_MAX_SCAN_LINES = 20000

_lock = threading.RLock()


@dataclass
class ModelTally:
    """单个模型的累计用量。"""

    model: str
    calls: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0
    # 估算费用（USD）。None = 目录里查不到这个模型的价格，别当 0 用。
    cost_usd: Optional[float] = None
    # 目录里有价格的调用数 —— 用来区分"全都没价"和"部分没价"
    priced_calls: int = 0

    @property
    def total_tokens(self) -> int:
        return self.prompt_tokens + self.completion_tokens

    def add(self, usage: Usage, cost: Optional[float]) -> None:
        self.calls += 1
        self.prompt_tokens += usage.prompt_tokens
        self.completion_tokens += usage.completion_tokens
        self.cache_read_tokens += usage.cache_read_tokens
        self.cache_write_tokens += usage.cache_write_tokens
        if cost is not None:
            self.priced_calls += 1
            self.cost_usd = (self.cost_usd or 0.0) + cost

    def to_public(self) -> Dict[str, Any]:
        return {
            "model": self.model,
            "calls": self.calls,
            "prompt_tokens": self.prompt_tokens,
            "completion_tokens": self.completion_tokens,
            "cache_read_tokens": self.cache_read_tokens,
            "cache_write_tokens": self.cache_write_tokens,
            "total_tokens": self.total_tokens,
            "cost_usd": round(self.cost_usd, 6) if self.cost_usd is not None else None,
            # 有多少比例的调用算出了钱 —— 页面据此提示"部分模型无价格数据"
            "priced_calls": self.priced_calls,
        }


@dataclass
class LedgerSummary:
    """账本聚合结果：今日 + 累计，各按模型分组。"""

    today: Dict[str, ModelTally] = field(default_factory=dict)
    total: Dict[str, ModelTally] = field(default_factory=dict)
    today_calls: int = 0
    total_calls: int = 0

    def to_public(self) -> Dict[str, Any]:
        def _sum(group: Dict[str, ModelTally]) -> Dict[str, Any]:
            priced = [t.cost_usd for t in group.values() if t.cost_usd is not None]
            return {
                "calls": sum(t.calls for t in group.values()),
                "total_tokens": sum(t.total_tokens for t in group.values()),
                # 全都没有价格数据时给 None（"不知道"），别给 0（"免费"）
                "cost_usd": round(sum(priced), 6) if priced else None,
                "models": [t.to_public() for t in
                           sorted(group.values(), key=lambda x: -x.calls)],
            }

        return {
            "today": _sum(self.today),
            "total": _sum(self.total),
            "note": ("费用为估算：价格取自 OpenRouter 挂牌价（USD），"
                     "与厂商直连价可能有差；目录里查不到的模型只报 token 数、不计费。"),
        }


# ── 价格查表 ────────────────────────────────────────────────


def _price_for(model: str, store_dir: Optional[Path] = None) -> Optional[tuple]:
    """按模型名查 (输入价, 输出价, 缓存读价)，单位 USD / 百万 token。

    查不到返回 None —— 调用方据此决定"只记 token 不记钱"。
    异常一律吞掉：目录缺失/损坏时记账退化成纯 token 统计。
    """
    try:
        from core import model_catalog
    except Exception:                                  # 目录模块导入失败（极少见）
        return None

    try:
        card = model_catalog.best_match(model, store_dir=store_dir)
    except Exception as exc:
        log.warning("usage_price_lookup_failed", model=model, error=str(exc)[:120])
        return None
    if card is None or card.price_in is None or card.price_out is None:
        return None
    # 缓存读价多数目录不给；给了就按它算，没给就按输入价打个折（Anthropic 缓存读约 0.1×）
    cache_read = getattr(card, "price_cache_read", None)
    if cache_read is None:
        cache_read = card.price_in * 0.1
    return (card.price_in, card.price_out, cache_read)


def estimate_cost(usage: Usage, model: str,
                  store_dir: Optional[Path] = None) -> Optional[float]:
    """按目录价估算一次调用的费用（USD）。查不到价格 → None。"""
    prices = _price_for(model, store_dir)
    if prices is None:
        return None
    price_in, price_out, price_cache_read = prices
    # 缓存读的那部分 token 已在 prompt_tokens 里（OpenAI 口径），要剔出来按缓存价算
    normal_in = max(0, usage.prompt_tokens - usage.cache_read_tokens)
    return (
        normal_in * price_in
        + usage.cache_read_tokens * price_cache_read
        + usage.completion_tokens * price_out
        + usage.cache_write_tokens * price_in        # 缓存写按正价（各家都更贵或同价）
    ) / 1_000_000.0


# ── 写入 ────────────────────────────────────────────────────


def _ledger_path(store_dir: Optional[Path]) -> Path:
    return resolve_store(store_dir) / LEDGER_NAME


def record(usage: Optional[Usage], model: str, *,
           purpose: str = "", store_dir: Optional[Path] = None) -> Optional[float]:
    """记一条用量。返回本次估算费用（USD），拿不到价格或写不进去 → None。

    `purpose` 标注这条是哪来的（"talk" / "fast_ack" / "summary"），便于日后按用途拆分。
    任何失败都只告警 —— 记账是旁路，绝不能影响回合。
    """
    if usage is None or (usage.prompt_tokens == 0 and usage.completion_tokens == 0):
        return None                                # 没拿到 usage 就不记（否则是噪音行）

    cost = estimate_cost(usage, model, store_dir)
    entry = {
        "ts": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "model": model,
        "purpose": purpose,
        "prompt_tokens": usage.prompt_tokens,
        "completion_tokens": usage.completion_tokens,
        "cache_read_tokens": usage.cache_read_tokens,
        "cache_write_tokens": usage.cache_write_tokens,
        # None 会写成 null —— 读的时候据此知道"这条没价格"，不参与费用求和
        "cost_usd": round(cost, 8) if cost is not None else None,
    }
    try:
        path = _ledger_path(store_dir)
        path.parent.mkdir(parents=True, exist_ok=True)
        with _lock:
            with path.open("a", encoding="utf-8") as fp:
                fp.write(json.dumps(entry, ensure_ascii=False) + "\n")
    except OSError as exc:
        log.warning("usage_ledger_write_failed", error=str(exc)[:160])
        return None
    return cost


# ── 读取与聚合 ──────────────────────────────────────────────


def _iter_entries(path: Path):
    """逐行读账本；坏行跳过（手改坏/写一半崩溃），绝不让整个聚合失败。"""
    try:
        with path.open("r", encoding="utf-8") as fp:
            for line in fp:
                line = line.strip()
                if not line:
                    continue
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                if isinstance(row, dict) and row.get("model"):
                    yield row
    except OSError:
        return


def summarize(store_dir: Optional[Path] = None,
              today_only: bool = False) -> LedgerSummary:
    """聚合账本：今日与累计，各按模型分组。

    账本不存在 → 空摘要（不是错误 —— 新装的项目本来就没有数据）。
    """
    summary = LedgerSummary()
    path = _ledger_path(store_dir)
    if not path.exists():
        return summary

    # 今日按**本地日期**切：账本 ts 存的是带时区的 UTC ISO，直接截前 10 位比会
    # 把 UTC+8 凌晨 0–8 点的对话算进昨天（"今日花费"显示 0）。
    today_local = datetime.now().date()

    def _is_today(raw: Any) -> bool:
        if not isinstance(raw, str) or not raw:
            return False
        try:
            ts = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        except ValueError:
            return False
        if ts.tzinfo is None:              # 老账本 / 手写行没带时区 → 按 UTC 解读
            ts = ts.replace(tzinfo=timezone.utc)
        return ts.astimezone().date() == today_local

    # 只扫尾部若干行：账本只追加，今日数据几乎总在尾部
    try:
        with path.open("r", encoding="utf-8") as fp:
            lines = fp.readlines()
    except OSError:
        return summary
    if len(lines) > _MAX_SCAN_LINES:
        lines = lines[-_MAX_SCAN_LINES:]

    for raw in lines:
        raw = raw.strip()
        if not raw:
            continue
        try:
            row = json.loads(raw)
        except ValueError:
            continue
        if not isinstance(row, dict):
            continue
        model = str(row.get("model") or "")
        if not model:
            continue

        usage = Usage(
            prompt_tokens=_safe_int(row.get("prompt_tokens")),
            completion_tokens=_safe_int(row.get("completion_tokens")),
            cache_read_tokens=_safe_int(row.get("cache_read_tokens")),
            cache_write_tokens=_safe_int(row.get("cache_write_tokens")),
        )
        cost_raw = row.get("cost_usd")
        cost = float(cost_raw) if isinstance(cost_raw, (int, float)) else None

        summary.total.setdefault(model, ModelTally(model=model)).add(usage, cost)
        summary.total_calls += 1

        if _is_today(row.get("ts")):
            summary.today.setdefault(model, ModelTally(model=model)).add(usage, cost)
            summary.today_calls += 1

    return summary


def _safe_int(value: Any) -> int:
    try:
        return max(0, int(value or 0))
    except (TypeError, ValueError):
        return 0


def status(store_dir: Optional[Path] = None) -> Dict[str, Any]:
    """给 /api/state 与控制台用的成本概况。"""
    summary = summarize(store_dir)
    payload = summary.to_public()
    payload["ledger_exists"] = _ledger_path(store_dir).exists()
    return payload


def clear(store_dir: Optional[Path] = None) -> bool:
    """清空账本（控制台「重置统计」用）。成功 True，文件本来就不存在也算 True。"""
    path = _ledger_path(store_dir)
    try:
        with _lock:
            if path.exists():
                path.unlink()
    except OSError as exc:
        log.warning("usage_ledger_clear_failed", error=str(exc)[:160])
        return False
    return True
