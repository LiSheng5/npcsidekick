"""旧库迁移测试 —— 旧表数据/目击者完整搬迁、幂等、并发、失败回滚。

全部离线：在 tmp_path 的 store_dir 里手工建旧结构 events.db（WAL），
再触发 events 的读写（每次调用内部 _connect 会自动迁移）。
"""
from __future__ import annotations

import sqlite3
import threading
import time

import pytest

import events


_OLD_SCHEMA = """
CREATE TABLE npc_interactions (
  id TEXT PRIMARY KEY,
  npc_id TEXT NOT NULL,
  ts REAL NOT NULL,
  last_ts REAL NOT NULL,
  game_time TEXT,
  type TEXT NOT NULL,
  label TEXT,
  summary TEXT NOT NULL,
  severity INTEGER NOT NULL DEFAULT 3,
  count INTEGER NOT NULL DEFAULT 1,
  merge_key TEXT,
  detail TEXT,
  delivered_at REAL
);
CREATE INDEX ix_ni ON npc_interactions(npc_id, last_ts);
CREATE TABLE player_acts (
  id TEXT PRIMARY KEY, ts REAL NOT NULL, last_ts REAL NOT NULL,
  game_time TEXT, type TEXT NOT NULL, label TEXT, summary TEXT NOT NULL,
  severity INTEGER NOT NULL DEFAULT 3, count INTEGER NOT NULL DEFAULT 1,
  merge_key TEXT, location TEXT, detail TEXT,
  visibility TEXT NOT NULL DEFAULT 'witnessed'
);
CREATE TABLE act_witnesses (
  act_id TEXT NOT NULL,
  npc_id TEXT NOT NULL,
  PRIMARY KEY (act_id, npc_id),
  FOREIGN KEY (act_id) REFERENCES player_acts(id) ON DELETE CASCADE
);
CREATE INDEX ix_pa ON player_acts(last_ts);
"""


def _make_legacy_db(store_dir):
    """建旧结构 events.db 并播种 2 条 to_npc + 2 条 by_player + 3 条目击者。"""
    path = store_dir / "events.db"
    conn = sqlite3.connect(str(path))
    try:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.executescript(_OLD_SCHEMA)
        t0 = time.time() - 100
        conn.executemany(
            "INSERT INTO npc_interactions (id, npc_id, ts, last_ts, game_time, type, "
            "label, summary, severity, count, merge_key, detail, delivered_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            [
                ("n1", "cang", t0, t0 + 10, "16:25:11", "hug_started", "发起拥抱",
                 "玩家对你发起了拥抱互动", 4, 2, "hug:1", '{"phase": "started"}', t0 + 20),
                ("n2", "bai", t0 + 1, t0 + 11, None, "chat_started", None,
                 "玩家对贝拉发起寒暄", 3, 1, "chat:1", None, None),
            ])
        conn.executemany(
            "INSERT INTO player_acts (id, ts, last_ts, game_time, type, label, summary, "
            "severity, count, merge_key, location, detail, visibility) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            [
                ("a1", t0, t0 + 12, "16:26:00", "cook_started", "开始做饭",
                 "玩家开始做饭", 2, 3, "cook:1", "厨房", '{"dish": "面"}', "witnessed"),
                ("a2", t0 + 2, t0 + 13, None, "repair_started", "修理",
                 "玩家开始修理", 5, 1, "repair:1", "客厅", None, "public"),
            ])
        conn.executemany(
            "INSERT INTO act_witnesses (act_id, npc_id) VALUES (?,?)",
            [("a1", "cang"), ("a1", "bai"), ("a2", "cang")])
        conn.commit()
    finally:
        conn.close()
    return path


