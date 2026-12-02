"""模型档案卡目录测试 —— 全零网络（不真去拉 OpenRouter）。

口径：
  · 目录是**本地快照**，拉不到/没缓存时返回空，调用方必须能退回"按模型名猜厂商"；
  · 价格统一换算成 USD / 百万 token，负数（动态定价）与解析不了的一律 None，绝不当 0；
  · 用户填的是裸模型名（deepseek-v4.1-flash），目录里是 deepseek/deepseek-v4.1-flash，
    所以匹配三级：归一全等 → 前缀 → 包含，且取最短 id（别让 qwen3 匹到 qwen3.8-max-prime）；
  · 猜不准就返回 None —— 宁可退回关键词逻辑，也不瞎猜一个贵模型。
"""
from __future__ import annotations

import json

import pytest

from core import model_catalog as mc


# ── 价格换算 ─────────────────────────────────────────────

def test_price_is_converted_to_per_million_tokens():
    assert mc._price("0.000000051") == pytest.approx(0.051)
    assert mc._price("0.000004") == pytest.approx(4.0)


def test_free_is_zero_but_unknown_is_none():
    """0 是真免费（:free 变体），负数/垃圾值是"未知" —— 两者不能混。"""
    assert mc._price("0") == 0
    assert mc._price("-1") is None
    assert mc._price("abc") is None
    assert mc._price(None) is None


def test_human_tokens_reads_naturally():
    assert mc._human_tokens(1048576) == "1M"
    assert mc._human_tokens(1000000) == "1M"
    assert mc._human_tokens(262144) == "262k"
    assert mc._human_tokens(None) == "?"


# ── 记录 → 档案卡 ───────────────────────────────────────

def _row(**over):
    row = {
        "id": "deepseek/deepseek-v4.1-flash",
        "name": "DeepSeek: DeepSeek V4.1 Flash",
        "context_length": 1048576,
        "architecture": {"input_modalities": ["text", "image"]},
        "pricing": {"prompt": "0.000000051", "completion": "0.000000567"},
        "top_provider": {"max_completion_tokens": 943718},
        "supported_parameters": ["reasoning", "tools", "response_format", "temperature"],
    }
    row.update(over)
    return row


def test_card_reads_every_field_we_care_about():
    card = mc._card_from_row(_row())
    assert card.id == "deepseek/deepseek-v4.1-flash"
    assert card.provider == "deepseek"
    assert card.context_window == 1048576
    assert card.max_output == 943718
    assert card.price_in == pytest.approx(0.051)
    assert card.vision is True
    assert card.reasoning is True
    assert card.tools is True
    assert card.json_mode is True


def test_batch_variants_are_skipped():
    """`:batch` 是异步半价通道，不能用于实时对话 —— 混进下拉只会让人选错。"""
    assert mc._card_from_row(_row(id="deepseek/deepseek-v4.1-flash:batch")) is None
    assert mc._card_from_row(_row(id="deepseek/deepseek-v4.1-flash:free")) is not None


def test_broken_rows_are_skipped_not_raised():
    assert mc._card_from_row(None) is None
    assert mc._card_from_row({}) is None
    card = mc._card_from_row({"id": "x/y"})     # 其余字段全缺
    assert card.context_window is None and card.price_in is None


def test_summary_shows_window_price_and_abilities():
    text = mc._card_from_row(_row()).summary()
    assert "1M 上下文" in text
    assert "$0.05/$0.57 每百万" in text
    assert "支持思考" in text and "支持看图" in text


# ── 缓存读写与降级 ───────────────────────────────────────

def test_empty_store_returns_no_cards(tmp_store):
    """没拉过目录 → 空列表，不是异常。调用方据此退回关键词逻辑。"""
    assert mc.load(store_dir=tmp_store) == []
    assert mc.best_match("deepseek-v4", store_dir=tmp_store) is None
    assert mc.context_window_for("deepseek-v4", store_dir=tmp_store) is None


