"""玩家行为库 —— SQLite 存储、合并、清理、推送选取与可见查询。

事件统一存 store/events.db 的 world_events 表，按 (game, save_id) 隔离：
  · target_npc 非空 —— 玩家**对这个 NPC** 发起的互动；回合开始推送进提示词
    （【玩家对你做了什么】块），只有完整成功的回合才把实际送进提示词的新事
    按装配时保存的 (id, last_ts) 版本化标记已读。
  · target_npc IS NULL —— 玩家**做了什么**的一般行为；AI 用 check_player_log 工具
    按可见性拉取（public 或自己在 event_witnesses 里，过滤在 SQL 完成，AI 不能全知）。

存储：store/events.db（标准库 sqlite3，不加依赖）。WAL、timeout=5、每连接
PRAGMA foreign_keys=ON；每次调用开关连接，函数签名带 store_dir（None =
工程默认 store/，与 memory.py 同口径）。同步 IO —— server/turn 侧一律
asyncio.to_thread。检测到旧表（npc_interactions / player_acts / act_witnesses）
时自动迁移：先备份 events.db.bak，再在单事务里搬数据与目击者、核对行数、
删旧表（旧数据 game / save_id 一律填 default）。

块内行文案（[新]/[之前]/相对时间/×n/折叠行/目录行/查询行）集中定义在本模块；
context.py 只负责块标题与预算（保持纯函数）。
"""
from __future__ import annotations

import json
import os
import re
import sqlite3
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from core import config
from core.logging_config import log
from core.paths import require_npc_id, resolve_store, valid_npc_id
from core.warnings import CODE_LABEL_TRUNCATED, make_warning

DB_NAME = "events.db"
DEFAULT_GAME = "default"
DEFAULT_SAVE_ID = "default"

# ── 校验口径（POST /api/events）────────────────────────────
KIND_TO_NPC = "to_npc"
KIND_BY_PLAYER = "by_player"
_KINDS = (KIND_TO_NPC, KIND_BY_PLAYER)
_VISIBILITIES = ("witnessed", "public")
# 事件阶段（B1）：缺省 started（旧写法行为不变）；不同 phase 的事件互不合并
_PHASE_STARTED = "started"
_PHASES = (_PHASE_STARTED, "finished", "interrupted", "failed")
# 阶段标记：只给非 started 的事件行加（最小展示方案，不改上下文渲染）
_PHASE_MARKS = {"finished": "〔已结束〕", "interrupted": "〔被打断〕", "failed": "〔失败〕"}

_TYPE_RE = re.compile(r"^[\w.-]{1,40}$", re.UNICODE)
_MAX_LABEL_CHARS = 8          # label：中文短名不超过 8 个字符
_MAX_SUMMARY_CHARS = 200      # summary：一句话不超过 200 个字符
_MAX_GAME_TIME_CHARS = 64
_MAX_MERGE_KEY_CHARS = 128
_MAX_LOCATION_CHARS = 128
_MAX_DETAIL_BYTES = 4096      # detail：UTF-8 JSON 序列化后不超过 4KB
_MAX_EVENTS_PER_POST = 50

# ── 行文案常量（单一来源）──────────────────────────────────
PREFIX_NEW = "[新]"
PREFIX_RECENT = "[之前]"
NO_RESULT_TEXT = "没有符合条件的记录"

# 清理限流：每个库（解析后的绝对路径）最多每分钟清一次
_CLEANUP_INTERVAL_S = 60.0
_cleanup_last: Dict[str, float] = {}

_LEGACY_TABLES = ("npc_interactions", "player_acts", "act_witnesses")

_SCHEMA_STATEMENTS = (
    """CREATE TABLE IF NOT EXISTS world_events (
  id TEXT PRIMARY KEY,
  ts REAL NOT NULL,
  last_ts REAL NOT NULL,
  game_time TEXT,
  type TEXT NOT NULL,
  phase TEXT NOT NULL DEFAULT 'started',
  label TEXT,
  summary TEXT NOT NULL,
  severity INTEGER NOT NULL DEFAULT 3,
  count INTEGER NOT NULL DEFAULT 1,
  merge_key TEXT,
  location TEXT,
  detail TEXT,
  delivered_at REAL,
  game TEXT NOT NULL DEFAULT 'default',
  save_id TEXT NOT NULL DEFAULT 'default',
  actor TEXT NOT NULL DEFAULT 'player',
  target_npc TEXT,
  visibility TEXT NOT NULL DEFAULT 'witnessed'
)""",
    """CREATE INDEX IF NOT EXISTS ix_world_events_scope
  ON world_events(game, save_id, target_npc, last_ts)""",
    "CREATE INDEX IF NOT EXISTS ix_world_events_last_ts ON world_events(last_ts)",
    """CREATE TABLE IF NOT EXISTS event_witnesses (
  event_id TEXT NOT NULL,
  npc_id TEXT NOT NULL,
  PRIMARY KEY (event_id, npc_id),
  FOREIGN KEY (event_id) REFERENCES world_events(id) ON DELETE CASCADE
)""",
    "CREATE INDEX IF NOT EXISTS ix_event_witnesses_npc ON event_witnesses(npc_id)",
)
_SCHEMA = ";\n".join(_SCHEMA_STATEMENTS) + ";"