def _tables(path):
    conn = sqlite3.connect(str(path))
    try:
        return {r[0] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'")}
    finally:
        conn.close()


def test_legacy_migration_moves_rows_and_witnesses_and_backs_up(tmp_store):
    path = _make_legacy_db(tmp_store)
    # 保持一个读连接，让已提交数据留在 WAL 里（验证 backup API 而不是裸复制文件）
    reader = sqlite3.connect(str(path))
    try:
        reader.execute("BEGIN")
        reader.execute("SELECT COUNT(*) FROM npc_interactions").fetchone()

        rows = events.list_events("to_npc", store_dir=tmp_store)
        acts = events.list_events("by_player", store_dir=tmp_store)
    finally:
        reader.rollback()
        reader.close()

    assert len(rows) == 2 and len(acts) == 2
    tables = _tables(path)
    assert {"world_events", "event_witnesses"} <= tables
    assert not ({"npc_interactions", "player_acts", "act_witnesses"} & tables)

    conn = sqlite3.connect(str(path))
    conn.row_factory = sqlite3.Row
    try:
        ev = {r["id"]: dict(r) for r in conn.execute("SELECT * FROM world_events")}
        witnesses = sorted(tuple(r) for r in conn.execute(
            "SELECT event_id, npc_id FROM event_witnesses").fetchall())
        fk_errors = conn.execute("PRAGMA foreign_key_check").fetchall()
    finally:
        conn.close()

    # to_npc 行：target_npc 填 npc_id，location 为空，visibility 缺省 witnessed
    n1 = ev["n1"]
    assert n1["target_npc"] == "cang" and n1["location"] is None
    assert n1["game"] == "default" and n1["save_id"] == "default"
    assert n1["actor"] == "player" and n1["visibility"] == "witnessed"
    assert n1["delivered_at"] == pytest.approx(ev["n1"]["ts"] + 20)
    assert n1["count"] == 2 and n1["merge_key"] == "hug:1"
    assert n1["detail"] == '{"phase": "started"}'
    assert n1["game_time"] == "16:25:11" and n1["label"] == "发起拥抱"
    assert ev["n2"]["target_npc"] == "bai" and ev["n2"]["label"] is None

    # by_player 行：target_npc 为 NULL，location / visibility / detail 保留
    a1 = ev["a1"]
    assert a1["target_npc"] is None and a1["location"] == "厨房"
    assert a1["visibility"] == "witnessed" and a1["count"] == 3
    assert a1["detail"] == '{"dish": "面"}'
    assert a1["game"] == "default" and a1["save_id"] == "default"
    assert a1["actor"] == "player"
    assert ev["a2"]["visibility"] == "public" and ev["a2"]["location"] == "客厅"

    assert witnesses == [("a1", "bai"), ("a1", "cang"), ("a2", "cang")]
    assert fk_errors == []

    # 迁移后的可见查询照常：cang 目击 a1 + 公开 a2；bai 目击 a1 + 公开 a2
    got, total = events.visible_acts("cang", store_dir=tmp_store)
    assert total == 2 and {r["id"] for r in got} == {"a1", "a2"}
    push = events.select_push("cang", store_dir=tmp_store, now=time.time())
    assert len(push) == 1 and "玩家对你发起了拥抱互动" in push[0]["text"]

    # 备份：events.db.bak 是旧库完整快照（旧表与行数都在）
    bak = tmp_store / "events.db.bak"
    assert bak.exists()
    bconn = sqlite3.connect(str(bak))
    try:
        btables = {r[0] for r in bconn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'")}
        assert {"npc_interactions", "player_acts", "act_witnesses"} <= btables
        assert "world_events" not in btables          # 备份发生在建新表之前
        assert bconn.execute("SELECT COUNT(*) FROM npc_interactions").fetchone()[0] == 2
        assert bconn.execute("SELECT COUNT(*) FROM player_acts").fetchone()[0] == 2
        assert bconn.execute("SELECT COUNT(*) FROM act_witnesses").fetchone()[0] == 3
    finally:
        bconn.close()


def test_legacy_migration_idempotent_and_does_not_overwrite_backup(tmp_store):
    path = _make_legacy_db(tmp_store)
    bak = tmp_store / "events.db.bak"
    bak.write_bytes(b"sentinel-backup")             # 已有备份 → 不得覆盖

    assert len(events.list_events("to_npc", store_dir=tmp_store)) == 2
    assert len(events.list_events("by_player", store_dir=tmp_store)) == 2
    assert bak.read_bytes() == b"sentinel-backup"

    # 再开多次连接（模拟重复启动）：不重复迁移、行数不变
    for _ in range(3):
        assert len(events.list_events("to_npc", store_dir=tmp_store)) == 2
        assert len(events.list_events("by_player", store_dir=tmp_store)) == 2
    conn = sqlite3.connect(str(path))
    try:
        assert conn.execute("SELECT COUNT(*) FROM world_events").fetchone()[0] == 4
        assert conn.execute("SELECT COUNT(*) FROM event_witnesses").fetchone()[0] == 3
    finally:
        conn.close()
    assert bak.read_bytes() == b"sentinel-backup"


def test_legacy_migration_concurrent_connections_no_duplicates(tmp_store):
    _make_legacy_db(tmp_store)
    errors = []
    barrier = threading.Barrier(4)

    def worker():
        try:
            barrier.wait(timeout=5)
            events.list_events("to_npc", store_dir=tmp_store)
        except Exception as exc:                     # pragma: no cover - 失败时给断言看
            errors.append(exc)

    threads = [threading.Thread(target=worker) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=15)

    assert errors == []
    conn = sqlite3.connect(str(tmp_store / "events.db"))
    try:
        assert conn.execute("SELECT COUNT(*) FROM world_events").fetchone()[0] == 4
        assert conn.execute("SELECT COUNT(*) FROM event_witnesses").fetchone()[0] == 3
    finally:
        conn.close()


def test_legacy_migration_failure_rolls_back_everything(tmp_store):
    """搬运中途失败（id 冲突）→ 新表/索引/已插入行全部回滚，旧表完好。"""
    path = _make_legacy_db(tmp_store)
    # 预先放一张 world_events，并占住 a1 这个 id：搬完 n1/n2 后插 a1 会冲突
    conn = sqlite3.connect(str(path))
    try:
        conn.execute(
            "CREATE TABLE world_events ("
            "id TEXT PRIMARY KEY, ts REAL NOT NULL, last_ts REAL NOT NULL, "
            "game_time TEXT, type TEXT NOT NULL, label TEXT, summary TEXT NOT NULL, "
            "severity INTEGER NOT NULL DEFAULT 3, count INTEGER NOT NULL DEFAULT 1, "
            "merge_key TEXT, location TEXT, detail TEXT, delivered_at REAL, "
            "game TEXT NOT NULL DEFAULT 'default', "
            "save_id TEXT NOT NULL DEFAULT 'default', "
            "actor TEXT NOT NULL DEFAULT 'player', target_npc TEXT, "
            "visibility TEXT NOT NULL DEFAULT 'witnessed')")
        conn.execute(
            "INSERT INTO world_events (id, ts, last_ts, type, summary) "
            "VALUES ('a1', 1, 1, 'existing', '占位')")
        conn.commit()
    finally:
        conn.close()

    with pytest.raises(sqlite3.IntegrityError):
        events.list_events("to_npc", store_dir=tmp_store)

    conn = sqlite3.connect(str(path))
    try:
        tables = {r[0] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'")}
        assert {"npc_interactions", "player_acts", "act_witnesses", "world_events"} <= tables
        assert "event_witnesses" not in tables          # 事务内建的也回滚了
        assert conn.execute("SELECT COUNT(*) FROM npc_interactions").fetchone()[0] == 2
        assert conn.execute("SELECT COUNT(*) FROM player_acts").fetchone()[0] == 2
        assert conn.execute("SELECT COUNT(*) FROM act_witnesses").fetchone()[0] == 3
        rows = conn.execute("SELECT id FROM world_events").fetchall()
        assert rows == [("a1",)]                        # 只有占位行，没有半截迁移数据
        idx = {r[0] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='index' AND name LIKE 'ix_world%'")}
        assert idx == set()                             # 索引也随事务回滚
    finally:
        conn.close()
    assert (tmp_store / "events.db.bak").exists()       # 失败前已按要求备份
