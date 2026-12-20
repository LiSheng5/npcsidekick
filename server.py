"""HTTP 服务 —— 大脑 ↔ mod 的契约实现。

端点：
  POST /api/capabilities   mod 报到：声明能力清单（白名单唯一闸门）+ 执行接口 + 心跳
  POST /api/talk           对话：SSE 流式（delta / action / audio / done 帧）
  POST /api/action_result  动作结果回报 → 只销账，不写记忆卡（可选通道，长动作才用）
  POST /api/events         玩家行为库写入（Sims 4 mod：对这个 NPC 的互动 + 一般行为）
  GET  /api/events         玩家行为库调试查询（kind=to_npc / by_player）
  POST /api/tts            语音合成（独立输出通道，不属于 mod 契约）
  POST /api/usage/reset    清空花费统计（控制台「重置统计」用，幂等）
  GET  /api/state          服务器概况（调试）
  GET  /api/npcs           各 NPC 状态摘要（调试）

执行模型：**动作 = LLM 直接调用的工具**。
  记忆工具由本进程执行；动作工具由本服务**同步调用**该动作所属 mod 的 `execute_url`（协议 §3），
  结果作为工具消息回上下文继续推理（**不写记忆卡**，完整约定见 README「执行结果与『不确定』契约」）；
  长动作 / 结果不确定（running / 超时 unknown）除外，按 call_id 走 `/api/action_result`
  回报销账（详见 README「执行结果与『不确定』契约」）。
  多 mod：每回合合并全部在线且给了 execute_url 的 mod 的动作（单 mod 裸名，多 mod `mod__action`），
  调用按条目自带的路由信息发回各自 mod。

两条通道严格分离（台词只走 delta 帧，流末尾的 action 帧只是"已执行动作"的记录）：
  · 台词通道 = SSE 的 delta 帧，只有角色说的话
  · 结构化通道 = action 帧，在流末尾，mod **不需要**照它做任何事（仅记录/展示）
  · 语音通道 = audio 帧（仅 voice=true 时），在 done 之前，缺依赖/超时则不出帧

本文件只留"契约端点 + 应用装配"：
  · 回合主体（LLM ↔ 工具循环、动作同步转发）在 `turn.py`
  · 玩家行为库存储/合并/推送/查询在 `events.py`
  · 角色卡读取/编译在 `core/personas.py`；LLM 设置在 `core/llm_runtime.py`
"""
from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional
from urllib.parse import urlparse

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import RedirectResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles

from core.client import LLMClient
from core.config import context_window, summary_keep_recent, summary_ratio
from core.config_flags import env_float
from core import model_catalog
from core import protocol
from core import usage_ledger
from core.llm_runtime import (
    apply_llm_settings,
    build_default_client,
    key_perm_hint,
    list_remote_models,
    llm_config_status,
    reasoning_effort,
    reset_llm_settings,
    short_err,
)
from core.logging_config import log
from core.paths import Paths, default_paths, valid_npc_id
from core.personas import PersonaError, persona_ids, persona_path, read_persona
from http_util import json_body
from pending import PendingActions

import chatlog
import console_api
import events
import memory
import tools
import tts
import turn

# 控制台静态资源（零构建：index.html + styles.css + 多个按职责拆分的 JS）—— 属代码文件，不随 Paths 注入
CONSOLE_DIR = Path(__file__).resolve().parent / "web" / "console"

# 不预设厂商：模型名 / key / 端点三件套由用户自配（AGENT_MODEL / NPC_API_KEY / NPC_BASE_URL）

# mod 心跳超时（秒）：超时视该 mod 离线，不再调用任何动作
DEFAULT_HEARTBEAT_TIMEOUT = 60.0
_ENV_HEARTBEAT_TIMEOUT = "NPC_MOD_HEARTBEAT_TIMEOUT"

# 动作执行等待上限（秒）：大脑同步调 mod 的 execute_url 时最多等这么久
DEFAULT_EXECUTE_TIMEOUT = 30.0
_ENV_EXECUTE_TIMEOUT = "NPC_EXECUTE_TIMEOUT"


def heartbeat_timeout() -> float:
    """mod 心跳超时（现读，可热切）：NPC_MOD_HEARTBEAT_TIMEOUT 秒，默认 60。"""
    return env_float(_ENV_HEARTBEAT_TIMEOUT, DEFAULT_HEARTBEAT_TIMEOUT, minimum=0.0)


