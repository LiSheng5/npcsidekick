"""玩家行为库隔离测试 —— save_id / game 隔离（推送、查询、目录行、合并、清理、API）。"""
from __future__ import annotations

import time

import pytest

import events
from conftest import kinds


def to_npc(npc_id: str = "cang", type_: str = "hug_started", **kw) -> dict:
    ev = {"kind": "to_npc", "npc_id": npc_id, "type": type_,
          "summary": "玩家对你发起了拥抱互动"}
    ev.update(kw)
    return ev


def by_player(type_: str = "cook_started", **kw) -> dict:
    ev = {"kind": "by_player", "type": type_, "summary": "玩家开始做饭"}
    ev.update(kw)
    return ev


def _rec(store_dir, raws, now, game="default", save_id="default"):
    return events.record_events(events.validate_events(raws)[0], store_dir=store_dir,
                                now=now, game=game, save_id=save_id)


# ── events 层：save_id 隔离 ──────────────────────────────

def test_save_id_isolates_push_query_digest_and_merge(tmp_store):
    now = time.time()
    _rec(tmp_store, [to_npc(merge_key="k", summary="s1 的拥抱"),
                     by_player(merge_key="c", summary="s1 的做饭",
                               witnesses=["cang"])], now, save_id="s1")
    _rec(tmp_store, [to_npc(merge_key="k", summary="s2 的拥抱"),
                     by_player(merge_key="c", summary="s2 的做饭",
                               witnesses=["cang"])], now, save_id="s2")

    # 缺省存档（default）看不到 s1 / s2 的任何东西
    assert events.select_push("cang", store_dir=tmp_store, now=now + 1) == []
    assert events.visible_acts("cang", store_dir=tmp_store, now=now + 1) == ([], 0)
    assert events.digest_info("cang", store_dir=tmp_store, now=now + 1) == ("", False)

    # 各自只看到自己的存档；同键同刻也没有跨存档合并（count 仍为 1）
    for sid in ("s1", "s2"):
        push = events.select_push("cang", store_dir=tmp_store, now=now + 1, save_id=sid)
        assert len(push) == 1 and push[0]["text"].endswith(f"{sid} 的拥抱")
        got, total = events.visible_acts("cang", store_dir=tmp_store, now=now + 1,
                                         save_id=sid)
        assert total == 1 and got[0]["summary"] == f"{sid} 的做饭"
        assert got[0]["count"] == 1
        line, has = events.digest_info("cang", store_dir=tmp_store, now=now + 1,
                                       save_id=sid)
        assert has is True and "1 条玩家行为" in line

    # 同一存档内再写同键 → 照常合并（证明合并键带 save_id 但不误伤同存档）
    _rec(tmp_store, [to_npc(merge_key="k")], now + 5, save_id="s1")
    s1_rows = events.list_events("to_npc", store_dir=tmp_store, save_id="s1")
    s2_rows = events.list_events("to_npc", store_dir=tmp_store, save_id="s2")
    assert s1_rows[0]["count"] == 2 and s2_rows[0]["count"] == 1


def test_witness_union_does_not_leak_across_saves(tmp_store):
    now = time.time()
    _rec(tmp_store, [by_player(merge_key="c", witnesses=["cang"])], now, save_id="s1")
    _rec(tmp_store, [by_player(merge_key="c", witnesses=["bai"])], now, save_id="s2")
    _rec(tmp_store, [by_player(merge_key="c", witnesses=["bai"])], now + 5, save_id="s2")
    got, total = events.visible_acts("cang", store_dir=tmp_store, now=now + 6,
                                     save_id="s2")
    assert (got, total) == ([], 0)                 # s2 的目击者并集不含 s1 的 cang
    got, total = events.visible_acts("bai", store_dir=tmp_store, now=now + 6,
                                     save_id="s1")
    assert (got, total) == ([], 0)


# ── events 层：game 隔离 + default 回退 ──────────────────

