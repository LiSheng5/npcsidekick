"""LLM 三件套配置测试 —— 用户自配 / 配置优先 / 缺配置响亮提示（全零网络）。

口径：模型与端点由用户自己配，不绑厂商；显式端点永不被推断覆盖；
配不齐时服务照起、/api/talk 走角色卡 rules 兜底，并把缺哪几项写出来。
"""
from __future__ import annotations

import json
import types
from pathlib import Path

import pytest

from core import factory
from core.openai_provider import OpenAIProvider


@pytest.fixture
def clean_llm(tmp_store):
    """每个用例前后都清掉页面设置与落盘文件（不污染别的用例）。

    落盘文件在注入的 tmp store 里（llm_config.json 与记忆卡同目录），
    用例里读写它都要显式传 store_dir=tmp_store。
    运行时覆盖走公开的 reset_runtime_overrides，不直接摸私有字典。
    """
    from core import llm_runtime

    llm_runtime.reset_runtime_overrides()
    path = tmp_store / "llm_config.json"
    if path.exists():
        path.unlink()
    yield llm_runtime
    llm_runtime.reset_runtime_overrides()
    if path.exists():
        path.unlink()


def _provider(**kwargs) -> OpenAIProvider:
    """不联网的 Provider 实例（只测参数拼装，不发请求）。"""
    return OpenAIProvider(api_key="k", base_url="http://localhost:11434/v1",
                          model="m", **kwargs)


# ── 端点解析：配置优先 ────────────────────────────────────

def test_configured_base_url_wins():
    """回归：显式端点不再被厂商推断覆盖（以前会被强行改回官方地址）。"""
    provider = factory.create_provider(api_key="k", model_name="deepseek-v4-pro",
                                       base_url="https://my-gateway.local/v1")
    assert provider.base_url == "https://my-gateway.local/v1"


def test_inferred_base_url_when_not_configured():
    provider = factory.create_provider(api_key="k", model_name="deepseek-v4-pro")
    assert provider.base_url == "https://api.deepseek.com"


def test_unknown_model_without_base_url_raises():
    with pytest.raises(ValueError) as exc:
        factory.create_provider(api_key="k", model_name="my-custom-model")
    assert "NPC_BASE_URL" in str(exc.value)


def test_provider_keywords_cover_popular_vendors():
    assert factory.detect_provider_name("deepseek-v4-flash") == "deepseek"
    assert factory.detect_provider_name("qwen-plus") == "qwen"
    assert factory.detect_provider_name("kimi-k3") == "moonshot"
    assert factory.detect_provider_name("doubao-pro-32k") == "ark"
    assert factory.detect_provider_name("grok-4") == "xai"
    assert factory.detect_provider_name("gemini-3-pro") == "gemini"
    assert factory.detect_provider_name("claude-fable-5") == "claude"
    assert factory.detect_provider_name("glm-5.2") == "zhipu"
    assert factory.detect_provider_name("totally-unknown-9b") == "unknown"


def test_vendor_choices_single_source():
    """控制台「厂商直连」下拉与端点表同源：端点只来自 KNOWN_BASE_URLS。"""
    from core import vendor

    choices = vendor.vendor_choices()
    known = set(vendor.KNOWN_BASE_URLS.values())

    assert choices and all(c["base_url"] in known for c in choices)
    assert len({c["base_url"] for c in choices}) == len(choices)      # 下拉里没有重复地址
    assert len({c["label"] for c in choices}) == len(choices)

    # 回归：这几家以前只能手填端点（后端认得、下拉里没有）
    urls = {c["base_url"] for c in choices}
    for key in ("ark", "hunyuan", "baidu", "siliconflow", "minimax", "step", "yi", "baichuan"):
        assert vendor.KNOWN_BASE_URLS[key] in urls


# ── 三件套状态 ───────────────────────────────────────────

def test_resolve_llm_config_reports_every_missing_item():
    status = factory.resolve_llm_config(api_key="", model_name="", base_url="")
    assert status["ready"] is False
    assert status["missing"] == ["NPC_API_KEY", "AGENT_MODEL", "NPC_BASE_URL"]


def test_resolve_llm_config_infers_endpoint_from_model():
    status = factory.resolve_llm_config(api_key="k", model_name="gpt-5", base_url="")
    assert status["ready"] is True
    assert status["source"] == "inferred"
    assert status["base_url"] == "https://api.openai.com/v1"


def test_resolve_llm_config_prefers_configured_endpoint():
    status = factory.resolve_llm_config(api_key="k", model_name="whatever-model",
                                        base_url="http://localhost:11434/v1")
    assert status["ready"] is True
    assert status["source"] == "configured"
    assert status["base_url"] == "http://localhost:11434/v1"


def test_resolve_llm_config_unknown_model_needs_endpoint():
    status = factory.resolve_llm_config(api_key="k", model_name="whatever-model", base_url="")
    assert status["ready"] is False
    assert status["missing"] == ["NPC_BASE_URL"]


def test_hint_list_is_actionable():
    hints = factory.hint_list(["NPC_API_KEY", "AGENT_MODEL"])
    assert hints[0] == "NPC_API_KEY"                       # 旧 key 变量名的别名已删除
    assert "AGENT_MODEL" in hints[1]


# ── 上下文预算读取（core/config.budget_*，装配层只收传参）─────

def test_budget_history_hard_cap_default_follows_context_window(clean_llm, monkeypatch, tmp_store):
    """未显式设置 → 硬上限 = 上下文窗口 × 0.7（现算）；显式设置了以它为准。"""
    from core import config

    monkeypatch.delenv("NPC_BUDGET_HISTORY", raising=False)
    monkeypatch.setenv("NPC_CONTEXT_WINDOW", "100000")
    assert config.budget_history(store_dir=tmp_store) == 70000

    monkeypatch.setenv("NPC_CONTEXT_WINDOW", "8000")       # 现读可热切，不用重启
    assert config.budget_history(store_dir=tmp_store) == 5600

    monkeypatch.setenv("NPC_BUDGET_HISTORY", "123")
    assert config.budget_history(store_dir=tmp_store) == 123