def db_path(store_dir: Optional[Path] = None) -> Path:
    """库文件路径：store/events.db（store_dir=None → 工程默认 store/）。"""
    return resolve_store(store_dir) / DB_NAME


def valid_save_id(value: Any) -> bool:
    """save_id 的字符/长度口径与现有 NPC id 校验一致（1-64 位 \\w . -）。"""
    return valid_npc_id(value)


def _legacy_tables(conn: sqlite3.Connection) -> List[str]:
    """当前库里存在的旧表名列表（空 = 无需迁移）。"""
    placeholders = ",".join("?" for _ in _LEGACY_TABLES)
    rows = conn.execute(
        f"SELECT name FROM sqlite_master WHERE type='table' AND name IN ({placeholders})",
        _LEGACY_TABLES).fetchall()
    return [str(r[0]) for r in rows]


def _backup_legacy_db(path: Path) -> None:
    """用 SQLite backup API 备份为 events.db.bak（WAL 下直接复制文件不安全）。

    已有备份则不覆盖；先写临时文件再原子改名，避免半截备份被当成有效备份。
    """
    bak = path.with_name(path.name + ".bak")
    if bak.exists():
        return
    tmp = bak.with_name(bak.name + f".tmp-{uuid.uuid4().hex}")
    src = sqlite3.connect(str(path), timeout=5.0)
    try:
        dst = sqlite3.connect(str(tmp))
        try:
            src.backup(dst)
        finally:
            dst.close()
    except BaseException:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise
    finally:
        src.close()
    if bak.exists():
        try:
            tmp.unlink()
        except OSError:
            pass
    else:
        os.replace(tmp, bak)


def _is_lock_error(exc: sqlite3.OperationalError) -> bool:
    msg = str(exc).lower()
    return "locked" in msg or "busy" in msg or "readonly" in msg


def _migrate_legacy(conn: sqlite3.Connection, path: Path) -> None:
    """把旧表数据与目击者搬进 world_events / event_witnesses，然后删旧表。

    整个搬运（含新表建表）在单个 BEGIN IMMEDIATE 事务里完成：拿到写锁后复查
    旧表是否还在（并发连接可能已经迁完），先备份、再搬数据与目击者、核对行数
    无误才 DROP，任何失败整体回滚（数据库保持旧结构不变）。
    旧数据 game / save_id 一律填 default；旧库备份见 _backup_legacy_db。
    """
    conn.execute("BEGIN IMMEDIATE")
    try:
        tables = _legacy_tables(conn)
        if not tables:                         # 等锁期间别的连接已迁完
            conn.rollback()
            return
        _backup_legacy_db(path)
        for stmt in _SCHEMA_STATEMENTS:        # 新表也建在本事务内，失败一并回滚
            conn.execute(stmt)
        before = int(conn.execute("SELECT COUNT(*) FROM world_events").fetchone()[0])
        moved = 0
        if "npc_interactions" in tables:
            expected = int(conn.execute(
                "SELECT COUNT(*) FROM npc_interactions").fetchone()[0])
            cur = conn.execute(
                "INSERT INTO world_events (id, ts, last_ts, game_time, type, label, "
                "summary, severity, count, merge_key, location, detail, delivered_at, "
                "game, save_id, actor, target_npc, visibility) "
                "SELECT id, ts, last_ts, game_time, type, label, summary, severity, "
                "count, merge_key, NULL, detail, delivered_at, "
                "'default', 'default', 'player', npc_id, 'witnessed' "
                "FROM npc_interactions")
            if cur.rowcount != expected:
                raise RuntimeError("legacy npc_interactions row count mismatch")
            moved += expected
        if "player_acts" in tables:
            expected = int(conn.execute(
                "SELECT COUNT(*) FROM player_acts").fetchone()[0])
            cur = conn.execute(
                "INSERT INTO world_events (id, ts, last_ts, game_time, type, label, "
                "summary, severity, count, merge_key, location, detail, delivered_at, "
                "game, save_id, actor, target_npc, visibility) "
                "SELECT id, ts, last_ts, game_time, type, label, summary, severity, "
                "count, merge_key, location, detail, NULL, "
                "'default', 'default', 'player', NULL, visibility "
                "FROM player_acts")
            if cur.rowcount != expected:
                raise RuntimeError("legacy player_acts row count mismatch")
            moved += expected
        if "act_witnesses" in tables:
            expected = int(conn.execute(
                "SELECT COUNT(*) FROM act_witnesses").fetchone()[0])
            cur = conn.execute(
                "INSERT INTO event_witnesses (event_id, npc_id) "
                "SELECT act_id, npc_id FROM act_witnesses")
            if cur.rowcount != expected:
                raise RuntimeError("legacy act_witnesses row count mismatch")
        after = int(conn.execute("SELECT COUNT(*) FROM world_events").fetchone()[0])
        if after != before + moved:
            raise RuntimeError("world_events row count mismatch after migration")
        conn.execute("DROP TABLE IF EXISTS act_witnesses")
        conn.execute("DROP TABLE IF EXISTS player_acts")
        conn.execute("DROP TABLE IF EXISTS npc_interactions")
        conn.commit()
        log.info("events_legacy_migrated", path=str(path), rows=moved)
    except BaseException:
        conn.rollback()
        raise