def execute_timeout() -> float:
    """动作执行等待上限（现读，可热切）：NPC_EXECUTE_TIMEOUT 秒，默认 30。"""
    return env_float(_ENV_EXECUTE_TIMEOUT, DEFAULT_EXECUTE_TIMEOUT, minimum=0.0)


# ── 角色卡（读取/枚举在 core/personas.py，这里只管 HTTP 口径）──

def load_persona(persona_dir: Path, npc_id: str) -> Dict[str, Any]:
    """读 personas/{id}.json；缺失/非法 → HTTPException(400)。"""
    try:
        path = persona_path(persona_dir, npc_id)
    except ValueError as exc:                # npc_id 路径穿越企图
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    try:
        persona = read_persona(path)
    except PersonaError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if not persona.get("id"):
        raise HTTPException(status_code=400, detail=f"角色卡缺少 id 字段: {path}")
    return persona


# ── 能力清单登记 + 心跳 ───────────────────────────────────

class Registry:
    """mod 能力清单与心跳状态（每个 app 一个实例）。"""

    def __init__(self, timeout: Optional[float] = None):
        self._mods: Dict[str, Dict[str, Any]] = {}
        self._timeout_override = timeout
        # 进程内「每 mod 每类告警只记一次日志」的去重集合。必须独立于 _mods：
        # declare() 每次覆盖条目，塞进条目里会被下一次报到抹掉（Q2）。
        self._warned: set = set()

    def timeout(self) -> float:
        return heartbeat_timeout() if self._timeout_override is None else self._timeout_override

    def warn_once(self, mod: str, code: str) -> bool:
        """该 mod 的这类告警是否首次出现：首次 → True 并记下；之后 → False。"""
        key = (mod, code)
        if key in self._warned:
            return False
        self._warned.add(key)
        return True

    def declare(self, mod: str, actions: List[dict],
                execute_url: Optional[str] = None) -> None:
        url = execute_url.strip() if isinstance(execute_url, str) else ""
        self._mods[mod] = {"actions": list(actions), "execute_url": url or None,
                           "last_seen": time.time()}

    def touch(self, mod: str) -> None:
        entry = self._mods.get(mod)
        if entry is not None:
            entry["last_seen"] = time.time()

    def online(self, mod: str) -> bool:
        entry = self._mods.get(mod)
        if entry is None:
            return False
        return (time.time() - entry["last_seen"]) <= self.timeout()

    def online_mods(self) -> List[str]:
        return [m for m in self._mods if self.online(m)]

    def actions(self, mod: Optional[str]) -> List[dict]:
        """该 mod 声明且在线时的动作清单；离线/未知 → 空（不调用动作）。

        **测试/兼容专用**：生产 `/api/talk` 走 `tool_capabilities()` 的条目级路由，
        不调用本方法。`mod=None` 只在恰好一个在线 mod 时兜底。
        """
        if mod:
            return list(self._mods[mod]["actions"]) if self.online(mod) else []
        online = self.online_mods()
        if len(online) == 1:                     # 只有一个在线 mod → 就是它
            return list(self._mods[online[0]]["actions"])
        return []

    def tool_capabilities(self) -> List[dict]:
        """本回合可用的全部动作：所有在线、给了 execute_url 且声明了动作的 mod 合并。

        命名规则（见 tools.action_tool_name）：
          · 只有一个 mod 有可执行动作 → 工具名保持裸动作名（老行为，向后兼容）
          · 多个 mod 有可执行动作 → 工具名 `mod__action`，不同 mod 的同名动作可共存
        每条 = 原动作声明 + `{name: 工具名, action: 原始动作名, mod, execute_url}`：
        turn 按条目里的 execute_url / mod 把调用路由回各自的 mod，发给 mod 的 `action`
        仍是原始动作名（mod 不需要认识命名空间）。
        保留字动作（remember / recall / check_player_log）始终过滤；同 mod 内同名动作
        取先声明的。返回顺序 = 注册表顺序（按 mod、按声明序），build_tool_definitions
        会再按工具名排序保证工具定义前缀稳定。
        """
        entries: List[dict] = []
        mods = [m for m in self.online_mods()
                if self._mods[m].get("execute_url") and self._mods[m].get("actions")]
        namespaced = len(mods) > 1
        taken: set = set()
        for mod in mods:
            seen_bare: set = set()
            for action in self._mods[mod]["actions"]:
                bare = str((action or {}).get("name", "")).strip()
                if not bare or bare in tools.RESERVED_TOOLS or bare in seen_bare:
                    continue
                seen_bare.add(bare)
                tool_name = tools.action_tool_name(mod, bare, namespaced, taken)
                taken.add(tool_name)
                entry = dict(action)
                entry.update({"name": tool_name, "action": bare, "mod": mod,
                              "execute_url": self._mods[mod]["execute_url"]})
                entries.append(entry)
        return entries

    def execute_url(self, mod: Optional[str]) -> Optional[str]:
        """该 mod 的执行接口地址（协议 §1）；离线 / 未知 / 没给 → None。

        没给执行接口 = 该 mod 没有可执行的动作 —— 动作工具不进 LLM 的工具定义。
        **测试/兼容专用**：生产 `/api/talk` 走 `tool_capabilities()` 的条目级路由，
        不调用本方法。`mod=None` 只在恰好一个在线 mod 时兜底。
        """
        if mod:
            entry = self._mods.get(mod)
            if entry is None or not self.online(mod):
                return None
            return entry.get("execute_url")
        online = self.online_mods()
        if len(online) == 1:                     # 只有一个在线 mod → 就是它
            return self._mods[online[0]].get("execute_url")
        return None

    def state(self) -> Dict[str, Any]:
        now = time.time()
        return {
            m: {
                "online": self.online(m),
                "actions": len(e["actions"]),
                "execute_url": e.get("execute_url"),
                "last_seen_s_ago": round(now - e["last_seen"], 1),
            }
            for m, e in self._mods.items()
        }

    def dump(self) -> Dict[str, Dict[str, Any]]:
        """全部登记条目的只读视图（含完整动作清单）。

        控制台的能力清单页用这个（要展示每条动作的 desc/params）；
        /api/state 用 state()（只报数量，更紧凑）。控制台不直接访问 `_mods`。
        """
        return {m: dict(e) for m, e in self._mods.items()}


