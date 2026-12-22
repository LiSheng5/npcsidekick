"""术语统一（mod → adapter）的行为契约测试。

覆盖：
  1. 旧 `mod` 字段已随兼容代码删除：请求里的 `mod` 按普通未知键处理（忽略 + 告警）。
  2. 报到请求新增可选字段 `game`：只接收、记录并在响应中回显，不参与路由或隔离。
  3. 角色卡元字段 `requires` 只认 `adapter`（旧键 `mod` 已移除）；磁盘上的旧卡靠
     「未知字段原样保留」照常可读，不需要迁移。
  4. 环境变量 `NPC_MOD_HEARTBEAT_TIMEOUT` → `NPC_ADAPTER_HEARTBEAT_TIMEOUT`（旧名不再被读）。
"""
from __future__ import annotations

import json
from pathlib import Path

from conftest import CAPS


# ── 1. 旧 `mod` 字段按普通未知键处理 ────────────────────────

def test_capabilities_legacy_mod_is_plain_unknown_key(make_app_client):
    """`mod` 不再被单独拒绝：带 adapter 时忽略并在 warnings 里告警 unknown_key。"""
    client = make_app_client()
    res = client.post("/api/capabilities",
                      json={**CAPS, "adapter": "mygame", "mod": "mygame"})
    assert res.status_code == 200
    codes = {(w["code"], w["path"]) for w in res.json()["warnings"]}
    assert ("unknown_key", "mod") in codes
    assert client.get("/api/state").json()["adapters"]["mygame"]["online"] is True


def test_capabilities_legacy_mod_only_is_missing_adapter(make_app_client):
    """只给旧 `mod`（不给 `adapter`）→ 400，报的是「字段必填」。"""
    client = make_app_client()
    body = {k: v for k, v in CAPS.items() if k != "adapter"}
    res = client.post("/api/capabilities", json={**body, "mod": "mygame"})
    assert res.status_code == 400
    assert "adapter" in res.json()["detail"]


# ── 2. 报到新增可选字段 game ────────────────────────────────

def test_capabilities_accepts_and_echoes_game(make_app_client):
    """game 与 adapter 分开：接收、记录、响应回显。"""
    client = make_app_client()
    res = client.post("/api/capabilities",
                      json={**CAPS, "adapter": "sims4", "game": "sims4"})
    assert res.status_code == 200
    body = res.json()
    assert body["adapter"] == "sims4"
    assert body["game"] == "sims4"
    # 记录进注册表（/api/state 可见）
    assert client.get("/api/state").json()["adapters"]["sims4"]["game"] == "sims4"


def test_capabilities_game_is_optional_and_echoes_null(make_app_client):
    """不写 game → 200，响应回显 null。"""
    client = make_app_client()
    res = client.post("/api/capabilities", json=CAPS)
    assert res.status_code == 200
    assert res.json()["game"] is None


def test_capabilities_game_null_and_blank_are_unprovided(make_app_client):
    """写 null / 空白串 → 视为未提供（回显 null）。"""
    client = make_app_client()
    for value in (None, "   "):
        res = client.post("/api/capabilities", json={**CAPS, "game": value})
        assert res.status_code == 200, value
        assert res.json()["game"] is None, value


def test_capabilities_game_wrong_type_is_400(make_app_client):
    client = make_app_client()
    res = client.post("/api/capabilities", json={**CAPS, "game": 123})
    assert res.status_code == 400
    assert "game" in res.json()["detail"]


def test_game_does_not_affect_routing_or_isolation(tmp_store, write_persona,
                                                   make_app_client):
    """game 不参与路由或隔离：动作范围、事件过滤都只看 adapter。"""
    client = make_app_client()
    write_persona("cang")
    client.post("/api/capabilities",
                json={**CAPS, "adapter": "mygame", "game": "some_other_game"})
    state = client.get("/api/state").json()
    # 登记的是 adapter（mygame），不是 game
    assert "mygame" in state["adapters"]
    assert "some_other_game" not in state["adapters"]


# ── 3. 磁盘用户数据：角色卡 requires 只认 adapter ────────────

def test_persona_card_requires_only_accepts_adapter_in_schema():
    """schema 里 requires 只认 adapter —— 旧键 mod 已移除（不留别名）。"""
    import jsonschema

    schema = json.loads(
        (Path(__file__).resolve().parents[1]
         / "spec" / "schemas" / "persona-card.json").read_text("utf-8"))
    props = schema["properties"]["requires"]["properties"]
    assert "adapter" in props
    assert "mod" not in props


def test_persona_card_legacy_requires_mod_still_readable(persona_dir, write_persona,
                                                        make_app_client):
    """旧卡里的 requires.mod 虽已不是契约键，但磁盘数据照常可读：不迁移、不改写、不报错。

    角色卡读取对未知字段一律原样保留（core/personas.read_persona），所以不需要迁移。
    """
    write_persona("cang", requires={"mod": "sims4", "protocol": ">=1.0"})
    card = json.loads((persona_dir / "cang.json").read_text("utf-8"))
    assert card["requires"]["mod"] == "sims4"          # 没被改写
    assert "adapter" not in card["requires"]            # 也没被悄悄迁移
    # 旧卡照常可用：控制台读卡不报错
    client = make_app_client()
    assert client.get("/api/personas").status_code == 200


def test_persona_card_requires_adapter_accepted(persona_dir, write_persona):
    """新卡写 requires.adapter。"""
    write_persona("cang", requires={"adapter": "sims4", "protocol": ">=1.0"})
    card = json.loads((persona_dir / "cang.json").read_text("utf-8"))
    assert card["requires"]["adapter"] == "sims4"


# ── 4. 环境变量改名 ────────────────────────────────────────

def test_heartbeat_timeout_env_renamed(monkeypatch):
    """NPC_ADAPTER_HEARTBEAT_TIMEOUT 生效；旧名 NPC_MOD_HEARTBEAT_TIMEOUT 已移除（不回落）。"""
    import server

    monkeypatch.setenv("NPC_ADAPTER_HEARTBEAT_TIMEOUT", "12.5")
    assert server.heartbeat_timeout() == 12.5

    monkeypatch.delenv("NPC_ADAPTER_HEARTBEAT_TIMEOUT", raising=False)
    monkeypatch.setenv("NPC_MOD_HEARTBEAT_TIMEOUT", "99")
    assert server.heartbeat_timeout() == 60.0        # 旧名不再被读 → 回落默认

    assert server._ENV_HEARTBEAT_TIMEOUT == "NPC_ADAPTER_HEARTBEAT_TIMEOUT"


# ── 4. 命名空间 ────────────────────────────────────────────

def test_namespace_is_adapter__action(make_app_client):
    """多适配器时工具名是 adapter__action（不是 mod__action）。"""
    client = make_app_client()
    client.post("/api/capabilities", json={**CAPS, "adapter": "sims4"})
    client.post("/api/capabilities",
                json={**CAPS, "adapter": "weather",
                      "actions": [{"name": "cook", "description": "生火做饭"}]})
    caps = client.app.state.registry.tool_capabilities()
    names = {c["name"] for c in caps}
    assert "sims4__cook" in names and "weather__cook" in names
    assert not any(n.startswith("mod__") for n in names)