# ── 上下文窗口：三层合并 / 下限校验 / 热切 ─────────────

def test_context_window_default_and_three_layer_priority(clean_llm, tmp_store, monkeypatch):
    """默认 300000；优先级 页面 > store/llm_config.json > 环境变量。"""
    from core import config

    monkeypatch.delenv("NPC_CONTEXT_WINDOW", raising=False)
    assert config.context_window(store_dir=tmp_store) == 300_000      # 三层都没设 → 默认

    monkeypatch.setenv("NPC_CONTEXT_WINDOW", "32000")
    assert config.context_window(store_dir=tmp_store) == 32000        # 环境变量

    (tmp_store / "llm_config.json").write_text(
        json.dumps({"context_window": 128000}), encoding="utf-8")
    assert config.context_window(store_dir=tmp_store) == 128000       # 文件 > 环境变量

    clean_llm.apply_llm_settings({"context_window": 300000}, store_dir=tmp_store)
    (tmp_store / "llm_config.json").write_text(
        json.dumps({"context_window": 128000}), encoding="utf-8")
    assert config.context_window(store_dir=tmp_store) == 300000       # 页面 > 文件


def test_context_window_page_rejects_invalid(clean_llm, tmp_store):
    """写入校验：整数且 ≥ 8000，非法值被拒（400），不留脏数据。"""
    from core import config

    for bad in (7999, 0, -5, "abc", "8000.5", 10000.5, True):
        with pytest.raises(ValueError):
            clean_llm.apply_llm_settings({"context_window": bad}, store_dir=tmp_store)
    assert config.context_window(store_dir=tmp_store) == 300_000      # 被拒 = 不留脏数据

    clean_llm.apply_llm_settings({"context_window": "300000"}, store_dir=tmp_store)  # 无损字符串也认
    assert config.context_window(store_dir=tmp_store) == 300000
    saved = json.loads((tmp_store / "llm_config.json").read_text("utf-8"))
    assert saved["context_window"] == 300000


def test_context_window_empty_string_clears_page_setting(clean_llm, tmp_store, monkeypatch):
    """空串 = 清掉页面设置（内存 + 文件），回落到环境变量 / 默认窗口。"""
    from core import config

    monkeypatch.setenv("NPC_CONTEXT_WINDOW", "32000")
    clean_llm.apply_llm_settings({"context_window": 128000}, store_dir=tmp_store)
    assert config.context_window(store_dir=tmp_store) == 128000
    saved = json.loads((tmp_store / "llm_config.json").read_text("utf-8"))
    assert saved["context_window"] == 128000

    clean_llm.apply_llm_settings({"context_window": ""}, store_dir=tmp_store)
    assert config.context_window(store_dir=tmp_store) == 32000       # 回落环境变量
    saved = json.loads((tmp_store / "llm_config.json").read_text("utf-8"))
    assert "context_window" not in saved

    # 空白串同样算清空；清空后仍可重新设置
    clean_llm.apply_llm_settings({"context_window": 64000}, store_dir=tmp_store)
    assert config.context_window(store_dir=tmp_store) == 64000
    clean_llm.apply_llm_settings({"context_window": "   "}, store_dir=tmp_store)
    assert config.context_window(store_dir=tmp_store) == 32000

    monkeypatch.delenv("NPC_CONTEXT_WINDOW", raising=False)
    assert config.context_window(store_dir=tmp_store) == 300_000     # 再回落默认


def test_context_window_invalid_reads_fall_back_to_default(clean_llm, tmp_store, monkeypatch):
    """读到坏值（env 写错 / 文件写坏）→ 回落默认并告警一次，不炸。"""
    from core import config

    monkeypatch.setenv("NPC_CONTEXT_WINDOW", "1000")       # 低于下限
    assert config.context_window(store_dir=tmp_store) == 300_000

    monkeypatch.setenv("NPC_CONTEXT_WINDOW", "abc")
    assert config.context_window(store_dir=tmp_store) == 300_000

    (tmp_store / "llm_config.json").write_text(
        json.dumps({"context_window": "oops"}), encoding="utf-8")
    assert config.context_window(store_dir=tmp_store) == 300_000

    monkeypatch.setenv("NPC_CONTEXT_WINDOW", "8000")
    (tmp_store / "llm_config.json").unlink()
    assert config.context_window(store_dir=tmp_store) == 8000          # 好值照常生效


def test_context_window_hot_switch_moves_summary_limit(clean_llm, tmp_store, monkeypatch):
    """改值不重启即生效：压缩触发线随窗口移动。"""
    import chatlog

    monkeypatch.setenv("NPC_SUMMARY_RATIO", "0.4")
    monkeypatch.setenv("NPC_CONTEXT_WINDOW", "32000")
    assert chatlog.summary_limit(store_dir=tmp_store) == 12800

    clean_llm.apply_llm_settings({"context_window": 300000}, store_dir=tmp_store)
    assert chatlog.summary_limit(store_dir=tmp_store) == 120000


def test_state_returns_context_window(tmp_store, write_persona, make_app_client,
                                      clean_llm, monkeypatch):
    monkeypatch.setenv("NPC_CONTEXT_WINDOW", "32000")
    state = make_app_client().get("/api/state").json()
    assert state["context_window"] == 32000


# ── 逃生舱：NPC_LLM_EXTRA_BODY ───────────────────────────