# ── 请求校验（字段缺失/非法 → 400，响亮失败）────────────────

def _require_text(body: Dict[str, Any], key: str) -> str:
    value = body.get(key)
    if not isinstance(value, str) or not value.strip():
        raise HTTPException(status_code=400, detail=f"字段 {key} 必填且必须是非空字符串")
    return value.strip()


def _require_npc_id(npc_id: str) -> str:
    """npc_id 会被拼进文件名：非法（含 `../` 穿越企图）→ 400。"""
    if not valid_npc_id(npc_id):
        raise HTTPException(status_code=400, detail=f"非法的 NPC id: {npc_id}")
    return npc_id


def _parse_save_id(raw: Any) -> str:
    """可选 save_id：缺省 default；非法（类型/长度/字符同现有 id 校验）→ 400。"""
    if raw is None:
        return events.DEFAULT_SAVE_ID
    if not isinstance(raw, str):
        raise HTTPException(status_code=400, detail="字段 save_id 必须是字符串")
    value = raw.strip()
    if not events.valid_save_id(value):
        raise HTTPException(status_code=400, detail=f"非法的 save_id: {raw}")
    return value


# ── 应用 ─────────────────────────────────────────────────

@dataclass
class _GameCtx:
    """create_app 的装配产物 —— 游戏面端点工厂共用的那袋状态与收账工具。

    端点本体按资源分组在 `_routes_*` 工厂里；create_app 只做装配。
    """

    registry: Registry
    persona_dir: Path
    store_dir: Path
    llm_holder: Dict[str, Any]                 # 大脑可被页面热换，端点一律读 holder["client"]
    pending_actions: PendingActions
    executor: Optional[Any]
    started_at: float
    summary_scheduler: turn.SummaryScheduler = field(default_factory=turn.SummaryScheduler)
    locks: Dict[str, asyncio.Lock] = field(default_factory=dict)

    def lock_for(self, npc_id: str) -> asyncio.Lock:
        return self.locks.setdefault(npc_id, asyncio.Lock())

    async def expire_pending_actions(self) -> None:
        """TTL 到点还没等到回报的动作 → 顺手清掉（不开后台任务），只告警、不写卡。"""
        for info in self.pending_actions.expire():
            log.warning("pending_action_expired", call_id=info["call_id"],
                        npc_id=info["npc_id"], action=info["action"])