def test_game_isolation_and_default_fallback(tmp_store):
    now = time.time()
    _rec(tmp_store, [to_npc(merge_key="k", summary="A 拥抱"),
                     by_player(merge_key="c", summary="A 做饭", witnesses=["cang"])],
         now, game="gameA")
    _rec(tmp_store, [to_npc(merge_key="k", summary="B 拥抱"),
                     by_player(merge_key="c", summary="B 做饭", witnesses=["cang"])],
         now, game="gameB")
    _rec(tmp_store, [to_npc(merge_key="k", summary="默认 拥抱"),
                     by_player(merge_key="c", summary="默认 做饭", witnesses=["cang"])],
         now, game="default")

    # 给了 game → 该游戏 + game='default'（旧数据/无 adapter 数据），不含别的游戏
    a = events.select_push("cang", store_dir=tmp_store, now=now + 1, game="gameA")
    assert len(a) == 2
    assert any("A 拥抱" in r["text"] for r in a)
    assert any("默认 拥抱" in r["text"] for r in a)
    assert all("B 拥抱" not in r["text"] for r in a)
    b = events.select_push("cang", store_dir=tmp_store, now=now + 1, game="gameB")
    assert len(b) == 2 and all("B 拥抱" in r["text"] or "默认 拥抱" in r["text"] for r in b)
    # 不给 game → 不按游戏过滤（三个游戏都看得到）
    all_push = events.select_push("cang", store_dir=tmp_store, now=now + 1)
    assert len(all_push) == 3

    got, total = events.visible_acts("cang", store_dir=tmp_store, now=now + 1,
                                     game="gameA")
    assert total == 2 and {r["summary"] for r in got} == {"A 做饭", "默认 做饭"}
    got, total = events.visible_acts("cang", store_dir=tmp_store, now=now + 1)
    assert total == 3

    line_a, has_a = events.digest_info("cang", store_dir=tmp_store, now=now + 1,
                                       game="gameA")
    line_all, _ = events.digest_info("cang", store_dir=tmp_store, now=now + 1)
    assert has_a is True and "2 条玩家行为" in line_a and "3 条玩家行为" in line_all

    # 跨游戏同键不合并
    assert len(events.list_events("to_npc", store_dir=tmp_store)) == 3
    assert all(r["count"] == 1 for r in events.list_events("to_npc", store_dir=tmp_store))

    # game + save_id 同时生效
    _rec(tmp_store, [to_npc(merge_key="other", summary="A-s2 拥抱")], now, game="gameA",
         save_id="s2")
    assert len(events.select_push("cang", store_dir=tmp_store, now=now + 1,
                                  game="gameA", save_id="default")) == 2
    s2 = events.select_push("cang", store_dir=tmp_store, now=now + 1,
                            game="gameA", save_id="s2")
    assert len(s2) == 1 and "A-s2 拥抱" in s2[0]["text"]


# ── 清理：两类分别计算上限 ───────────────────────────────

def test_cleanup_cap_is_per_category(tmp_store, monkeypatch):
    monkeypatch.setenv("NPC_EVENTS_MAX", "5000")
    base = time.time() - 100
    for i in range(3):
        _rec(tmp_store, [to_npc(merge_key=f"n{i}", severity=3)], base + i)
        _rec(tmp_store, [by_player(merge_key=f"p{i}", severity=3,
                                   witnesses=["cang"])], base + i)
    assert len(events.list_events("to_npc", store_dir=tmp_store)) == 3
    assert len(events.list_events("by_player", store_dir=tmp_store)) == 3

    monkeypatch.setenv("NPC_EVENTS_MAX", "2")
    deleted = events.cleanup(tmp_store, now=base + 20)
    assert deleted["to_npc_overcap"] == 1
    assert deleted["by_player_overcap"] == 1
    assert len(events.list_events("to_npc", store_dir=tmp_store)) == 2
    assert len(events.list_events("by_player", store_dir=tmp_store)) == 2
    # 各删各的最旧一条（to_npc 的 n0、by_player 的 p0）
    assert {r["merge_key"] for r in events.list_events("to_npc", store_dir=tmp_store)} == {"n1", "n2"}
    assert {r["merge_key"] for r in events.list_events("by_player", store_dir=tmp_store)} == {"p1", "p2"}


# ── API：POST /api/events 的 game / save_id 与校验 ────────

def hug_event(npc_id="cang", **kw):
    ev = {"kind": "to_npc", "npc_id": npc_id, "type": "hug_started",
          "label": "发起拥抱", "summary": "玩家对你发起了拥抱互动",
          "severity": 2, "merge_key": "sim_Hug:101:202"}
    ev.update(kw)
    return ev


def cook_event(**kw):
    ev = {"kind": "by_player", "type": "cook_started", "label": "开始做饭",
          "summary": "玩家开始做饭", "severity": 1, "merge_key": "cook:101:obj1",
          "witnesses": ["cang"], "visibility": "witnessed", "location": "柳溪镇家中"}
    ev.update(kw)
    return ev


def test_post_events_scope_fields_and_save_id_validation(tmp_store, make_app_client):
    client = make_app_client()
    res = client.post("/api/events", json={
        "adapter": "sims4", "save_id": "save_01", "events": [hug_event(), cook_event()]})
    assert res.status_code == 200
    client.post("/api/events", json={"events": [hug_event(merge_key="d")]})   # 全缺省

    rows = client.get("/api/events", params={"kind": "to_npc"}).json()["events"]
    by_save = {(r["game"], r["save_id"]): r for r in rows}
    scoped = by_save[("sims4", "save_01")]
    assert scoped["target_npc"] == "cang" and scoped["actor"] == "player"
    assert scoped["visibility"] == "witnessed" and scoped["location"] is None
    default = by_save[("default", "default")]
    assert default["target_npc"] == "cang"

    acts = client.get("/api/events", params={"kind": "by_player"}).json()["events"]
    assert len(acts) == 1
    assert (acts[0]["game"], acts[0]["save_id"]) == ("sims4", "save_01")
    assert acts[0]["target_npc"] is None and acts[0]["location"] == "柳溪镇家中"

    before = len(client.get("/api/events", params={"kind": "to_npc"}).json()["events"])
    for bad in (123, "../x", "x" * 65, "", "a b", ".", ".."):
        res = client.post("/api/events", json={"save_id": bad, "events": [hug_event()]})
        assert res.status_code == 400, bad
    after = len(client.get("/api/events", params={"kind": "to_npc"}).json()["events"])
    assert after == before                          # 非法 save_id 整批不落库


