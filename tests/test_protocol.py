"""协议版本与能力协商（T1）—— PROTOCOL_VERSION / parse_major / capabilities / talk 响应头。

报到时 `protocol_version` 必填；缺省 / 解析不出 / 主版本不兼容一律 400。
"""
from __future__ import annotations

import pytest

from core import protocol
from conftest import kinds


# 对象参数声明（字符串参数写法已移除）
NEW_ACTIONS = [{"name": "cook", "description": "做饭",
                "params": {"dish": {"type": "string", "description": "菜名"}}}]


def _caps(version="__absent__", actions=None):
    payload = {"adapter": "mygame", "execute_url": "http://127.0.0.1:8766/execute",
               "actions": list(actions or NEW_ACTIONS)}
    if version != "__absent__":
        payload["protocol_version"] = version
    return payload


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


# ── /api/capabilities：版本协商（必填，不兼容直接 400）────────

def test_capabilities_with_compatible_version(write_persona, make_app_client):
    client = make_app_client()

    res = client.post("/api/capabilities", json=_caps(protocol.PROTOCOL_VERSION))

    assert res.status_code == 200
    data = res.json()
    assert data["ok"] is True and data["adapter"] == "mygame"
    assert data["protocol_version"] == protocol.PROTOCOL_VERSION   # 大脑的版本
    assert data["warnings"] == []
    assert "legacy" not in data
    assert client.get("/api/state").json()["adapters"]["mygame"]["actions"] == 1


def test_capabilities_same_major_other_minor_is_compatible(write_persona, make_app_client):
    """主版本相同即兼容（1.7 与 1.0-draft 同一主版本）。"""
    client = make_app_client()

    res = client.post("/api/capabilities", json=_caps("1.7"))

    assert res.status_code == 200
    assert res.json()["warnings"] == []


@pytest.mark.parametrize("version", ["__absent__", None])
def test_capabilities_missing_or_null_version_400(write_persona, make_app_client, version):
    """protocol_version 必填：不传或传 null → 400，并提示当前大脑版本。"""
    client = make_app_client()

    res = client.post("/api/capabilities", json=_caps(version))

    assert res.status_code == 400
    detail = res.json()["detail"]
    assert "protocol_version" in detail and protocol.PROTOCOL_VERSION in detail
    assert "mygame" not in client.get("/api/state").json()["adapters"]


def test_capabilities_incompatible_major_400(write_persona, make_app_client):
    """主版本不兼容 → 直接 400，不登记能力清单。"""
    client = make_app_client()

    res = client.post("/api/capabilities", json=_caps("2.0"))

    assert res.status_code == 400
    detail = res.json()["detail"]
    assert "2" in detail and str(protocol.PROTOCOL_MAJOR) in detail
    assert protocol.PROTOCOL_VERSION in detail
    assert "mygame" not in client.get("/api/state").json()["adapters"]


@pytest.mark.parametrize("bad", ["abc", "", "v1.0", 1, {"v": 1}, ["1.0"], True])
def test_capabilities_unparseable_version_400(write_persona, make_app_client, bad):
    """版本解析不出（非字符串 / 空串 / 带前缀等）→ 400。"""
    client = make_app_client()

    res = client.post("/api/capabilities", json=_caps(bad))

    assert res.status_code == 400
    detail = res.json()["detail"]
    assert "protocol_version" in detail and protocol.PROTOCOL_VERSION in detail
    assert "mygame" not in client.get("/api/state").json()["adapters"]


# ── /api/talk：响应头带协议版本 ──────────────────────────

def test_talk_response_has_protocol_version_header(tmp_store, write_persona, make_app_client,
                                                   make_provider):
    write_persona("cang")
    client = make_app_client(provider=make_provider(turns=[{"text": "嗯。"}]))

    res = client.post("/api/talk", json={"npc_id": "cang", "message": "在吗"})

    assert res.status_code == 200
    assert res.headers["x-protocol-version"] == protocol.PROTOCOL_VERSION
    assert res.headers["x-adapter-heartbeat-timeout"] == "60.0"   # 既有响应头仍在
    assert kinds(res)[-1] == "done"