def test_extra_body_lands_in_request_body(monkeypatch):
    monkeypatch.setenv("NPC_LLM_EXTRA_BODY", '{"reasoning": {"effort": "high"}}')
    kwargs = _provider()._apply_extra_body({"model": "m", "messages": []})
    assert kwargs["extra_body"] == {"reasoning": {"effort": "high"}}


def test_extra_body_top_level_keys_override(monkeypatch):
    monkeypatch.setenv("NPC_LLM_EXTRA_BODY",
                       '{"max_completion_tokens": 4096, "temperature": 1}')
    kwargs = _provider()._apply_extra_body(
        {"model": "m", "messages": [], "temperature": 0.2})
    assert kwargs["max_completion_tokens"] == 4096
    assert kwargs["temperature"] == 1


def test_extra_body_overrides_thinking(monkeypatch):
    monkeypatch.setenv("NPC_LLM_EXTRA_BODY", '{"thinking": {"type": "disabled"}}')
    kwargs = _provider()._apply_extra_body(
        {"model": "m", "extra_body": {"thinking": {"type": "enabled"}}})
    assert kwargs["extra_body"]["thinking"] == {"type": "disabled"}


def test_extra_body_bad_json_is_ignored(monkeypatch):
    monkeypatch.setenv("NPC_LLM_EXTRA_BODY", "{ not json")
    provider = _provider()
    assert provider._user_body() == {}
    assert "extra_body" not in provider._apply_extra_body({"model": "m"})


def test_extra_body_can_be_injected_directly():
    assert _provider(extra_body={"seed": 7})._user_body() == {"seed": 7}


# ── server 侧：缺配置响亮提示 ────────────────────────────

def test_state_reports_missing_llm_config(tmp_store, write_persona, make_app_client,
                                          monkeypatch):
    from core import config
    import server

    monkeypatch.setattr(config, "api_key", lambda: "")
    monkeypatch.delenv("AGENT_MODEL", raising=False)
    monkeypatch.delenv("NPC_MODEL", raising=False)
    monkeypatch.delenv("NPC_BASE_URL", raising=False)

    llm = make_app_client().get("/api/state").json()["llm"]

    assert server.llm_config_status(store_dir=tmp_store)["ready"] is False
    assert llm["ready"] is False
    assert "AGENT_MODEL" in llm["missing"]
    assert "NPC_API_KEY" in llm["missing"]


def test_build_default_client_returns_none_when_unconfigured(tmp_store, monkeypatch):
    from core import config
    import server

    monkeypatch.setattr(config, "api_key", lambda: "")
    monkeypatch.delenv("AGENT_MODEL", raising=False)
    monkeypatch.delenv("NPC_BASE_URL", raising=False)

    assert server.build_default_client(store_dir=tmp_store) is None


# ── 页面改配置：立即生效 + 落盘保留 ───────────────────────

def test_apply_llm_settings_switches_brain(clean_llm, monkeypatch, tmp_store):
    from core import config

    llm_runtime = clean_llm
    monkeypatch.setattr(config, "api_key", lambda: "sk-test")
    holder: dict = {"client": None}

    status = llm_runtime.apply_llm_settings(
        {"model": "qwen-plus", "base_url": "https://dash.example/v1", "reasoning_effort": "high"},
        holder, store_dir=tmp_store)

    assert status["ready"] is True and status["model"] == "qwen-plus"
    assert status["reasoning_effort"] == "high"
    assert holder["client"] is not None                     # 立即换脑
    assert holder["client"].provider.base_url == "https://dash.example/v1"
    assert holder["client"].model == "qwen-plus"

    saved = json.loads((tmp_store / "llm_config.json").read_text("utf-8"))
    assert saved["model"] == "qwen-plus" and saved["reasoning_effort"] == "high"


def test_settings_survive_runtime_clear(clean_llm, monkeypatch, tmp_store):
    """用户要求：页面改的值下次启动还在 —— 清掉内存（模拟重启）后应来自文件。"""
    from core import config

    llm_runtime = clean_llm
    monkeypatch.setattr(config, "api_key", lambda: "sk-test")
    llm_runtime.apply_llm_settings({"model": "qwen-plus", "base_url": "https://dash.example/v1"},
                                   store_dir=tmp_store)

    assert llm_runtime.llm_config_status(store_dir=tmp_store)["origin"] == "runtime"
    llm_runtime.reset_runtime_overrides()                    # 模拟重启（清进程内那层）
    status = llm_runtime.llm_config_status(store_dir=tmp_store)

    assert status["origin"] == "file"
    assert status["model"] == "qwen-plus"


def test_thinking_unsupported_sends_nothing(clean_llm, tmp_store, monkeypatch):
    """不支持深度思考的模型 → 实际一个思考参数都不发（= 安全的关闭）。"""
    llm_runtime = clean_llm
    llm_runtime.apply_llm_settings({"reasoning_effort": "high", "thinking_unsupported": True},
                                   store_dir=tmp_store)

    assert llm_runtime.reasoning_effort(store_dir=tmp_store) == "high"   # 页面上仍显示用户的选择
    assert llm_runtime.thinking_effort(store_dir=tmp_store) is None      # 但下发时一个都不发


def test_apply_rejects_bad_effort(clean_llm):
    with pytest.raises(ValueError):
        clean_llm.apply_llm_settings({"reasoning_effort": "超强"})


def test_apply_accepts_full_effort_set(clean_llm, tmp_store):
    """档位全集（含 minimal/xhigh）页面可存 —— 与 provider 方言映射表同口径，别只认一半。"""
    for value in ("off", "disabled", "none", "minimal", "low", "medium", "high", "xhigh", "max"):
        clean_llm.apply_llm_settings({"reasoning_effort": value}, store_dir=tmp_store)
        assert clean_llm.llm_settings(store_dir=tmp_store)["reasoning_effort"] == value
    with pytest.raises(ValueError):
        clean_llm.apply_llm_settings({"reasoning_effort": "超强"})