def _routes_contract(app: FastAPI, ctx: _GameCtx) -> None:
    """mod 契约端点：报到（capabilities）/ 对话（talk）/ 动作结果回报（action_result）。"""

    @app.post("/api/capabilities")
    async def capabilities(request: Request):
        body = await json_body(request)
        mod = _require_text(body, "mod")
        execute_url = body.get("execute_url")
        if execute_url is not None and not isinstance(execute_url, str):
            raise HTTPException(status_code=400, detail="字段 execute_url 必须是字符串")
        if isinstance(execute_url, str) and execute_url.strip():
            # 要 POST 的地址必须是 http(s) —— file:// 之类别的 scheme 一律不收（SSRF 面收紧）
            parsed = urlparse(execute_url.strip())
            if parsed.scheme not in ("http", "https") or not parsed.netloc:
                raise HTTPException(status_code=400,
                                    detail="字段 execute_url 必须是 http(s) URL")
        actions = body.get("actions")
        if not isinstance(actions, list) or not actions:
            raise HTTPException(status_code=400, detail="字段 actions 必填且必须是非空数组")
        clean = []
        legacy_param_actions: List[str] = []
        for i, action in enumerate(actions):
            if not isinstance(action, dict):
                raise HTTPException(status_code=400, detail=f"actions[{i}] 必须是对象")
            name = action.get("name")
            if not isinstance(name, str) or not name.strip():
                raise HTTPException(status_code=400, detail=f"actions[{i}].name 必填")
            # 动作级描述：desc 或 description 至少一个非空字符串（description 优先；
            # 归一单一来源 tools.action_desc）；未知动作级字段照旧丢弃（K5）
            desc = tools.action_desc(action)
            if not desc.strip():
                raise HTTPException(status_code=400, detail=f"actions[{i}].desc 必填")
            params = action.get("params", {})
            if params is not None and not isinstance(params, dict):
                raise HTTPException(status_code=400, detail=f"actions[{i}].params 必须是对象")
            for key, spec in (params or {}).items():
                # params 值两种形态：字符串（老写法）/ 对象 {type, enum, desc|description,
                # minimum, maximum, optional}；形态非法当场 400，别等 LLM 看到一份坏 schema
                problem = tools.param_spec_error(spec)
                if problem:
                    raise HTTPException(
                        status_code=400,
                        detail=f"actions[{i}].params.{key} {problem}")
            if any(isinstance(spec, str) for spec in (params or {}).values()):
                legacy_param_actions.append(name.strip())
            clean.append({"name": name.strip(), "desc": desc.strip(), "params": params or {}})

        # 协议版本协商：protocol_version 可选。缺省 → legacy（老 mod 老行为）；
        # 给出但解析不出 / 主版本不兼容 → 告警 + 响应 warnings，仍放行（不拒绝，本阶段只警告）。
        warnings: List[Dict[str, str]] = []
        raw_version = body.get("protocol_version")
        if raw_version is None:
            legacy = True
        else:
            mod_major = protocol.parse_major(raw_version)
            if mod_major is None:
                legacy = True
                warnings.append({
                    "code": "protocol_version_unparseable",
                    "message": (f"protocol_version 解析不出主版本号；本次按 legacy 放行，"
                                f"当前大脑协议版本为 {protocol.PROTOCOL_VERSION}"),
                })
                log.warning("protocol_version_unparseable", mod=mod,
                            received=str(raw_version)[:80])
            elif mod_major != protocol.PROTOCOL_MAJOR:
                legacy = True
                warnings.append({
                    "code": "protocol_version_incompatible",
                    "message": (f"mod 声明的协议主版本 {mod_major} 与大脑的 "
                                f"{protocol.PROTOCOL_MAJOR} 不兼容；本次仍按 legacy 放行"),
                })
                log.warning("protocol_version_incompatible", mod=mod,
                            mod_major=mod_major, brain_major=protocol.PROTOCOL_MAJOR,
                            received=str(raw_version)[:80])
            else:
                legacy = False

        # 老字符串参数写法：仍接受、不拒绝；声明里还在用就每次在 warnings 里提示
        # 「将在 v1 冻结时移除」，但同一 mod 的告警日志进程内只记一次（Q2）。
        if legacy_param_actions:
            warnings.append({
                "code": "legacy_param_syntax",
                "message": ("动作 " + "、".join(legacy_param_actions)
                            + " 的参数声明仍是老字符串写法；将在 v1 冻结时移除，"
                              "请改用对象写法（{\"type\": \"string\", \"description\": \"说明\"}）"),
            })
            if ctx.registry.warn_once(mod, "legacy_param_syntax"):
                log.warning("legacy_param_syntax", mod=mod,
                            actions=legacy_param_actions)

        ctx.registry.declare(mod, clean, execute_url=execute_url)
        log.info("capabilities_declared", mod=mod, actions=len(clean),
                 execute_url=bool(str(execute_url or "").strip()))
        return {"ok": True, "mod": mod, "actions": [a["name"] for a in clean],
                "protocol_version": protocol.PROTOCOL_VERSION,
                "legacy": legacy,
                "warnings": warnings}

    @app.post("/api/talk")
    async def talk(request: Request):
        body = await json_body(request)
        npc_id = _require_npc_id(_require_text(body, "npc_id"))
        message = _require_text(body, "message")
        observation = body.get("observation")
        mod = body.get("mod")
        if isinstance(mod, str) and mod.strip():
            ctx.registry.touch(mod.strip())
            mod = mod.strip()
        else:
            mod = None

        persona = load_persona(ctx.persona_dir, npc_id)
        save_id = _parse_save_id(body.get("save_id"))
        # 对话通道：缺省 main（游戏内 mod 老客户端不受影响）；play = 控制台试对话独立窗口
        raw_channel = body.get("channel", chatlog.CHANNEL_MAIN)
        if not isinstance(raw_channel, str) or raw_channel not in chatlog.CHANNELS:
            raise HTTPException(status_code=400,
                                detail=f"channel 只能是 {' / '.join(chatlog.CHANNELS)}")
        channel = raw_channel
        # 动作要"能执行"才进 LLM 的工具定义：合并所有在线 + 给了执行接口的 mod。
        # 单 mod → 裸动作名（兼容）；多 mod → `mod__action`，每条动作自带 execute_url / mod
        # 由 turn 按条目路由（协议 §1/§3）。请求里的 mod 只用于心跳与事件按 game 过滤。
        capabilities = ctx.registry.tool_capabilities()
        llm = ctx.llm_holder["client"]     # 页面换过脑就拿到新的
        timeout = ctx.registry.timeout()
        wants_voice = bool(body.get("voice"))        # 按需输出通道：默认纯文本
        await ctx.expire_pending_actions()  # 每轮对话开始顺手清理过期待定动作（§4）

        return StreamingResponse(
            turn.stream_turn(llm=llm, npc_id=npc_id, message=message, persona=persona,
                             observation=observation, capabilities=capabilities,
                             execute_url=None, mod=mod, executor=ctx.executor,
                             lock=ctx.lock_for(npc_id), pending_actions=ctx.pending_actions,
                             wants_voice=wants_voice, save_id=save_id,
                             store_dir=ctx.store_dir, execute_timeout=execute_timeout,
                             summary_scheduler=ctx.summary_scheduler, channel=channel),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no",
                     "X-Mod-Heartbeat-Timeout": str(timeout),
                     "X-Protocol-Version": protocol.PROTOCOL_VERSION},
        )

    @app.post("/api/action_result")
    async def action_result(request: Request):
        """长动作回报（协议 §4）：**只销账，不写记忆卡**（完整约定见 README）。

        回报只是把 pending 里那条销掉，让它离开近况层的「进行中 / 待确认」。
        1. 带 `call_id` 且命中登记 → 销账，`matched=true`
        2. 带 `call_id` 但没命中（重复回报 / 未知 / 已被 TTL 清掉）→ 仍返回 200，`matched=false`
        3. 不带 `call_id`（旧 mod）→ 按 `(npc_id, action)` 取最早的登记（FIFO）
        """
        body = await json_body(request)
        npc_id = _require_npc_id(_require_text(body, "npc_id"))
        action = _require_text(body, "action")
        ok = body.get("ok")
        if not isinstance(ok, bool):
            raise HTTPException(status_code=400, detail="字段 ok 必填且必须是布尔值")
        note = body.get("note", "")
        if note is None:
            note = ""
        if not isinstance(note, str):
            raise HTTPException(status_code=400, detail="字段 note 必须是字符串")

        raw_call_id = body.get("call_id")
        if raw_call_id is not None and not isinstance(raw_call_id, str):
            raise HTTPException(status_code=400, detail="字段 call_id 必须是字符串")
        call_id = (raw_call_id or "").strip()

        mod = body.get("mod")
        mod_value = mod.strip() if isinstance(mod, str) and mod.strip() else None
        if mod_value:
            # 捎带 mod 也算一次心跳（协议 §1）：长动作执行完回报时，mod 不该被判离线。
            # 只刷新已报到过的 mod；不带 mod 就不猜是哪一个。
            ctx.registry.touch(mod_value)

        if call_id:
            matched = ctx.pending_actions.resolve(call_id) is not None
            if not matched:
                log.warning("action_result_unmatched", npc_id=npc_id, action=action,
                            call_id=call_id)
                return {"ok": True, "npc_id": npc_id, "entry": None, "matched": False}
        else:
            # 旧 mod 不带 call_id：带 mod 时只销该 mod 的登记（多 mod 同名动作不串账）
            matched = ctx.pending_actions.resolve_legacy(
                npc_id, action, mod=mod_value) is not None

        await ctx.expire_pending_actions()  # 每个回报到达顺手清理过期待定动作（§4）
        log.info("action_result_received", npc_id=npc_id, action=action, ok=ok,
                 matched=matched, call_id=call_id or None)
        return {"ok": True, "npc_id": npc_id, "entry": None, "matched": matched}