def _ensure_columns(conn: sqlite3.Connection) -> None:
    """旧库补列（幂等）：world_events.phase（B1 新增；旧行默认 started，行为不变）。

    CREATE TABLE IF NOT EXISTS 不会改已有表，所以对已存在的库用 ALTER TABLE 补列；
    并发连接同时补列时忽略 duplicate column name。
    """
    cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(world_events)")}
    if "phase" in cols:
        return
    try:
        conn.execute("ALTER TABLE world_events "
                     "ADD COLUMN phase TEXT NOT NULL DEFAULT 'started'")
    except sqlite3.OperationalError as exc:
        if "duplicate column" not in str(exc).lower():
            raise


def _connect(store_dir: Optional[Path] = None) -> sqlite3.Connection:
    """开一条连接：建目录、建表、WAL、foreign_keys=ON、按需迁移旧库；调用方负责 close。

    并发连接同时触发旧库迁移时，抢锁失败的连接会关闭重开并短退避重试
    （拿到写锁后复查旧表，已迁完就直接用新表）；普通数据库错误原样上抛。
    """
    path = db_path(store_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    deadline = time.monotonic() + 5.0
    delay = 0.01
    while True:
        conn = sqlite3.connect(str(path), timeout=5.0)
        conn.row_factory = sqlite3.Row
        try:
            try:
                conn.execute("PRAGMA journal_mode=WAL")
            except sqlite3.Error:             # 个别文件系统不支持 WAL → 告警后照用默认日志模式
                log.warning("events_wal_unavailable", path=str(path))
            conn.execute("PRAGMA foreign_keys=ON")
            if _legacy_tables(conn):
                _migrate_legacy(conn, path)
            conn.executescript(_SCHEMA)
            _ensure_columns(conn)             # 旧库补 phase 列（幂等）
            return conn
        except sqlite3.OperationalError as exc:
            try:
                conn.close()
            except sqlite3.Error:
                pass
            if not _is_lock_error(exc) or time.monotonic() >= deadline:
                raise
            time.sleep(delay)
            delay = min(delay * 2, 0.1)
        except BaseException:
            try:
                conn.close()
            except sqlite3.Error:
                pass
            raise


# ── 相对时间（服务端按真实时钟计算；game_time 仅展示）─────────

def relative_time(ts: float, now: float) -> str:
    """epoch 秒 → 「3分钟前」这类相对时间文本（服务端真实时钟口径）。"""
    secs = max(0, int(now - ts))
    if secs < 60:
        return f"{secs}秒前"
    if secs < 3600:
        return f"{secs // 60}分钟前"
    if secs < 86400:
        return f"{secs // 3600}小时前"
    return f"{secs // 86400}天前"


# ── 校验与归一（纯函数；任何一条非法整批拒绝）──────────────────

def _bad(index: int, field: str, problem: str) -> None:
    raise ValueError(f"events[{index}].{field} {problem}")


def _opt_text(index: int, raw: Dict[str, Any], key: str, max_chars: int) -> Optional[str]:
    """可选字符串字段：缺省/空白 → None；超长/非字符串 → 拒绝。"""
    value = raw.get(key)
    if value is None:
        return None
    if not isinstance(value, str):
        _bad(index, key, "必须是字符串")
    value = value.strip()
    if not value:
        return None
    if len(value) > max_chars:
        _bad(index, key, f"超过 {max_chars} 个字符")
    return value


def _validate_one(index: int, raw: Any,
                  warnings: List[Dict[str, str]]) -> Dict[str, Any]:
    if not isinstance(raw, dict):
        _bad(index, "", "必须是对象")
    kind = raw.get("kind")
    if kind not in _KINDS:
        _bad(index, "kind", "必须是 to_npc 或 by_player")

    etype = raw.get("type")
    if not isinstance(etype, str) or not _TYPE_RE.match(etype):
        _bad(index, "type", "必须是 1-40 位字母/数字/下划线/点/横线")

    phase = raw.get("phase")
    if phase is None:                          # 可选字段写 null → 视为未提供（缺省 started）
        phase = _PHASE_STARTED
    if phase not in _PHASES:
        _bad(index, "phase", "必须是 started / finished / interrupted / failed")

    summary = raw.get("summary")
    if not isinstance(summary, str) or not summary.strip():
        _bad(index, "summary", "必填且不能为空")
    if len(summary) > _MAX_SUMMARY_CHARS:
        _bad(index, "summary", f"超过 {_MAX_SUMMARY_CHARS} 个字符")

    severity = raw.get("severity")
    if severity is None:
        severity = 3
    if isinstance(severity, bool):
        _bad(index, "severity", "不能是 true/false，必须是 0–9 的整数")
    if not isinstance(severity, int) or not 0 <= severity <= 9:
        _bad(index, "severity", "必须是 0–9 的整数")

    label = raw.get("label")
    if label is not None:
        if not isinstance(label, str) or not label.strip():
            label = None                       # 空白 / 非字符串按缺省（展示时回落 type）
        elif len(label) > _MAX_LABEL_CHARS:
            # 超长不再整批 400：截断到 8 字符并告警（运行时宽容、开发期严格）
            truncated = label[:_MAX_LABEL_CHARS]
            warnings.append(make_warning(
                CODE_LABEL_TRUNCATED, f"events[{index}].label",
                f"label 超过 {_MAX_LABEL_CHARS} 个字符，已截断为「{truncated}」"))
            label = truncated

    visibility = raw.get("visibility")
    if visibility is None:
        visibility = "witnessed"
    if visibility not in _VISIBILITIES:
        _bad(index, "visibility", "必须是 witnessed 或 public")

    game_time = _opt_text(index, raw, "game_time", _MAX_GAME_TIME_CHARS)
    merge_key = _opt_text(index, raw, "merge_key", _MAX_MERGE_KEY_CHARS)
    location = _opt_text(index, raw, "location", _MAX_LOCATION_CHARS)

    detail = raw.get("detail")
    detail_json: Optional[str] = None
    if detail is not None:
        if not isinstance(detail, dict):
            _bad(index, "detail", "必须是对象")
        try:                                   # 不得包含无法 JSON 序列化的游戏对象
            detail_json = json.dumps(detail, ensure_ascii=False, allow_nan=False)
        except (TypeError, ValueError):
            _bad(index, "detail", "无法序列化为 JSON（不得包含游戏对象）")
        if len(detail_json.encode("utf-8")) > _MAX_DETAIL_BYTES:
            _bad(index, "detail", f"序列化后超过 {_MAX_DETAIL_BYTES} 字节")

    npc_id: Optional[str] = None
    witnesses: List[str] = []
    if kind == KIND_TO_NPC:
        npc_id = raw.get("npc_id")
        if not isinstance(npc_id, str) or not valid_npc_id(npc_id):
            _bad(index, "npc_id", "必填且必须是合法 NPC id")
    else:
        raw_witnesses = raw.get("witnesses")
        if raw_witnesses is None:
            raw_witnesses = []
        if not isinstance(raw_witnesses, list):
            _bad(index, "witnesses", "必须是字符串数组")
        for j, w in enumerate(raw_witnesses):
            if not isinstance(w, str) or not valid_npc_id(w):
                _bad(index, f"witnesses[{j}]", "必须是合法 NPC id")
        witnesses = list(dict.fromkeys(raw_witnesses))   # 去重（保序）

    return {
        "kind": kind, "npc_id": npc_id, "type": etype, "phase": phase,
        "label": label, "summary": summary.strip(), "severity": severity,
        "visibility": visibility, "game_time": game_time,
        "merge_key": merge_key, "location": location,
        "detail_json": detail_json, "witnesses": witnesses,
    }


def validate_events(raw: Any
                    ) -> Tuple[List[Dict[str, Any]], List[Dict[str, str]]]:
    """POST 载荷里的 events 数组 → (归一化列表, warnings)；任何一条非法 → ValueError
    （消息指明 `events[i].字段`，server 转 400，整批不落库）。

    宽容项（不拒绝、写 warnings）：label 超过 8 字符 → 截断到 8 字符并告警
    `label_truncated`。
    """
    if not isinstance(raw, list) or not 1 <= len(raw) <= _MAX_EVENTS_PER_POST:
        got = len(raw) if isinstance(raw, list) else "非数组"
        raise ValueError(f"字段 events 必须是 1-{_MAX_EVENTS_PER_POST} 条的数组"
                         f"（收到 {got}）")
    warnings: List[Dict[str, str]] = []
    normalized = [_validate_one(i, ev, warnings) for i, ev in enumerate(raw)]
    return normalized, warnings


# ── 写入（整批单事务；合并规则见任务书 §4）───────────────────

def _mergeable_last_ts(conn: sqlite3.Connection, sql: str, args: Sequence[Any]
                       ) -> Optional[sqlite3.Row]:
    """取同键最新一行（合并候选）；没有 → None。"""
    return conn.execute(sql, args).fetchone()


def _event_scope(ev: Dict[str, Any]) -> Tuple[str, str]:
    """事件归属的 (game, save_id)（record_events 已写进事件 dict）。"""
    return (ev.get("game") or DEFAULT_GAME, ev.get("save_id") or DEFAULT_SAVE_ID)


def _upsert_interaction(conn: sqlite3.Connection, ev: Dict[str, Any],
                        moment: float) -> int:
    """target_npc 事件：窗口内同 (game, save_id, target_npc, type, phase, merge_key)
    合并（delivered_at 复位）。返回是否发生了合并（0/1）。"""
    game, save_id = _event_scope(ev)
    merge_key = ev["merge_key"] or ""
    row = _mergeable_last_ts(
        conn,
        "SELECT id, last_ts FROM world_events "
        "WHERE game=? AND save_id=? AND target_npc=? AND type=? AND phase=? "
        "AND merge_key=? ORDER BY last_ts DESC LIMIT 1",
        (game, save_id, ev["npc_id"], ev["type"], ev["phase"], merge_key))
    if row is not None and moment - float(row["last_ts"]) <= config.event_merge_seconds():
        conn.execute(
            "UPDATE world_events SET last_ts=?, game_time=?, label=?, summary=?, "
            "severity=?, count=count+1, detail=?, delivered_at=NULL WHERE id=?",
            (moment, ev["game_time"], ev["label"], ev["summary"], ev["severity"],
             ev["detail_json"], row["id"]))
        return 1
    conn.execute(
        "INSERT INTO world_events (id, ts, last_ts, game_time, type, phase, label, "
        "summary, severity, count, merge_key, location, detail, delivered_at, game, "
        "save_id, actor, target_npc, visibility) "
        "VALUES (?,?,?,?,?,?,?,?,?,1,?,NULL,?,NULL,?,?,'player',?,'witnessed')",
        (uuid.uuid4().hex, moment, moment, ev["game_time"], ev["type"], ev["phase"],
         ev["label"], ev["summary"], ev["severity"], merge_key, ev["detail_json"],
         game, save_id, ev["npc_id"]))
    return 0


def _upsert_act(conn: sqlite3.Connection, ev: Dict[str, Any], moment: float) -> int:
    """一般行为：窗口内同 (game, save_id, type, phase, merge_key, location) 合并；
    目击者并集、公开性只升不降（新旧任一 public → public）。返回是否发生了合并（0/1）。"""
    game, save_id = _event_scope(ev)
    merge_key = ev["merge_key"] or ""
    location = ev["location"]
    row = _mergeable_last_ts(
        conn,
        "SELECT id, last_ts, visibility FROM world_events "
        "WHERE game=? AND save_id=? AND target_npc IS NULL AND type=? AND phase=? "
        "AND merge_key=? AND location IS ? ORDER BY last_ts DESC LIMIT 1",
        (game, save_id, ev["type"], ev["phase"], merge_key, location))
    merged = 0
    if row is not None and moment - float(row["last_ts"]) <= config.event_merge_seconds():
        visibility = ("public" if row["visibility"] == "public" or ev["visibility"] == "public"
                      else "witnessed")
        conn.execute(
            "UPDATE world_events SET last_ts=?, game_time=?, label=?, summary=?, "
            "severity=?, count=count+1, detail=?, visibility=? WHERE id=?",
            (moment, ev["game_time"], ev["label"], ev["summary"], ev["severity"],
             ev["detail_json"], visibility, row["id"]))
        event_id = str(row["id"])
        merged = 1
    else:
        event_id = uuid.uuid4().hex
        conn.execute(
            "INSERT INTO world_events (id, ts, last_ts, game_time, type, phase, label, "
            "summary, severity, count, merge_key, location, detail, delivered_at, game, "
            "save_id, actor, target_npc, visibility) "
            "VALUES (?,?,?,?,?,?,?,?,?,1,?,?,?,NULL,?,?,'player',NULL,?)",
            (event_id, moment, moment, ev["game_time"], ev["type"], ev["phase"],
             ev["label"], ev["summary"], ev["severity"], merge_key, location,
             ev["detail_json"], game, save_id, ev["visibility"]))
    for w in ev["witnesses"]:
        conn.execute(
            "INSERT OR IGNORE INTO event_witnesses (event_id, npc_id) VALUES (?,?)",
            (event_id, w))
    return merged


def record_events(events: List[Dict[str, Any]], store_dir: Optional[Path] = None,
                  now: Optional[float] = None, game: str = DEFAULT_GAME,
                  save_id: str = DEFAULT_SAVE_ID) -> Tuple[int, int]:
    """整批写入（单个事务，半完成状态不外露）→ (accepted, merged)。

    game / save_id 为归属隔离键（缺省 default）；事件 dict 在写前带上归属。
    数据库异常 → 整批回滚后原样上抛（调用方回明确 5xx，不得假成功）。
    写入成功后顺手触发限流清理（每库每分钟最多一次）。
    """
    moment = time.time() if now is None else float(now)
    game = game or DEFAULT_GAME
    save_id = save_id or DEFAULT_SAVE_ID
    merged = 0
    conn = _connect(store_dir)
    try:
        try:
            conn.execute("BEGIN IMMEDIATE")
            for ev in events:
                scoped = dict(ev, game=game, save_id=save_id)
                if scoped["kind"] == KIND_TO_NPC:
                    merged += _upsert_interaction(conn, scoped, moment)
                else:
                    merged += _upsert_act(conn, scoped, moment)
            conn.commit()
        except BaseException:
            conn.rollback()
            raise
    finally:
        conn.close()
    maybe_cleanup(store_dir)
    return len(events), merged


# ── 清理（写入时顺手做；限流状态按库的绝对路径隔离）────────────

def cleanup(store_dir: Optional[Path] = None, now: Optional[float] = None
            ) -> Dict[str, int]:
    """删超过保留天数的记录（severity 不豁免，级联删目击者）；
    再对两类事件（target_npc 非空 / 为空）分别执行条数上限（从最旧的
    severity<8 开始删，severity>=8 豁免，因此高严重度记录较多时允许暂时
    超过上限）。返回各步删除计数。"""
    moment = time.time() if now is None else float(now)
    cutoff = moment - config.events_keep_days() * 86400.0
    max_rows = config.events_max()
    deleted: Dict[str, int] = {}
    conn = _connect(store_dir)
    try:
        try:
            conn.execute("BEGIN IMMEDIATE")
            deleted["to_npc_expired"] = conn.execute(
                "DELETE FROM world_events WHERE target_npc IS NOT NULL AND last_ts < ?",
                (cutoff,)).rowcount
            deleted["by_player_expired"] = conn.execute(
                "DELETE FROM world_events WHERE target_npc IS NULL AND last_ts < ?",
                (cutoff,)).rowcount                        # 级联删目击者
            for key, cond in (("to_npc", "target_npc IS NOT NULL"),
                              ("by_player", "target_npc IS NULL")):
                total = conn.execute(
                    f"SELECT COUNT(*) FROM world_events WHERE {cond}").fetchone()[0]
                if total <= max_rows:
                    continue
                deleted[f"{key}_overcap"] = conn.execute(
                    f"DELETE FROM world_events WHERE {cond} AND id IN ("
                    f"SELECT id FROM world_events WHERE {cond} AND severity < 8 "
                    f"ORDER BY last_ts ASC LIMIT ?)", (total - max_rows,)).rowcount
            conn.commit()
        except BaseException:
            conn.rollback()
            raise
    finally:
        conn.close()
    return deleted


def maybe_cleanup(store_dir: Optional[Path] = None,
                  now: Optional[float] = None) -> bool:
    """写入后顺手清理的限流闸：同一库（解析后的绝对路径）每分钟最多清一次。
    清理失败只告警，不影响写入结果。返回本次是否真的执行了清理。"""
    key = str(db_path(store_dir).resolve())
    moment = time.time() if now is None else float(now)
    last = _cleanup_last.get(key, 0.0)
    if moment - last < _CLEANUP_INTERVAL_S:
        return False
    _cleanup_last[key] = moment              # 先记账：失败的清理也别每笔写入都重试
    try:
        cleanup(store_dir, now=moment)
        return True
    except Exception as exc:                 # 清理失败不连累写入
        log.warning("events_cleanup_failed", path=key, error=type(exc).__name__)
        return False


# ── 推送选取（【玩家对你做了什么】块的行；budget 收敛在 context.py）──

def _scope_sql(game: Optional[str], save_id: Optional[str]) -> Tuple[str, List[Any]]:
    """归属过滤（SQL 层）：save_id 恒过滤；game 给了才按游戏过滤（并包含
    game='default' 的旧数据，避免带 mod 的对话看不到迁移过来的旧事件）。"""
    sid = save_id or DEFAULT_SAVE_ID
    parts = ["save_id=?"]
    args: List[Any] = [sid]
    if game is not None:
        parts.append("game IN (?, 'default')")
        args.append(game)
    return " AND ".join(parts), args


def _phase_mark(phase: Any) -> str:
    """非 started 的阶段标记（〔已结束〕/〔被打断〕/〔失败〕）；started / 缺省 → 空串。"""
    if not phase or phase == _PHASE_STARTED:
        return ""
    return _PHASE_MARKS.get(str(phase), "")


def _push_line(prefix: str, row: sqlite3.Row, moment: float) -> str:
    """行格式：`[新] 3分钟前（16:25:11 day:0 week:1）玩家对你发起了拥抱互动 ×4`；
    没有 game_time 时省略括号；×n 仅 count>1 时出现；phase 不是 started 时在
    summary 后、×n 前加阶段标记（started 行文本逐字不变）。"""
    when = relative_time(float(row["last_ts"]), moment)
    game_time = row["game_time"]
    paren = f"（{game_time}）" if game_time else ""
    times = f" ×{row['count']}" if int(row["count"]) > 1 else ""
    mark = _phase_mark(row["phase"])
    return f"{prefix} {when}{paren}{row['summary']}{mark}{times}"


def _row(prefix: str, row: sqlite3.Row, moment: float, is_new: bool,
         deliver: List[Tuple[str, float]]) -> Dict[str, Any]:
    return {"text": _push_line(prefix, row, moment), "severity": int(row["severity"]),
            "new": is_new, "last_ts": float(row["last_ts"]), "deliver": deliver}


def select_push(npc_id: str, store_dir: Optional[Path] = None,
                now: Optional[float] = None, game: Optional[str] = None,
                save_id: str = DEFAULT_SAVE_ID) -> List[Dict[str, Any]]:
    """该 NPC 的推送行（拼好文本；context.assemble 只管块标题与预算）。

    只取 target_npc = 该 NPC、save_id 匹配（给了 game 再按游戏过滤）的事件。
    · 新事：delivered_at IS NULL，severity 降序、last_ts 降序，前
      NPC_EVENT_PUSH_MAX 条逐条展示；超出的折叠成一行「另有 N 条较轻的：…」
      （该行保留时其包含事件才算送达）。
    · 近事：已送达且 last_ts 在 NPC_EVENT_RECENT_MINUTES 内，最多
      NPC_EVENT_RECENT_MAX 条（不参与已读状态变更）。
    行 dict：{text, severity, new, last_ts, deliver}（deliver = 该行保留时
    要标记已读的 (id, last_ts) 列表；近事恒为空）。
    """
    require_npc_id(npc_id)
    moment = time.time() if now is None else float(now)
    scope_sql, scope_args = _scope_sql(game, save_id)
    conn = _connect(store_dir)
    try:
        new_rows = conn.execute(
            "SELECT id, last_ts, game_time, type, phase, label, summary, severity, count "
            f"FROM world_events WHERE target_npc=? AND {scope_sql} "
            "AND delivered_at IS NULL ORDER BY severity DESC, last_ts DESC",
            [npc_id] + scope_args).fetchall()
        recent_cutoff = moment - config.event_recent_minutes() * 60.0
        recent_rows = conn.execute(
            "SELECT id, last_ts, game_time, type, phase, label, summary, severity, count "
            f"FROM world_events WHERE target_npc=? AND {scope_sql} "
            "AND delivered_at IS NOT NULL AND last_ts >= ? "
            "ORDER BY last_ts DESC LIMIT ?",
            [npc_id] + scope_args + [recent_cutoff, config.event_recent_max()]).fetchall()
    finally:
        conn.close()

    push_max = config.event_push_max()
    out: List[Dict[str, Any]] = []
    for r in new_rows[:push_max]:
        out.append(_row(PREFIX_NEW, r, moment, True, [(r["id"], float(r["last_ts"]))]))
    overflow = new_rows[push_max:]
    if overflow:
        out.append(_collapse_row(overflow, moment))
    for r in recent_rows:
        out.append(_row(PREFIX_RECENT, r, moment, False, []))
    return out


def _collapse_row(overflow: List[sqlite3.Row], moment: float) -> Dict[str, Any]:
    """超出推送上限的新事折叠行：「另有 N 条较轻的：发起拥抱×3、发生争执×2」。
    N 与各 label 的 ×n 均按发生次数（count 字段）计；该行保留时其包含的全部
    (id, last_ts) 才算送达。"""
    label_counts: Dict[str, int] = {}
    total = 0
    for r in overflow:
        label_counts[r["label"] or r["type"]] = label_counts.get(
            r["label"] or r["type"], 0) + int(r["count"])
        total += int(r["count"])
    parts = "、".join(f"{label}×{n}" for label, n in
                     sorted(label_counts.items(), key=lambda kv: (-kv[1], kv[0])))
    return {"text": f"另有 {total} 条较轻的：{parts}",
            "severity": min(int(r["severity"]) for r in overflow),
            "new": True,
            "last_ts": max(float(r["last_ts"]) for r in overflow),
            "deliver": [(r["id"], float(r["last_ts"])) for r in overflow]}


def mark_delivered(items: Sequence[Tuple[str, float]],
                   store_dir: Optional[Path] = None,
                   now: Optional[float] = None) -> int:
    """版本化已读标记：按装配时保存的 (id, last_ts) 条件更新 delivered_at。

    回合进行中同一事件又发生合并 → last_ts 已变化 → 旧回合的 (id, last_ts)
    不再匹配，新的一次保持未读。返回实际更新的行数。
    """
    moment = time.time() if now is None else float(now)
    conn = _connect(store_dir)
    updated = 0
    try:
        try:
            conn.execute("BEGIN IMMEDIATE")
            for event_id, last_ts in items:
                cur = conn.execute(
                    "UPDATE world_events SET delivered_at=? "
                    "WHERE id=? AND last_ts=? AND target_npc IS NOT NULL",
                    (moment, str(event_id), float(last_ts)))
                updated += cur.rowcount
            conn.commit()
        except BaseException:
            conn.rollback()
            raise
    finally:
        conn.close()
    return updated


# ── 可见查询（check_player_log / 目录行；过滤在 SQL 完成）─────

def _visible_clause(npc_id: str) -> Tuple[str, List[Any]]:
    """可见性过滤（SQL 层）：一般行为（target_npc IS NULL）且 public 或自己
    在 event_witnesses 里。"""
    return ("target_npc IS NULL AND (visibility='public' OR id IN "
            "(SELECT event_id FROM event_witnesses WHERE npc_id=?))", [npc_id])


def _escape_like(text: str) -> str:
    return text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def visible_acts(npc_id: str, keyword: Optional[str] = None, minutes: Optional[int] = None,
                 limit: int = 8, store_dir: Optional[Path] = None,
                 now: Optional[float] = None, game: Optional[str] = None,
                 save_id: str = DEFAULT_SAVE_ID) -> Tuple[List[Dict[str, Any]], int]:
    """该 NPC 可见的一般行为查询（只读）→ (行列表, 匹配总行数)。

    只取 target_npc IS NULL、save_id 匹配（给了 game 再按游戏过滤）且
    public 或本人目击的事件。keyword 匹配 type/label/summary 子串（LIKE 转义）；
    minutes 只看最近多少分钟；按 last_ts 倒序取前 limit 条。
    可见性过滤在 SQL 里完成。
    """
    require_npc_id(npc_id)
    moment = time.time() if now is None else float(now)
    where, args = _visible_clause(npc_id)
    scope_sql, scope_args = _scope_sql(game, save_id)
    where += f" AND {scope_sql}"
    args += scope_args
    if keyword:
        pattern = f"%{_escape_like(keyword)}%"
        where += (" AND (type LIKE ? ESCAPE '\\' OR label LIKE ? ESCAPE '\\' "
                  "OR summary LIKE ? ESCAPE '\\')")
        args += [pattern, pattern, pattern]
    if minutes is not None:
        where += " AND last_ts >= ?"
        args.append(moment - float(minutes) * 60.0)
    conn = _connect(store_dir)
    try:
        total = int(conn.execute(
            f"SELECT COUNT(*) FROM world_events WHERE {where}", args).fetchone()[0])
        rows = conn.execute(
            f"SELECT id, last_ts, type, phase, label, summary, count, location "
            f"FROM world_events WHERE {where} ORDER BY last_ts DESC LIMIT ?",
            args + [max(1, int(limit))]).fetchall()
    finally:
        conn.close()
    return [dict(r) for r in rows], total


def format_log_lines(rows: List[Dict[str, Any]], remaining: int = 0,
                     now: Optional[float] = None) -> str:
    """查询行 → 给 LLM 的文本：`[编号6位] 相对时间｜label｜summary ×n｜地点`。
    无地点省略最后一段；超出 limit 加一行「还有 N 条没列出」；无结果给固定文案。
    phase 不是 started 时在 summary 后、×n 前加阶段标记（与推送行同口径）。"""
    moment = time.time() if now is None else float(now)
    if not rows:
        return NO_RESULT_TEXT
    lines: List[str] = []
    for r in rows:
        label = r.get("label") or r.get("type")
        mark = _phase_mark(r.get("phase"))
        times = f" ×{r['count']}" if int(r.get("count", 1)) > 1 else ""
        line = (f"[{str(r['id'])[:6]}] {relative_time(float(r['last_ts']), moment)}"
                f"｜{label}｜{r['summary']}{mark}{times}")
        if r.get("location"):
            line += f"｜{r['location']}"
        lines.append(line)
    if remaining > 0:
        lines.append(f"还有 {remaining} 条没列出")
    return "\n".join(lines)


# ── 目录行（让 AI 知道有东西可查）──────────────────────────

def digest_info(npc_id: str, store_dir: Optional[Path] = None,
                now: Optional[float] = None, game: Optional[str] = None,
                save_id: str = DEFAULT_SAVE_ID) -> Tuple[str, bool]:
    """(目录行文本, 是否有可见记录)，一次查询两用（目录行 + 工具开关）。

    只统计该 NPC 可见（public 或本人目击）的一般行为，按 save_id 与可选 game
    过滤。总条数按数据库记录行数计；各 label 的次数按 count 字段计；数量最多的
    前 3 个 label 进文案。窗口 = NPC_PLAYER_LOG_DIGEST_MINUTES；没有记录 →
    ("", False)（目录行整块省略、不带查询工具）。
    """
    require_npc_id(npc_id)
    moment = time.time() if now is None else float(now)
    cutoff = moment - config.player_log_digest_minutes() * 60.0
    where, args = _visible_clause(npc_id)
    scope_sql, scope_args = _scope_sql(game, save_id)
    where += f" AND {scope_sql}"
    args += scope_args
    conn = _connect(store_dir)
    try:
        rows = conn.execute(
            f"SELECT label, type, count FROM world_events WHERE last_ts >= ? AND {where}",
            [cutoff] + args).fetchall()
    finally:
        conn.close()
    if not rows:
        return "", False
    label_counts: Dict[str, int] = {}
    for r in rows:
        label_counts[r["label"] or r["type"]] = (
            label_counts.get(r["label"] or r["type"], 0) + int(r["count"]))
    top = sorted(label_counts.items(), key=lambda kv: (-kv[1], kv[0]))[:3]
    parts = "、".join(f"{label}×{n}" for label, n in top)
    hours = config.player_log_digest_minutes() / 60.0
    return (f"你能查到最近 {hours:g} 小时内 {len(rows)} 条玩家行为（{parts}），"
            f"想了解细节可查记录"), True


# ── 调试查询（GET /api/events）────────────────────────────

def list_events(kind: str, npc_id: Optional[str] = None, limit: int = 50,
                store_dir: Optional[Path] = None, game: Optional[str] = None,
                save_id: Optional[str] = None) -> List[Dict[str, Any]]:
    """按 last_ts 倒序的原始行（保留全部字段，含 delivered_at 与 JSON 文本 detail）。

    kind=to_npc：target_npc 非空；npc_id 给了就过滤该 NPC 的互动。
    kind=by_player：target_npc IS NULL；npc_id 给了就过滤该 NPC **可见**的行为
    （便于调试可见性），不给就全量。game / save_id 不给则不做该维度过滤。
    """
    if kind not in _KINDS:
        raise ValueError(f"kind 必须是 {' 或 '.join(_KINDS)}")
    limit = max(1, min(200, int(limit)))
    conn = _connect(store_dir)
    try:
        if kind == KIND_TO_NPC:
            sql = "SELECT * FROM world_events WHERE target_npc IS NOT NULL"
            args: List[Any] = []
            if npc_id:
                sql += " AND target_npc=?"
                args.append(require_npc_id(npc_id))
        else:
            sql = "SELECT * FROM world_events WHERE target_npc IS NULL"
            args = []
            if npc_id:
                where, vis_args = _visible_clause(require_npc_id(npc_id))
                sql += f" AND ({where})"
                args += vis_args
        if game is not None:
            sql += " AND game IN (?, 'default')"
            args.append(game)
        if save_id is not None:
            sql += " AND save_id=?"
            args.append(save_id)
        sql += " ORDER BY last_ts DESC LIMIT ?"
        args.append(limit)
        return [dict(r) for r in conn.execute(sql, args).fetchall()]
    finally:
        conn.close()