def test_apply_rejects_string_bool_for_thinking_unsupported(clean_llm, tmp_store):
    """回归：字符串 "false" 转 bool 是 True —— 必须严格收布尔，别静默把语义翻过来。"""
    with pytest.raises(ValueError):
        clean_llm.apply_llm_settings({"thinking_unsupported": "false"}, store_dir=tmp_store)
    with pytest.raises(ValueError):
        clean_llm.apply_llm_settings({"thinking_unsupported": 1}, store_dir=tmp_store)
    assert clean_llm.llm_settings(store_dir=tmp_store)["thinking_unsupported"] is False


def test_apply_accepts_bool_thinking_unsupported(clean_llm, tmp_store):
    clean_llm.apply_llm_settings({"thinking_unsupported": True}, store_dir=tmp_store)
    assert clean_llm.llm_settings(store_dir=tmp_store)["thinking_unsupported"] is True
    clean_llm.apply_llm_settings({"thinking_unsupported": False}, store_dir=tmp_store)
    assert clean_llm.llm_settings(store_dir=tmp_store)["thinking_unsupported"] is False


def test_console_llm_endpoints(tmp_store, write_persona, make_app_client, clean_llm, monkeypatch):
    from core import config

    monkeypatch.setattr(config, "api_key", lambda: "sk-test")
    client = make_app_client()

    ok = client.put("/api/llm", json={
        "model": "qwen-plus", "base_url": "https://dash.example/v1", "reasoning_effort": "low"})
    assert ok.status_code == 200
    assert ok.json()["model"] == "qwen-plus"
    assert ok.json()["reasoning_effort"] == "low"

    bad = client.put("/api/llm", json={"reasoning_effort": "超强"})
    assert bad.status_code == 400

    got = client.get("/api/llm").json()
    assert got["model"] == "qwen-plus" and got["origin"] == "runtime"
    assert any(v["base_url"] == "https://api.deepseek.com" for v in got["vendors"])

    assert client.delete("/api/llm").status_code == 200
    assert client.get("/api/llm").json()["origin"] == "env"


# ── key 安全（业界共识：敏感分离 / 掩码不回原文 / 不进仓库）──

def test_mask_secret_keeps_head_tail():
    from core import llm_runtime

    assert llm_runtime.mask_secret("") == ""
    assert llm_runtime.mask_secret("short") == "sh…"
    assert llm_runtime.mask_secret("sk-1234567890abcdef") == "sk-…cdef"


def test_scrub_removes_key_from_text(monkeypatch):
    from core import config, llm_runtime

    monkeypatch.setattr(config, "api_key", lambda: "sk-SUPERSECRET123456")
    assert "SUPERSECRET" not in llm_runtime.scrub("失败: Bearer sk-SUPERSECRET123456 无效")
    assert llm_runtime.scrub("普通错误") == "普通错误"


def test_api_key_status_never_returns_raw(monkeypatch):
    from core import config, llm_runtime

    monkeypatch.setattr(config, "api_key", lambda: "sk-SUPERSECRET123456")
    status = llm_runtime.api_key_status()

    assert status["present"] is True
    assert status["masked"] != "sk-SUPERSECRET123456"
    assert "SUPERSECRET" not in json.dumps(status)


def test_apply_rejects_credential_fields(clean_llm):
    """护栏：token/authorization/secret/password 这类字段响亮拒绝（api_key 是唯一例外）。"""
    for field in ("token", "authorization", "secret", "password"):
        with pytest.raises(ValueError):
            clean_llm.apply_llm_settings({field: "xxx"})


def test_saved_llm_file_has_no_secret_when_key_not_filled(clean_llm, monkeypatch, tmp_store):
    """没在页面填 key → 文件里不该出现环境变量那把 key。"""
    from core import config

    monkeypatch.setattr(config, "api_key", lambda: "sk-SUPERSECRET123456")
    clean_llm.apply_llm_settings({"model": "qwen-plus", "base_url": "https://dash.example/v1"},
                                 store_dir=tmp_store)

    raw = (tmp_store / "llm_config.json").read_text("utf-8")
    assert "SUPERSECRET" not in raw
    assert set(json.loads(raw)) <= set(clean_llm._LLM_FIELDS)


# ── 页面填 key（方案 C：明文落盘 + 醒目提示 + 接口只回掩码）──

def test_page_key_stored_plain_but_never_echoed(clean_llm, monkeypatch, tmp_store):
    from core import config

    monkeypatch.setattr(config, "api_key", lambda: "sk-FROMENV000000")
    status = clean_llm.apply_llm_settings({"api_key": "sk-FROMPAGE999999"},
                                          store_dir=tmp_store)

    assert status["api_key"]["from_page"] is True
    assert status["api_key"]["masked"] == "sk-…9999"
    assert "FROMPAGE" not in json.dumps(status)          # 接口绝不回原文
    assert clean_llm.effective_api_key(store_dir=tmp_store) == "sk-FROMPAGE999999"   # 页面填的优先

    raw = json.loads((tmp_store / "llm_config.json").read_text("utf-8"))
    assert raw["api_key"] == "sk-FROMPAGE999999"          # 落盘就是明文（方案 C 的代价）
    assert "不要分享" in raw["_warning"]                   # 文件自带警告


def test_page_key_clear_falls_back_to_env(clean_llm, monkeypatch, tmp_store):
    from core import config

    monkeypatch.setattr(config, "api_key", lambda: "sk-FROMENV000000")
    clean_llm.apply_llm_settings({"api_key": "sk-FROMPAGE999999"}, store_dir=tmp_store)
    assert clean_llm.effective_api_key(store_dir=tmp_store) == "sk-FROMPAGE999999"

    status = clean_llm.apply_llm_settings({"api_key": ""}, store_dir=tmp_store)   # 清空 = 回到环境变量

    assert clean_llm.effective_api_key(store_dir=tmp_store) == "sk-FROMENV000000"
    assert status["api_key"]["from_page"] is False
    assert "api_key" not in json.loads((tmp_store / "llm_config.json").read_text("utf-8"))