def _routes_events(app: FastAPI, ctx: _GameCtx) -> None:
    """玩家行为库端点：POST /api/events（mod 写入，两个库共用）/ GET /api/events（调试）。"""

    @app.post("/api/events")
    async def post_events(request: Request):
        """mod 写入玩家行为事件（Sims 4 用 `"mod": "sims4"`；数据格式见 README）。

        整批原子：任何一条非法 → 400（detail 指明 `events[i].字段`），整批不落库；
        数据库异常 → 整批回滚并回明确 5xx，不得假成功。`mod` 可选，带上即刷新心跳。
        """
        body = await json_body(request)
        mod = body.get("mod")
        if mod is not None and not isinstance(mod, str):
            raise HTTPException(status_code=400, detail="字段 mod 必须是字符串")
        mod_value = mod.strip() if isinstance(mod, str) and mod.strip() else None
        if mod_value:
            ctx.registry.touch(mod_value)     # 捎带心跳（只刷新已报到过的 mod）
        game = mod_value or events.DEFAULT_GAME
        save_id = _parse_save_id(body.get("save_id"))
        try:
            normalized = events.validate_events(body.get("events"))
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        try:
            accepted, merged = await asyncio.to_thread(
                events.record_events, normalized, store_dir=ctx.store_dir,
                game=game, save_id=save_id)
        except Exception as exc:              # 整批已回滚：明确 5xx，绝不装成功
            log.warning("events_write_failed",
                        error=short_err(exc, store_dir=ctx.store_dir, limit=160))
            raise HTTPException(status_code=500,
                                detail="事件写入失败，整批已回滚") from exc
        log.info("events_recorded", accepted=accepted, merged=merged,
                 mod=mod_value, game=game, save_id=save_id)
        return {"ok": True, "accepted": accepted, "merged": merged}

    @app.get("/api/events")
    async def get_events(request: Request):
        """调试查询：`kind` 必填（to_npc / by_player，避免混合两种行结构）；
        `npc_id` 可选（to_npc 过滤目标 NPC；by_player 过滤该 NPC 可见的行为）；
        `game` / `save_id` 可选（不给则不做该维度过滤）；
        `limit` 默认 50、上限 200；按 `last_ts` 倒序返回原始行。"""
        params = request.query_params
        kind = (params.get("kind") or "").strip()
        if kind not in ("to_npc", "by_player"):
            raise HTTPException(status_code=400,
                                detail="参数 kind 必须是 to_npc 或 by_player")
        npc_id = (params.get("npc_id") or "").strip()
        if npc_id:
            _require_npc_id(npc_id)
        else:
            npc_id = None
        game = (params.get("game") or "").strip() or None
        save_id = (params.get("save_id") or "").strip() or None
        if save_id is not None and not events.valid_save_id(save_id):
            raise HTTPException(status_code=400, detail=f"非法的 save_id: {save_id}")
        try:
            limit = int((params.get("limit") or "50").strip())
        except ValueError as exc:
            raise HTTPException(status_code=400, detail="参数 limit 必须是整数") from exc
        rows = await asyncio.to_thread(events.list_events, kind, npc_id,
                                       limit, ctx.store_dir,
                                       game=game, save_id=save_id)
        return {"ok": True, "kind": kind, "events": rows}