def test_refresh_failure_does_not_raise(monkeypatch, tmp_store):
    """拉不到只是"档案卡过期"，不是故障 —— 服务照跑，返回 ok=False。"""
    def boom(*_a, **_k):
        raise OSError("network down")
    monkeypatch.setattr("httpx.get", boom)
    result = mc.refresh(store_dir=tmp_store)
    assert result["ok"] is False and "OSError" in result["error"]
    assert mc.load(store_dir=tmp_store) == []


def test_refresh_writes_cache_and_load_reads_it(monkeypatch, tmp_store):
    class _Resp:
        def raise_for_status(self):
            return None

        def json(self):
            return {"data": [_row(), _row(id="deepseek/deepseek-v4-pro"),
                             _row(id="deepseek/deepseek-v4.1-flash:batch")]}

    monkeypatch.setattr("httpx.get", lambda *a, **k: _Resp())
    result = mc.refresh(store_dir=tmp_store)
    assert result["ok"] is True and result["count"] == 2      # batch 被过滤

    cards = mc.load(store_dir=tmp_store)
    assert {c.id for c in cards} == {"deepseek/deepseek-v4.1-flash",
                                     "deepseek/deepseek-v4-pro"}
    raw = json.loads((tmp_store / "model_catalog.json").read_text(encoding="utf-8"))
    assert raw["source"] == "openrouter" and raw["count"] == 2


# ── 名称匹配 ─────────────────────────────────────────────

def _write(store, ids):
    payload = {"fetched_at": "2026-01-01T00:00:00+00:00", "count": len(ids),
               "models": [mc._card_from_row(_row(id=i, name=i)).__dict__ for i in ids]}
    (store / "model_catalog.json").write_text(
        json.dumps(payload, ensure_ascii=False), encoding="utf-8")


def test_bare_name_matches_prefixed_id(tmp_store):
    _write(tmp_store, ["deepseek/deepseek-v4.1-flash", "deepseek/deepseek-v4-pro"])
    card = mc.best_match("deepseek-v4.1-flash", store_dir=tmp_store)
    assert card.id == "deepseek/deepseek-v4.1-flash"


def test_dots_and_dashes_are_normalized(tmp_store):
    """用户手写 DeepSeek-V4.1-Flash 也要认出来。"""
    _write(tmp_store, ["deepseek/deepseek-v4.1-flash"])
    assert mc.best_match("DeepSeek-V4.1-Flash", store_dir=tmp_store) is not None
    assert mc.best_match("deepseek_v4.1_flash", store_dir=tmp_store) is not None


def test_shortest_candidate_wins(tmp_store):
    """qwen3 不该匹到 qwen3.8-max-prime 这种长尾贵模型。"""
    _write(tmp_store, ["qwen/qwen3", "qwen/qwen3.8-max-prime"])
    assert mc.best_match("qwen3", store_dir=tmp_store).id == "qwen/qwen3"


def test_unknown_model_returns_none(tmp_store):
    _write(tmp_store, ["deepseek/deepseek-v4-pro"])
    assert mc.best_match("totally-made-up-9b", store_dir=tmp_store) is None
    assert mc.best_match("", store_dir=tmp_store) is None


def test_search_prefers_prefix_then_short(tmp_store):
    _write(tmp_store, ["openai/gpt-5", "deepseek/deepseek-v4-pro",
                       "deepseek/deepseek-v4.1-flash"])
    ids = [c.id for c in mc.search("deepseek", store_dir=tmp_store)]
    assert ids[0] == "deepseek/deepseek-v4-pro"     # 前缀命中的都排前面，短的更靠前
    assert all("deepseek" in i for i in ids)


def test_status_reports_staleness(tmp_store):
    assert mc.status(store_dir=tmp_store)["stale"] is True     # 没数据 = 该拉
    _write(tmp_store, ["deepseek/deepseek-v4-pro"])
    status = mc.status(store_dir=tmp_store)
    assert status["count"] == 1 and status["providers"] == 1
    assert status["stale"] is True                            # 时间戳是 2026-01-01，早过期了