def test_endpoints_never_echo_key(tmp_store, write_persona, make_app_client, clean_llm,
                                  monkeypatch):
    """key 无论来自页面填写还是环境变量，/api/state 与 /api/llm 都只回掩码、绝不回原文。"""
    from core import config

    monkeypatch.setattr(config, "api_key", lambda: "sk-FROMENV000000")
    client = make_app_client()

    put = client.put("/api/llm", json={"api_key": "sk-FROMPAGE999999"})
    assert put.status_code == 200
    assert "FROMPAGE" not in put.text

    for path in ("/api/state", "/api/llm"):
        assert "FROMPAGE" not in client.get(path).text   # 页面填的 key 生效期间

    assert client.put("/api/llm", json={"token": "xxx"}).status_code == 400

    client.put("/api/llm", json={"api_key": ""})         # 清空 → 回到环境变量的 key
    for path in ("/api/state", "/api/llm"):
        assert "FROMENV" not in client.get(path).text    # 环境变量的 key 同样不回显

    bad = client.put("/api/llm", json={"token": "xxx"})
    assert bad.status_code == 400
    assert "不接受" in bad.json()["detail"]


def test_gitignore_covers_secret_files():
    """防回归：这几个文件绝不能进仓库（以后误删 .gitignore 行会红）。"""
    text = (Path(__file__).resolve().parents[1] / ".gitignore").read_text("utf-8")
    for name in ("api_key.txt", "store/"):
        assert name in text


# ── api_key.txt 权限：只检测，不自动改 ────────────────────

def test_perm_check_skips_non_windows(tmp_path, monkeypatch):
    from core import llm_runtime

    monkeypatch.setattr(llm_runtime.os, "name", "posix")
    target = tmp_path / "api_key.txt"
    target.write_text("sk-x", encoding="utf-8")

    assert llm_runtime.scan_key_file_perm(target) is None


def test_perm_check_skips_missing_file(tmp_path, monkeypatch):
    from core import llm_runtime

    monkeypatch.setattr(llm_runtime.os, "name", "nt")
    assert llm_runtime.scan_key_file_perm(tmp_path / "不存在.txt") is None


def test_perm_check_detects_world_readable(tmp_path, monkeypatch):
    from core import llm_runtime

    monkeypatch.setattr(llm_runtime.os, "name", "nt")
    monkeypatch.setenv("USERNAME", "me")
    target = tmp_path / "api_key.txt"
    target.write_text("sk-x", encoding="utf-8")
    out = f"{target} BUILTIN\\Users:(R)\r\n NT AUTHORITY\\SYSTEM:(F)\r\n"
    monkeypatch.setattr(llm_runtime.subprocess, "run",
                        lambda *a, **k: types.SimpleNamespace(stdout=out, returncode=0))

    hint = llm_runtime.scan_key_file_perm(target)

    assert hint is not None
    assert "icacls" in hint and str(target) in hint
    assert "me:(R,W)" in hint                      # 给的命令是可直接复制的
    assert "不会自动改" in hint


def test_perm_check_decodes_gbk_output(tmp_path, monkeypatch):
    """回归：中文 Windows 的 icacls 输出是 GBK —— 按 UTF-8 硬解会静默丢提示。"""
    from core import llm_runtime

    monkeypatch.setattr(llm_runtime.os, "name", "nt")
    monkeypatch.setenv("USERNAME", "me")
    target = tmp_path / "api_key.txt"
    target.write_text("sk-x", encoding="utf-8")
    # 带中文账户名的 GBK 字节：不是合法 UTF-8，必须走 ANSI 代码页兜底
    out = f"{target} BUILTIN\\Users:(R) DESKTOP\\用户:(R)\r\n".encode("gbk")
    monkeypatch.setattr(llm_runtime.subprocess, "run",
                        lambda *a, **k: types.SimpleNamespace(stdout=out, returncode=0))

    hint = llm_runtime.scan_key_file_perm(target)

    assert hint is not None and "icacls" in hint


def test_perm_check_quiet_when_private(tmp_path, monkeypatch):
    from core import llm_runtime

    monkeypatch.setattr(llm_runtime.os, "name", "nt")
    target = tmp_path / "api_key.txt"
    target.write_text("sk-x", encoding="utf-8")
    out = f"{target} NT AUTHORITY\\SYSTEM:(F)\r\n DESKTOP\\me:(F)\r\n"
    monkeypatch.setattr(llm_runtime.subprocess, "run",
                        lambda *a, **k: types.SimpleNamespace(stdout=out, returncode=0))

    assert llm_runtime.scan_key_file_perm(target) is None


def test_perm_check_covers_stored_page_key(tmp_path, monkeypatch):
    """页面存了明文 key 的文件也要一起提示（方案 C 之后 llm_config.json 也是明文库）。"""
    from core import llm_runtime

    monkeypatch.setattr(llm_runtime.os, "name", "nt")
    monkeypatch.setenv("USERNAME", "me")
    (tmp_path / "llm_config.json").write_text(
        json.dumps({"api_key": "sk-x", "_warning": "…"}), encoding="utf-8")

    def fake(cmd, *a, **k):
        target = cmd[1]
        return types.SimpleNamespace(
            stdout=f"{target} BUILTIN\\Users:(R)\r\n", returncode=0)

    monkeypatch.setattr(llm_runtime.subprocess, "run", fake)

    hint = llm_runtime.key_perm_hint(refresh=True, store_dir=tmp_path)

    assert hint and "llm_config.json" in hint          # 提示里点名这个文件
    assert "icacls" in hint