def _routes_status(app: FastAPI, ctx: _GameCtx) -> None:
    """非契约端点：语音合成（tts）、状态查询（state / npcs，调试用）。"""

    @app.post("/api/usage/reset")
    async def usage_reset():
        """清空花费统计（只删 usage_ledger.jsonl，不动聊天记录与记忆）。

        控制台「重置统计」按钮用。账本本来就不存在也算成功 —— 幂等。
        """
        ok = await asyncio.to_thread(usage_ledger.clear, ctx.store_dir)
        return {"ok": ok}

    @app.post("/api/tts")
    async def tts_endpoint(request: Request):
        """给任意文本配音（含本地对话表 / 头顶气泡）。未装 edge-tts → 503。

        voice 缺省时按 npc_id 的角色卡取音色，再缺省用全局默认。
        """
        body = await json_body(request)
        text = _require_text(body, "text")
        if not tts.available():
            raise HTTPException(status_code=503, detail="edge-tts 未安装")
        voice = body.get("voice")
        if not isinstance(voice, str) or not voice.strip():
            npc_id = body.get("npc_id")
            persona = None
            if isinstance(npc_id, str) and npc_id.strip():
                try:
                    persona = await asyncio.to_thread(load_persona, ctx.persona_dir,
                                                      npc_id.strip())
                except HTTPException:
                    persona = None
            voice = tts.voice_for(persona)
        audio = await tts.synthesize_safe(text, voice)
        return {"audio": tts.to_base64(audio) if audio else "", "voice": voice}

    @app.get("/api/state")
    def state():
        """同步 def：内部有文件 IO（llm_config / usage 账本），FastAPI 自动放线程池。"""
        return {
            "model": getattr(ctx.llm_holder["client"], "model", None),
            "llm": llm_config_status(store_dir=ctx.store_dir),   # 三件套状态：缺什么写什么
            "reasoning_effort": reasoning_effort(store_dir=ctx.store_dir),
            "tts": tts.available(),
            "store_dir": str(ctx.store_dir),
            "persona_dir": str(ctx.persona_dir),
            "npcs": len(persona_ids(ctx.persona_dir)),
            "mods": ctx.registry.state(),
            "heartbeat_timeout_s": ctx.registry.timeout(),
            # 双端共享值经这里下发（与 heartbeat_timeout_s 同口径）：前端只渲染，不各抄一份
            "avatar_max_bytes": console_api.AVATAR_MAX_BYTES,
            "delete_kept_note": console_api.DELETE_KEPT_NOTE,
            # 角色卡字段说明（帮助表）：单一来源在 console_api，前端只渲染
            "persona_field_help": console_api.PERSONA_FIELD_HELP,
            # 摘要阈值两项随 env 可热切，前端聊天页文案按它现算
            "summary_ratio": summary_ratio(),
            "summary_keep_recent": summary_keep_recent(),
            # 上下文窗口（页面 > store/llm_config.json > 环境变量），前端按它算触发线
            "context_window": context_window(store_dir=ctx.store_dir),
            # 成本计量：今日 + 累计的 token 与估算费用（按模型分组）。查不到价格的模型
            # 只报 token、cost_usd 为 null —— 页面别把它当 0 显示成"免费"。
            "usage": usage_ledger.status(store_dir=ctx.store_dir),
            "uptime_s": round(time.time() - ctx.started_at, 1),
        }

    @app.get("/api/npcs")
    def npcs():
        """同步 def：内部有文件 IO（记忆卡 / 聊天记录），FastAPI 自动放线程池。"""
        result = []
        for npc_id in persona_ids(ctx.persona_dir):
            try:
                entries = memory.load_card(npc_id, store_dir=ctx.store_dir)
                msgs = chatlog.load_turns(npc_id, store_dir=ctx.store_dir)
            except Exception as exc:         # 坏卡/异常文件名只影响它自己
                result.append({"npc_id": npc_id, "error": str(exc)})
                continue
            result.append({
                "npc_id": npc_id,
                "memory_entries": len(entries),
                "chat_messages": len(msgs),
                "last_activity": max([m["ts"] for m in msgs], default=0.0),
            })
        return {"npcs": result}