def test_talk_rejects_invalid_save_id(tmp_store, write_persona, make_app_client):
    write_persona("cang")
    client = make_app_client()
    for bad in (123, "../x", "x" * 65, ""):
        res = client.post("/api/talk", json={"npc_id": "cang", "message": "在吗",
                                             "save_id": bad})
        assert res.status_code == 400, bad


# ── API / 回合链路：推送、目录行、查询工具都按 save_id + adapter 过滤 ──

def test_talk_scope_filters_push_digest_and_tool(tmp_store, write_persona,
                                                 make_app_client, make_provider):
    write_persona("cang")
    client = make_app_client()
    assert client.post("/api/events", json={
        "adapter": "sims4", "save_id": "s1",
        "events": [hug_event(summary="s1 的拥抱", merge_key="h1"),
                   cook_event(summary="s1 的做饭", merge_key="c1")]}).status_code == 200
    assert client.post("/api/events", json={
        "adapter": "sims4", "save_id": "s2",
        "events": [hug_event(summary="s2 的拥抱", merge_key="h2"),
                   cook_event(summary="s2 的做饭", merge_key="c2")]}).status_code == 200
    assert client.post("/api/events", json={
        "adapter": "other", "save_id": "s1",
        "events": [hug_event(summary="other 的拥抱", merge_key="h3"),
                   cook_event(summary="other 的做饭", merge_key="c3")]}).status_code == 200
    assert client.post("/api/events", json={
        "events": [hug_event(summary="默认的拥抱", merge_key="h0")]}).status_code == 200

    # 1) adapter=sims4 + save_id=s1：推送/目录行/查询工具都只看到 s1 + sims4
    provider = make_provider(turns=[
        {"text": "", "tool_calls": [{"name": "check_player_log", "arguments": {}}]},
        {"text": "好。"},
    ])
    client = make_app_client(provider=provider)
    res = client.post("/api/talk", json={"npc_id": "cang", "message": "我刚才干嘛了",
                                         "adapter": "sims4", "save_id": "s1"})
    assert kinds(res)[-1] == "done"
    first_user = [m for m in provider.stream_calls[0]["messages"]
                  if m["role"] == "user"][-1]["content"]
    assert "s1 的拥抱" in first_user
    assert "s2 的" not in first_user and "other 的" not in first_user
    assert "默认的拥抱" not in first_user            # save_id 不同，default 存档看不到
    assert "2 小时内 1 条玩家行为" in first_user      # 目录行只数 s1 的做饭
    tool_msg = provider.stream_calls[1]["messages"][-1]
    assert tool_msg["role"] == "tool"
    assert "s1 的做饭" in tool_msg["content"]
    assert "s2 的" not in tool_msg["content"] and "other 的" not in tool_msg["content"]

    # 已读标记只落在 s1 的那条拥抱上
    rows = client.get("/api/events", params={"kind": "to_npc", "npc_id": "cang"}
                      ).json()["events"]
    delivered = {(r["save_id"], r["summary"]): r["delivered_at"] is not None for r in rows}
    assert delivered[("s1", "s1 的拥抱")] is True
    assert delivered[("s2", "s2 的拥抱")] is False
    assert delivered[("s1", "other 的拥抱")] is False
    assert delivered[("default", "默认的拥抱")] is False

    # 2) adapter=sims4 + save_id 缺省（default）：能看到 game='default' 的旧/无 adapter 数据
    p2 = make_provider(turns=[{"text": "嗯。"}])
    client2 = make_app_client(provider=p2)
    res = client2.post("/api/talk", json={"npc_id": "cang", "message": "在吗",
                                          "adapter": "sims4"})
    assert kinds(res)[-1] == "done"
    user2 = [m for m in p2.stream_calls[0]["messages"] if m["role"] == "user"][-1]["content"]
    assert "默认的拥抱" in user2
    assert "s1 的拥抱" not in user2 and "s2 的拥抱" not in user2

    # 3) 不带 adapter + save_id=s1：不按游戏过滤 → s1 里 sims4 与 other 都能看到
    p3 = make_provider(turns=[{"text": "嗯。"}])
    client3 = make_app_client(provider=p3)
    res = client3.post("/api/talk", json={"npc_id": "cang", "message": "在吗",
                                          "save_id": "s1"})
    assert kinds(res)[-1] == "done"
    user3 = [m for m in p3.stream_calls[0]["messages"] if m["role"] == "user"][-1]["content"]
    assert "other 的拥抱" in user3
    # s1 的拥抱上一轮已被标记已读，仍在近事窗口内以 [之前] 出现
    assert "s1 的拥抱" in user3 and "s2 的拥抱" not in user3