def test_perm_check_silent_when_icacls_fails(tmp_path, monkeypatch):
    from core import llm_runtime

    monkeypatch.setattr(llm_runtime.os, "name", "nt")
    target = tmp_path / "api_key.txt"
    target.write_text("sk-x", encoding="utf-8")

    def boom(*a, **k):
        raise OSError("icacls 不存在")

    monkeypatch.setattr(llm_runtime.subprocess, "run", boom)

    assert llm_runtime.scan_key_file_perm(target) is None


# ── 家规：配置项现读（绝不 import 时缓存）─────────────────

def test_config_is_read_live_not_cached(monkeypatch):
    """`core/config.py` 每次调用都现读环境变量 —— 旧实现（import 时快照）会在这里失败。"""
    from core import config

    monkeypatch.setenv("NPC_API_KEY", "sk-first")
    monkeypatch.setenv("AGENT_MODEL", "model-a")
    monkeypatch.setenv("NPC_BASE_URL", "https://first.example/v1")
    assert config.api_key() == "sk-first"
    assert config.model_name() == "model-a"
    assert config.base_url() == "https://first.example/v1"

    monkeypatch.setenv("NPC_API_KEY", "sk-second")
    monkeypatch.setenv("AGENT_MODEL", "model-b")
    monkeypatch.setenv("NPC_BASE_URL", "https://second.example/v1")
    assert config.api_key() == "sk-second"          # 快照实现这里仍是 sk-first
    assert config.model_name() == "model-b"
    assert config.base_url() == "https://second.example/v1"


# ── 远端模型列表（POST /api/llm/models，全零外网）──────────

class _FakeResp:
    """假 httpx.Response —— list_remote_models 只用到 status_code / json() / text。"""

    def __init__(self, status_code=200, payload=None, text=""):
        self.status_code = status_code
        self._payload = payload
        self.text = text or (json.dumps(payload, ensure_ascii=False)
                             if payload is not None else "")

    def json(self):
        if self._payload is None:
            raise ValueError("not json")
        return self._payload


def test_list_models_parses_openai_format(tmp_store, monkeypatch):
    """标准 `{"data": [{"id": ...}]}` → 去重 + 排序后回给页面。"""
    from core import llm_runtime

    def fake_get(url, headers=None, timeout=None):
        assert url == "https://gw.example/v1/models"
        assert headers["Authorization"] == "Bearer sk-cand"
        return _FakeResp(payload={"data": [{"id": "b-model"}, {"id": "a-model"}, {"id": "b-model"}]})

    monkeypatch.setattr("httpx.get", fake_get)
    res = llm_runtime.list_remote_models(base_url="https://gw.example/v1",
                                         api_key="sk-cand", store_dir=tmp_store)
    assert res["ok"] is True
    assert res["models"] == ["a-model", "b-model"]
    assert res["count"] == 2


def test_list_models_accepts_loose_payload_shapes(tmp_store, monkeypatch):
    """部分网关回 {"models": [...]} 或裸数组 —— 都认。"""
    from core import llm_runtime

    monkeypatch.setattr("httpx.get", lambda *a, **k: _FakeResp(payload={"models": ["m2", "m1"]}))
    res = llm_runtime.list_remote_models(base_url="http://x/v1", api_key="k", store_dir=tmp_store)
    assert res["models"] == ["m1", "m2"]

    monkeypatch.setattr("httpx.get", lambda *a, **k: _FakeResp(payload=["plain-1"]))
    res = llm_runtime.list_remote_models(base_url="http://x/v1", api_key="k", store_dir=tmp_store)
    assert res["models"] == ["plain-1"]


def test_list_models_infers_endpoint_from_model(tmp_store, monkeypatch):
    """没配端点时按模型名推断（口径与 resolve_llm_config 一致）。"""
    from core import llm_runtime

    seen: dict = {}

    def fake_get(url, headers=None, timeout=None):
        seen["url"] = url
        return _FakeResp(payload={"data": [{"id": "m"}]})

    monkeypatch.setattr("httpx.get", fake_get)
    monkeypatch.setattr(llm_runtime, "llm_settings",
                        lambda store_dir=None: {"model": "deepseek-v4-pro", "base_url": ""})
    monkeypatch.setattr(llm_runtime, "effective_api_key", lambda store_dir=None: "k")
    res = llm_runtime.list_remote_models(store_dir=tmp_store)
    assert res["ok"] is True
    assert seen["url"] == "https://api.deepseek.com/models"


def test_list_models_missing_key_or_endpoint_is_soft_failure(tmp_store, monkeypatch):
    """拉不到不抛异常：ok=False + 人话 error，前端回落手输模型名。"""
    from core import llm_runtime

    monkeypatch.setattr(llm_runtime, "effective_api_key", lambda store_dir=None: "")
    monkeypatch.setattr(llm_runtime, "llm_settings",
                        lambda store_dir=None: {"model": "m", "base_url": ""})
    res = llm_runtime.list_remote_models(store_dir=tmp_store)
    assert res["ok"] is False and "API Key" in res["error"]

    monkeypatch.setattr(llm_runtime, "effective_api_key", lambda store_dir=None: "k")
    monkeypatch.setattr(llm_runtime, "llm_settings",
                        lambda store_dir=None: {"model": "", "base_url": ""})
    res = llm_runtime.list_remote_models(store_dir=tmp_store)
    assert res["ok"] is False and "端点" in res["error"]


