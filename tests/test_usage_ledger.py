"""成本计量（core/usage_ledger.py）的测试。

重点覆盖三件事：
  1. Usage.from_any 能吃下各家形状，且**拿不到就是 0，不是崩**
  2. 价格查不到时 cost 必须是 None（不是 0）—— 0 会让人以为白用
  3. 记账失败不影响回合（旁路契约）
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from core import usage_ledger
from core.types import Usage


# ── Usage.from_any：各家形状 ────────────────────────────────


def test_from_any_none_is_all_zero():
    u = Usage.from_any(None)
    assert u.prompt_tokens == 0
    assert u.completion_tokens == 0
    assert u.total_tokens == 0


def test_from_any_openai_object():
    class Details:
        cached_tokens = 100

    class OpenAIUsage:
        prompt_tokens = 1000
        completion_tokens = 200
        prompt_tokens_details = Details()

    u = Usage.from_any(OpenAIUsage())
    assert u.prompt_tokens == 1000
    assert u.completion_tokens == 200
    assert u.cache_read_tokens == 100     # 从 prompt_tokens_details 里抠出来


def test_from_any_anthropic_dict():
    u = Usage.from_any({"input_tokens": 500, "output_tokens": 80,
                        "cache_read_input_tokens": 300,
                        "cache_creation_input_tokens": 50})
    assert u.prompt_tokens == 500
    assert u.completion_tokens == 80
    assert u.cache_read_tokens == 300
    assert u.cache_write_tokens == 50


def test_from_any_is_idempotent():
    original = Usage(prompt_tokens=7, completion_tokens=3)
    assert Usage.from_any(original) is original


def test_from_any_garbage_never_raises():
    """形状完全不认识（字符串/列表/嵌套乱码）也不能抛 —— 记账是旁路。"""
    for junk in ("not a usage", [1, 2, 3], 42, {"weird": {"nested": object()}}):
        u = Usage.from_any(junk)
        assert isinstance(u, Usage)


def test_from_any_tolerates_string_numbers():
    """有些网关把 token 数当字符串回 —— 尽量转，转不动算 0。"""
    u = Usage.from_any({"prompt_tokens": "1200", "completion_tokens": "bad"})
    assert u.prompt_tokens == 1200
    assert u.completion_tokens == 0


# ── 记账与聚合 ──────────────────────────────────────────────


def test_record_skips_empty_usage(tmp_path):
    """没拿到 usage（None 或全 0）就不写行 —— 否则账本全是噪音。"""
    assert usage_ledger.record(None, "gpt-x", store_dir=tmp_path) is None
    assert usage_ledger.record(Usage(), "gpt-x", store_dir=tmp_path) is None
    assert not (tmp_path / usage_ledger.LEDGER_NAME).exists()


def test_record_writes_one_line_per_call(tmp_path):
    usage_ledger.record(Usage(prompt_tokens=100, completion_tokens=20),
                        "deepseek-v4", purpose="talk", store_dir=tmp_path)
    usage_ledger.record(Usage(prompt_tokens=50, completion_tokens=10),
                        "deepseek-v4", purpose="summary", store_dir=tmp_path)
    lines = (tmp_path / usage_ledger.LEDGER_NAME).read_text("utf-8").strip().splitlines()
    assert len(lines) == 2
    rows = [json.loads(x) for x in lines]
    assert {r["purpose"] for r in rows} == {"talk", "summary"}


def test_summarize_groups_by_model(tmp_path):
    usage_ledger.record(Usage(prompt_tokens=100, completion_tokens=20),
                        "model-a", store_dir=tmp_path)
    usage_ledger.record(Usage(prompt_tokens=10, completion_tokens=2),
                        "model-a", store_dir=tmp_path)
    usage_ledger.record(Usage(prompt_tokens=999, completion_tokens=1),
                        "model-b", store_dir=tmp_path)

    s = usage_ledger.summarize(store_dir=tmp_path)
    assert s.total_calls == 3
    assert s.total["model-a"].calls == 2
    assert s.total["model-a"].prompt_tokens == 110
    assert s.total["model-b"].calls == 1


def test_summarize_missing_ledger_is_empty(tmp_path):
    """新装项目没有账本 —— 空摘要，不是报错。"""
    s = usage_ledger.summarize(store_dir=tmp_path / "nope")
    assert s.total_calls == 0
    assert s.to_public()["total"]["cost_usd"] is None


def test_summarize_skips_corrupt_lines(tmp_path):
    """手改坏 / 写一半崩溃留下的坏行：跳过，不让整个聚合失败。"""
    path = tmp_path / usage_ledger.LEDGER_NAME
    path.write_text(
        json.dumps({"model": "ok", "prompt_tokens": 5, "completion_tokens": 1,
                    "ts": "2026-12-09T00:00:00+00:00"}) + "\n"
        + "{ 这不是 JSON\n"
        + json.dumps({"no_model_field": True}) + "\n"
        + json.dumps([1, 2, 3]) + "\n",
        encoding="utf-8",
    )
    s = usage_ledger.summarize(store_dir=tmp_path)
    assert s.total_calls == 1
    assert "ok" in s.total


def test_summarize_scans_only_tail_lines(tmp_path, monkeypatch):
    """超过扫描上限的旧行不再计入：deque(maxlen) 只保留账本最后 N 行。"""
    monkeypatch.setattr(usage_ledger, "_MAX_SCAN_LINES", 3)
    path = tmp_path / usage_ledger.LEDGER_NAME
    rows = [{"model": f"m{i}", "prompt_tokens": 1, "completion_tokens": 0,
             "ts": "2026-12-09T00:00:00+00:00"} for i in range(5)]
    path.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")

    s = usage_ledger.summarize(store_dir=tmp_path)
    assert s.total_calls == 3
    assert set(s.total) == {"m2", "m3", "m4"}          # 只保留最后 3 行


def test_cost_is_none_when_price_unknown(tmp_path, monkeypatch):
    """目录里查不到这个模型 → cost_usd 必须是 None，不能是 0。

    0 会被读成"这个模型免费"，是错的信号。
    """
    monkeypatch.setattr(usage_ledger, "_price_for", lambda *a, **k: None)
    cost = usage_ledger.record(Usage(prompt_tokens=1000, completion_tokens=100),
                              "unknown-model", store_dir=tmp_path)
    assert cost is None
    s = usage_ledger.summarize(store_dir=tmp_path)
    assert s.total["unknown-model"].cost_usd is None
    # 但 token 还是要记 —— 查不到价不等于没花钱
    assert s.total["unknown-model"].prompt_tokens == 1000
    assert s.to_public()["total"]["cost_usd"] is None


def test_cost_computed_when_price_known(tmp_path, monkeypatch):
    """有价格时按 USD/百万 token 算；缓存读按缓存价（更便宜）单算。"""
    # 输入 3.0 / 输出 15.0 / 缓存读 0.3（每百万 token）
    monkeypatch.setattr(usage_ledger, "_price_for",
                        lambda *a, **k: (3.0, 15.0, 0.3))
    usage = Usage(prompt_tokens=1_000_000, completion_tokens=1_000_000,
                  cache_read_tokens=500_000)
    cost = usage_ledger.record(usage, "priced-model", store_dir=tmp_path)
    # 正常输入 50 万 × 3.0 = 1.5；缓存读 50 万 × 0.3 = 0.15；输出 100 万 × 15 = 15
    assert cost == pytest.approx(16.65, rel=1e-6)


def test_status_shape(tmp_path):
    usage_ledger.record(Usage(prompt_tokens=10, completion_tokens=2),
                        "m", store_dir=tmp_path)
    payload = usage_ledger.status(store_dir=tmp_path)
    assert payload["ledger_exists"] is True
    assert payload["today"]["calls"] == 1
    assert payload["total"]["calls"] == 1
    assert "note" in payload          # 估算口径的免责声明必须在


def test_clear_removes_ledger(tmp_path):
    usage_ledger.record(Usage(prompt_tokens=10, completion_tokens=2),
                        "m", store_dir=tmp_path)
    assert usage_ledger.clear(store_dir=tmp_path) is True
    assert not (tmp_path / usage_ledger.LEDGER_NAME).exists()
    # 再清一次（文件已不在）也算成功
    assert usage_ledger.clear(store_dir=tmp_path) is True


def test_record_survives_unwritable_dir(tmp_path):
    """目录写不进去 → 只返回 None，不抛（回合不能因为记账失败而挂）。"""
    blocker = tmp_path / "blocker"
    blocker.write_text("我是文件，不是目录", encoding="utf-8")
    # store_dir 指向一个"文件"，mkdir 会失败
    assert usage_ledger.record(Usage(prompt_tokens=1, completion_tokens=1),
                               "m", store_dir=blocker) is None