def create_app(llm_client: Optional[LLMClient] = None,
               heartbeat_timeout_override: Optional[float] = None,
               executor: Optional[Any] = None,
               paths: Optional[Paths] = None) -> FastAPI:
    """组装应用。llm_client 可注入（测试用假 Provider）；None 时按环境自动创建。

    executor 可注入（测试用假执行器）：`async (url, payload, timeout) -> dict`；
    缺省走真实 HTTP（`turn._http_execute`）请求 mod 的 execute_url。
    paths 可注入（运行时数据目录：store / personas / avatars）；None 时用工程默认。
    """
    app = FastAPI(title="失控NPC v4", version="4.0")
    paths = paths or default_paths()
    avatar_dir = paths.avatar_dir
    registry = Registry(timeout=heartbeat_timeout_override)
    llm_holder: Dict[str, Any] = {"client": llm_client}
    started_at = time.time()

    perm_hint = key_perm_hint(store_dir=paths.store_dir)  # 只检测 api_key.txt 权限，不改文件
    if perm_hint:
        log.warning("api_key_file_permission", hint=perm_hint)

    if llm_client is None:
        try:
            llm_client = build_default_client(store_dir=paths.store_dir)
        except Exception as exc:                 # 无 key / 初始化失败 → 规则回复兜底
            log.warning("llm_unavailable",
                        error=short_err(exc, store_dir=paths.store_dir, limit=160))
            llm_client = None
    llm_holder["client"] = llm_client             # 自动创建的大脑也要进 holder（页面可热换）

    ctx = _GameCtx(registry=registry, persona_dir=paths.persona_dir,
                   store_dir=paths.store_dir, llm_holder=llm_holder,
                   pending_actions=PendingActions(), executor=executor,
                   started_at=started_at)
    _routes_contract(app, ctx)
    _routes_events(app, ctx)
    _routes_status(app, ctx)
    app.state.registry = registry
    app.state.llm_holder = llm_holder
    app.state.pending = ctx.pending_actions

    # ── 控制台（调试面，见 console_api.py，不属于 mod 契约）──
    avatar_dir.mkdir(parents=True, exist_ok=True)
    app.include_router(console_api.build_router(
        ctx.persona_dir, ctx.lock_for, registry, avatar_dir,
        store_dir=ctx.store_dir,
        llm_api={
            "status": lambda: llm_config_status(store_dir=ctx.store_dir),
            "apply": lambda patch: apply_llm_settings(patch, llm_holder,
                                                      store_dir=ctx.store_dir),
            "reset": lambda: reset_llm_settings(llm_holder, store_dir=ctx.store_dir),
            "models": lambda base_url, api_key: list_remote_models(
                base_url=base_url, api_key=api_key, store_dir=ctx.store_dir),
            "catalog": lambda q, provider, limit: model_catalog.search(
                q, store_dir=ctx.store_dir, limit=limit, provider=provider),
            "catalog_match": lambda name: model_catalog.best_match(
                name, store_dir=ctx.store_dir),
            "catalog_status": lambda: model_catalog.status(store_dir=ctx.store_dir),
            "catalog_refresh": lambda: model_catalog.refresh(store_dir=ctx.store_dir),
        }))
    app.mount("/avatars", StaticFiles(directory=str(avatar_dir)), name="avatars")
    if CONSOLE_DIR.is_dir():
        app.mount("/console", StaticFiles(directory=str(CONSOLE_DIR), html=True), name="console")

        @app.get("/", include_in_schema=False)
        async def root():
            return RedirectResponse(url="/console/")

    else:                                             # 静态资源缺失也不影响游戏面
        @app.get("/", include_in_schema=False)
        async def root_no_console():
            return {"service": "失控NPC v4", "console": "未安装（缺 web/console）",
                    "api": ["/api/talk", "/api/capabilities", "/api/action_result",
                            "/api/state", "/api/npcs"]}

    return app


app = create_app(llm_client=build_default_client())