def test_list_models_error_paths(tmp_store, monkeypatch):
    """401 / 404 / 连不上 / 非 JSON / 空列表 —— 全部软失败并说清怎么办。"""
    from core import llm_runtime

    monkeypatch.setattr("httpx.get", lambda *a, **k: _FakeResp(status_code=401))
    res = llm_runtime.list_remote_models(base_url="http://x/v1", api_key="k", store_dir=tmp_store)
    assert res["ok"] is False and "key" in res["error"]

    monkeypatch.setattr("httpx.get", lambda *a, **k: _FakeResp(status_code=404))
    res = llm_runtime.list_remote_models(base_url="http://x/v1", api_key="k", store_dir=tmp_store)
    assert res["ok"] is False and "模型名" in res["error"]

    def boom(*a, **k):
        raise OSError("connection refused")

    monkeypatch.setattr("httpx.get", boom)
    res = llm_runtime.list_remote_models(base_url="http://x/v1", api_key="k", store_dir=tmp_store)
    assert res["ok"] is False and "连不上" in res["error"]

    monkeypatch.setattr("httpx.get", lambda *a, **k: _FakeResp(status_code=200, payload=None,
                                                               text="not-json"))
    res = llm_runtime.list_remote_models(base_url="http://x/v1", api_key="k", store_dir=tmp_store)
    assert res["ok"] is False and "JSON" in res["error"]

    monkeypatch.setattr("httpx.get", lambda *a, **k: _FakeResp(payload={"data": []}))
    res = llm_runtime.list_remote_models(base_url="http://x/v1", api_key="k", store_dir=tmp_store)
    assert res["ok"] is False and "模型名" in res["error"]


def test_console_route_llm_models(make_app_client, monkeypatch):
    """POST /api/llm/models：候选值试连 → 200 列表；白名单外字段 → 400。"""
    monkeypatch.setattr("httpx.get",
                        lambda *a, **k: _FakeResp(payload={"data": [{"id": "m1"}, {"id": "m2"}]}))
    client = make_app_client()
    res = client.post("/api/llm/models", json={"base_url": "http://gw/v1", "api_key": "sk-1"})
    assert res.status_code == 200
    data = res.json()
    assert data["ok"] is True and data["models"] == ["m1", "m2"]

    bad = client.post("/api/llm/models", json={"token": "x"})
    assert bad.status_code == 400
    bad = client.post("/api/llm/models", json=[1, 2])
    assert bad.status_code == 400


def test_console_route_llm_models_soft_failure(make_app_client, monkeypatch):
    """端点不支持 /models：照样 200 + ok=False —— 这是回落手输的正常路径。"""
    monkeypatch.setattr("httpx.get", lambda *a, **k: _FakeResp(status_code=404))
    client = make_app_client()
    res = client.post("/api/llm/models", json={"base_url": "http://gw/v1", "api_key": "sk-1"})
    assert res.status_code == 200
    data = res.json()
    assert data["ok"] is False and "模型名" in data["error"]


# ── 模型页「发一句测试」（POST /api/llm/test，全零外网）──────────

_READY_STATUS = {
    "ready": True, "model": "m-test", "base_url": "http://gw/v1",
    "missing": [], "source": "configured",
}


def _patch_ready_llm(monkeypatch, secret="sk-test-123456"):
    from core import llm_runtime

    monkeypatch.setattr(llm_runtime, "llm_config_status",
                        lambda store_dir=None: dict(_READY_STATUS))
    monkeypatch.setattr(llm_runtime, "effective_api_key",
                        lambda store_dir=None: secret)


class _BoomProvider:
    model_name = "m-test"

    def __init__(self, secret):
        self.secret = secret

    def chat(self, *a, **kw):
        raise RuntimeError(f"401 Unauthorized: incorrect api key {self.secret} provided")

    def close(self):
        return None


def test_console_route_llm_test_success(make_app_client, tmp_store, monkeypatch, make_provider):
    """成功：返回 ok / 耗时 / 回复；不写聊天记录与记忆，用量照常记入账本。"""
    from core import usage_ledger

    _patch_ready_llm(monkeypatch)
    provider = make_provider(turns=[{"text": "pong",
                                     "usage": {"prompt_tokens": 7, "completion_tokens": 2}}])
    monkeypatch.setattr("core.factory.create_provider", lambda **kw: provider)
    client = make_app_client()
    res = client.post("/api/llm/test")
    assert res.status_code == 200
    data = res.json()
    assert data["ok"] is True
    assert data["reply"] == "pong"
    assert data["error"] is None
    assert isinstance(data["elapsed_ms"], int) and data["elapsed_ms"] >= 0
    assert provider.chat_calls and provider.chat_calls[0]["tools"] is None
    assert not list(tmp_store.glob("*chat*"))
    assert not list(tmp_store.glob("*memory*"))
    lines = (tmp_store / usage_ledger.LEDGER_NAME).read_text("utf-8").strip().splitlines()
    assert len(lines) == 1
    assert json.loads(lines[0])["purpose"] == "llm_test"


def test_console_route_llm_test_key_error_scrubbed(make_app_client, tmp_store, monkeypatch):
    """key 错误：200 + ok=False，错误信息脱敏截断，不含 key 原文。"""
    secret = "sk-super-secret-123456"
    _patch_ready_llm(monkeypatch, secret=secret)
    monkeypatch.setattr("core.factory.create_provider",
                        lambda **kw: _BoomProvider(secret))
    client = make_app_client()
    res = client.post("/api/llm/test")
    assert res.status_code == 200
    data = res.json()
    assert data["ok"] is False
    assert isinstance(data["elapsed_ms"], int) and data["elapsed_ms"] >= 0
    assert secret not in data["error"]
    assert "401" in data["error"]
    assert len(data["error"]) <= 240


