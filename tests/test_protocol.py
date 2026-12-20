"""协议版本与能力协商（T1）—— PROTOCOL_VERSION / parse_major / capabilities / talk 响应头。

这些用例刻意用「新式对象参数」声明动作，避免老字符串参数在 T2 之后引入的
弃用告警混进 warnings（这里只断言协议版本相关的告警）。
"""
from __future__ import annotations

import logging

import pytest

from core import protocol
from conftest import kinds


# 新式对象参数声明（不触发 T2 的老写法告警）
NEW_ACTIONS = [{"name": "cook", "desc": "做饭",
                "params": {"dish": {"type": "string", "description": "菜名"}}}]


def _caps(version="__absent__", actions=None):
    payload = {"mod": "mygame", "execute_url": "http://127.0.0.1:8766/execute",
               "actions": list(actions or NEW_ACTIONS)}
    if version != "__absent__":
        payload["protocol_version"] = version
    return payload


def _codes(data):
    return [w["code"] for w in data["warnings"]]


# ── 常量与版本号解析 ─────────────────────────────────────

def test_protocol_constants():
    assert protocol.PROTOCOL_VERSION == "1.0-draft"
    assert protocol.PROTOCOL_MAJOR == 1          # 由 PROTOCOL_VERSION 解析而来


@pytest.mark.parametrize("raw,expected", [
    ("1.0-draft", 1),          # 非严格 semver 也能解析（取第一个 "." 前的整数）
    ("1.0", 1),
    ("1", 1),
    ("2.3.4", 2),
    ("10.0", 10),
    (" 1.5 ", 1),
    ("1.x", 1),
    ("", None),
    ("abc", None),
    ("v1.0", None),            # 带前缀不算
    (".1", None),
    ("-1.0", None),
    (None, None),
    (1, None),                 # 非字符串 → 解析不出
])
def test_parse_major(raw, expected):
    assert protocol.parse_major(raw) is expected


# ── /api/capabilities：版本协商 ──────────────────────────

def test_capabilities_with_compatible_version(write_persona, make_app_client):
    client = make_app_client()

    res = client.post("/api/capabilities", json=_caps(protocol.PROTOCOL_VERSION))

    assert res.status_code == 200
    data = res.json()
    assert data["protocol_version"] == protocol.PROTOCOL_VERSION   # 大脑的版本
    assert data["legacy"] is False
    assert data["warnings"] == []


def test_capabilities_same_major_other_minor_is_compatible(write_persona, make_app_client):
    """主版本相同即兼容（1.7 与 1.0-draft 同一主版本）。"""
    client = make_app_client()

    data = client.post("/api/capabilities", json=_caps("1.7")).json()

    assert data["legacy"] is False
    assert data["warnings"] == []


def test_capabilities_without_version_is_legacy(write_persona, make_app_client):
    client = make_app_client()

    res = client.post("/api/capabilities", json=_caps())

    assert res.status_code == 200
    data = res.json()
    assert data["legacy"] is True
    assert data["warnings"] == []                 # 老 mod 缺省不告警


def test_capabilities_null_version_is_legacy(write_persona, make_app_client):
    client = make_app_client()

    data = client.post("/api/capabilities", json=_caps(None)).json()

    assert data["legacy"] is True
    assert data["warnings"] == []


def test_capabilities_incompatible_major_warns_but_accepts(write_persona, make_app_client,
                                                           caplog):
    """主版本不兼容：仍 200 放行（本阶段只警告），warnings 带不兼容提示 + 告警日志。"""
    caplog.set_level(logging.WARNING)
    client = make_app_client()

    res = client.post("/api/capabilities", json=_caps("2.0"))

    assert res.status_code == 200
    data = res.json()
    assert data["legacy"] is True                 # 不兼容 → 按 legacy 口径处理
    assert _codes(data) == ["protocol_version_incompatible"]
    message = data["warnings"][0]["message"]
    assert "2" in message and "1" in message
    assert "protocol_version_incompatible" in caplog.text
    # 真放行了：能力清单已登记
    assert client.get("/api/state").json()["mods"]["mygame"]["actions"] == 1


@pytest.mark.parametrize("bad", ["abc", "", "v1.0", 1, {"v": 1}, ["1.0"]])
def test_capabilities_unparseable_version_warns_but_accepts(write_persona, make_app_client,
                                                            caplog, bad):
    """版本解析不出：告警 + warnings，仍按 legacy 放行（不 400）。"""
    caplog.set_level(logging.WARNING)
    client = make_app_client()

    res = client.post("/api/capabilities", json=_caps(bad))

    assert res.status_code == 200
    data = res.json()
    assert data["legacy"] is True
    assert _codes(data) == ["protocol_version_unparseable"]
    assert "protocol_version_unparseable" in caplog.text
    assert data["protocol_version"] == protocol.PROTOCOL_VERSION
    assert client.get("/api/state").json()["mods"]["mygame"]["actions"] == 1


# ── /api/talk：响应头带协议版本 ──────────────────────────

def test_talk_response_has_protocol_version_header(tmp_store, write_persona, make_app_client,
                                                   make_provider):
    write_persona("cang")
    client = make_app_client(provider=make_provider(turns=[{"text": "嗯。"}]))

    res = client.post("/api/talk", json={"npc_id": "cang", "message": "在吗"})

    assert res.status_code == 200
    assert res.headers["x-protocol-version"] == protocol.PROTOCOL_VERSION
    assert res.headers["x-mod-heartbeat-timeout"] == "60.0"   # 既有响应头仍在
    assert kinds(res)[-1] == "done"