def test_console_route_llm_test_unconfigured(make_app_client, tmp_store, monkeypatch):
    """未配置：不创建客户端、不联网，直接回缺项（中文名，不暴露变量名）。"""
    from core import llm_runtime

    monkeypatch.setattr(llm_runtime, "llm_config_status", lambda store_dir=None: {
        "ready": False, "model": None, "base_url": None, "source": "",
        "missing": ["NPC_API_KEY", "AGENT_MODEL", "NPC_BASE_URL"],
    })
    monkeypatch.setattr("core.factory.create_provider",
                        lambda **kw: (_ for _ in ()).throw(AssertionError("不该创建客户端")))
    client = make_app_client()
    res = client.post("/api/llm/test")
    assert res.status_code == 200
    data = res.json()
    assert data["ok"] is False
    for label in ("API Key", "模型", "端点"):
        assert label in data["error"]
    assert "NPC_API_KEY" not in data["error"]


def test_llm_test_timeout(tmp_store, monkeypatch):
    """超时：不依赖 provider 的 60s 默认值，按传入 timeout 返回失败。"""
    import time as _time

    from core import llm_runtime

    _patch_ready_llm(monkeypatch)

    class _SlowProvider:
        model_name = "m-test"

        def chat(self, *a, **kw):
            _time.sleep(0.3)
            raise AssertionError("不该等到这里")

        def close(self):
            return None

    monkeypatch.setattr("core.factory.create_provider", lambda **kw: _SlowProvider())
    res = llm_runtime.test_llm_connection(store_dir=tmp_store, timeout=0.05)
    assert res["ok"] is False
    assert "超时" in res["error"]


# ── 模型页「发一句测试」（POST /api/llm/test，全零外网）──────────

_READY_STATUS = {
    "ready": True, "model": "m-test", "base_url": "http://gw/v1",
    "missing": [], "source": "configured",
}


def _patch_ready_llm(monkeypatch, secret="sk-test-123456"):
    from core import llm_runtime

    monkeypatch.setattr(llm_runtime, "llm_config_status",
                        lambda store_dir=None: dict(_READY_STATUS))
    monkeypatch.setattr(llm_runtime, "effective_api_key",
                        lambda store_dir=None: secret)


class _BoomProvider:
    model_name = "m-test"

    def __init__(self, secret):
        self.secret = secret

    def chat(self, *a, **kw):
        raise RuntimeError(f"401 Unauthorized: incorrect api key {self.secret} provided")

    def close(self):
        return None


def test_console_route_llm_test_success(make_app_client, tmp_store, monkeypatch, make_provider):
    """成功：返回 ok / 耗时 / 回复；不写聊天记录与记忆，用量照常记入账本。"""
    from core import usage_ledger

    _patch_ready_llm(monkeypatch)
    provider = make_provider(turns=[{"text": "pong",
                                     "usage": {"prompt_tokens": 7, "completion_tokens": 2}}])
    monkeypatch.setattr("core.factory.create_provider", lambda **kw: provider)
    client = make_app_client()
    res = client.post("/api/llm/test")
    assert res.status_code == 200
    data = res.json()
    assert data["ok"] is True
    assert data["reply"] == "pong"
    assert data["error"] is None
    assert isinstance(data["elapsed_ms"], int) and data["elapsed_ms"] >= 0
    assert provider.chat_calls and provider.chat_calls[0]["tools"] is None
    assert not list(tmp_store.glob("*chat*"))
    assert not list(tmp_store.glob("*memory*"))
    lines = (tmp_store / usage_ledger.LEDGER_NAME).read_text("utf-8").strip().splitlines()
    assert len(lines) == 1
    assert json.loads(lines[0])["purpose"] == "llm_test"


def test_console_route_llm_test_key_error_scrubbed(make_app_client, tmp_store, monkeypatch):
    """key 错误：200 + ok=False，错误信息脱敏截断，不含 key 原文。"""
    secret = "sk-super-secret-123456"
    _patch_ready_llm(monkeypatch, secret=secret)
    monkeypatch.setattr("core.factory.create_provider",
                        lambda **kw: _BoomProvider(secret))
    client = make_app_client()
    res = client.post("/api/llm/test")
    assert res.status_code == 200
    data = res.json()
    assert data["ok"] is False
    assert isinstance(data["elapsed_ms"], int) and data["elapsed_ms"] >= 0
    assert secret not in data["error"]
    assert "401" in data["error"]
    assert len(data["error"]) <= 240


def test_console_route_llm_test_unconfigured(make_app_client, tmp_store, monkeypatch):
    """未配置：不创建客户端、不联网，直接回缺项（中文名，不暴露变量名）。"""
    from core import llm_runtime

    monkeypatch.setattr(llm_runtime, "llm_config_status", lambda store_dir=None: {
        "ready": False, "model": None, "base_url": None, "source": "",
        "missing": ["NPC_API_KEY", "AGENT_MODEL", "NPC_BASE_URL"],
    })
    monkeypatch.setattr("core.factory.create_provider",
                        lambda **kw: (_ for _ in ()).throw(AssertionError("不该创建客户端")))
    client = make_app_client()
    res = client.post("/api/llm/test")
    assert res.status_code == 200
    data = res.json()
    assert data["ok"] is False
    for label in ("API Key", "模型", "端点"):
        assert label in data["error"]
    assert "NPC_API_KEY" not in data["error"]


def test_llm_test_timeout(tmp_store, monkeypatch):
    """超时：不依赖 provider 的 60s 默认值，按传入 timeout 返回失败。"""
    import time as _time

    from core import llm_runtime

    _patch_ready_llm(monkeypatch)

    class _SlowProvider:
        model_name = "m-test"

        def chat(self, *a, **kw):
            _time.sleep(0.3)
            raise AssertionError("不该等到这里")

        def close(self):
            return None

    monkeypatch.setattr("core.factory.create_provider", lambda **kw: _SlowProvider())
    res = llm_runtime.test_llm_connection(store_dir=tmp_store, timeout=0.05)
    assert res["ok"] is False
    assert "超时" in res["error"]
