"""HTTP 服务 —— 大脑 ↔ 适配器的契约实现。

端点：
  POST /api/capabilities   适配器报到：声明能力清单（白名单唯一闸门）+ 执行接口 + 心跳
  POST /api/talk           对话：SSE 流式（delta / action / audio / done 帧）
  POST /api/action_result  动作结果回报 → 只销账，不写记忆卡（可选通道，长动作才用）
  POST /api/events         玩家行为库写入（Sims 4 适配器：对这个 NPC 的互动 + 一般行为）
  GET  /api/events         玩家行为库调试查询（kind=to_npc / by_player）
  POST /api/tts            语音合成（独立输出通道，不属于适配器契约）
  POST /api/usage/reset    清空花费统计（控制台「重置统计」用，幂等）
  GET  /api/state          服务器概况（调试）
  GET  /api/npcs           各 NPC 状态摘要（调试）

执行模型：**动作 = LLM 直接调用的工具**。
  记忆工具由本进程执行；动作工具由本服务**同步调用**该动作所属适配器的 `execute_url`（协议 §3），
  结果作为工具消息回上下文继续推理（**不写记忆卡**，完整约定见 docs/spec/protocol.md §3.3）；
  长动作 / 结果不确定（running / 超时 unknown）除外，按 call_id 走 `/api/action_result`
  回报销账（详见 docs/spec/protocol.md §3.4）。
  多适配器：每回合合并全部在线且给了 execute_url 的适配器的动作（单适配器裸名，多适配器 `adapter__action`），
  调用按条目自带的路由信息发回各自适配器。

两条通道严格分离（台词只走 delta 帧，流末尾的 action 帧只是"已执行动作"的记录）：
  · 台词通道 = SSE 的 delta 帧，只有角色说的话
  · 结构化通道 = action 帧，在流末尾，适配器 **不需要**照它做任何事（仅记录/展示）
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
from core.warnings import (CODE_ACTION_RESULT_MISMATCH, make_warning,
                           unknown_key_warnings)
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

# 适配器心跳超时（秒）：超时视该适配器离线，不再调用任何动作
DEFAULT_HEARTBEAT_TIMEOUT = 60.0
_ENV_HEARTBEAT_TIMEOUT = "NPC_ADAPTER_HEARTBEAT_TIMEOUT"

# 动作执行等待上限（秒）：大脑同步调适配器的 execute_url 时最多等这么久
DEFAULT_EXECUTE_TIMEOUT = 30.0
_ENV_EXECUTE_TIMEOUT = "NPC_EXECUTE_TIMEOUT"


def heartbeat_timeout() -> float:
    """适配器心跳超时（现读，可热切）：NPC_ADAPTER_HEARTBEAT_TIMEOUT 秒，默认 60。

    旧名 `NPC_MOD_HEARTBEAT_TIMEOUT` 已随术语统一一并移除（不留别名、不设弃用期）。
    """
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
    """适配器能力清单与心跳状态（每个 app 一个实例）。"""

    def __init__(self, timeout: Optional[float] = None):
        self._adapters: Dict[str, Dict[str, Any]] = {}
        self._timeout_override = timeout

    def timeout(self) -> float:
        return heartbeat_timeout() if self._timeout_override is None else self._timeout_override

    def declare(self, adapter: str, actions: List[dict],
                execute_url: Optional[str] = None,
                game: Optional[str] = None) -> None:
        url = execute_url.strip() if isinstance(execute_url, str) else ""
        self._adapters[adapter] = {"actions": list(actions), "execute_url": url or None,
                           "game": game, "last_seen": time.time()}

    def touch(self, adapter: str) -> None:
        entry = self._adapters.get(adapter)
        if entry is not None:
            entry["last_seen"] = time.time()

    def online(self, adapter: str) -> bool:
        entry = self._adapters.get(adapter)
        if entry is None:
            return False
        return (time.time() - entry["last_seen"]) <= self.timeout()

    def online_adapters(self) -> List[str]:
        return [m for m in self._adapters if self.online(m)]

    def actions(self, adapter: Optional[str]) -> List[dict]:
        """该适配器声明且在线时的动作清单；离线/未知 → 空（不调用动作）。

        **测试/兼容专用**：生产 `/api/talk` 走 `tool_capabilities()` 的条目级路由，
        不调用本方法。`adapter=None` 只在恰好一个在线适配器时兜底。
        """
        if adapter:
            return list(self._adapters[adapter]["actions"]) if self.online(adapter) else []
        online = self.online_adapters()
        if len(online) == 1:                     # 只有一个在线适配器 → 就是它
            return list(self._adapters[online[0]]["actions"])
        return []

    def tool_capabilities(self) -> List[dict]:
        """本回合可用的全部动作：所有在线、给了 execute_url 且声明了动作的适配器合并。

        命名规则（见 tools.action_tool_name）：
          · 只有一个适配器有可执行动作 → 工具名保持裸动作名（老行为，向后兼容）
          · 多个适配器有可执行动作 → 工具名 `adapter__action`，不同适配器的同名动作可共存
        每条 = 原动作声明 + `{name: 工具名, action: 原始动作名, adapter, execute_url}`：
        turn 按条目里的 execute_url / adapter 把调用路由回各自的适配器，发给适配器的 `action`
        仍是原始动作名（适配器不需要认识命名空间）。
        保留字动作（remember / recall / check_player_log）始终过滤；同适配器内同名动作
        取先声明的。返回顺序 = 注册表顺序（按适配器、按声明序），build_tool_definitions
        会再按工具名排序保证工具定义前缀稳定。
        """
        entries: List[dict] = []
        adapters = [m for m in self.online_adapters()
                if self._adapters[m].get("execute_url") and self._adapters[m].get("actions")]
        namespaced = len(adapters) > 1
        taken: set = set()
        for adapter in adapters:
            seen_bare: set = set()
            for action in self._adapters[adapter]["actions"]:
                bare = str((action or {}).get("name", "")).strip()
                if not bare or bare in tools.RESERVED_TOOLS or bare in seen_bare:
                    continue
                seen_bare.add(bare)
                tool_name = tools.action_tool_name(adapter, bare, namespaced, taken)
                taken.add(tool_name)
                entry = dict(action)
                entry.update({"name": tool_name, "action": bare, "adapter": adapter,
                              "execute_url": self._adapters[adapter]["execute_url"]})
                entries.append(entry)
        return entries

    def execute_url(self, adapter: Optional[str]) -> Optional[str]:
        """该适配器的执行接口地址（协议 §1）；离线 / 未知 / 没给 → None。

        没给执行接口 = 该适配器没有可执行的动作 —— 动作工具不进 LLM 的工具定义。
        **测试/兼容专用**：生产 `/api/talk` 走 `tool_capabilities()` 的条目级路由，
        不调用本方法。`adapter=None` 只在恰好一个在线适配器时兜底。
        """
        if adapter:
            entry = self._adapters.get(adapter)
            if entry is None or not self.online(adapter):
                return None
            return entry.get("execute_url")
        online = self.online_adapters()
        if len(online) == 1:                     # 只有一个在线适配器 → 就是它
            return self._adapters[online[0]].get("execute_url")
        return None

    def state(self) -> Dict[str, Any]:
        now = time.time()
        return {
            m: {
                "online": self.online(m),
                "actions": len(e["actions"]),
                "execute_url": e.get("execute_url"),
                "game": e.get("game"),
                "last_seen_s_ago": round(now - e["last_seen"], 1),
            }
            for m, e in self._adapters.items()
        }

    def dump(self) -> Dict[str, Dict[str, Any]]:
        """全部登记条目的只读视图（含完整动作清单）。

        控制台的能力清单页用这个（要展示每条动作的 desc/params）；
        /api/state 用 state()（只报数量，更紧凑）。控制台不直接访问 `_adapters`。
        """
        return {m: dict(e) for m, e in self._adapters.items()}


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


# 旧字段名（术语统一前）：出现即 400，不留别名、不设弃用期、不静默忽略。
LEGACY_ADAPTER_KEYS = ("mod",)


def _reject_legacy_adapter_key(body: Dict[str, Any], endpoint: str) -> None:
    """请求体里出现已移除的 `mod` 字段 → 400，提示改用 `adapter`。

    必须在「未知键忽略 + 告警」的宽容口径**之前**调用：旧字段不能被当成
    未知键静默忽略（那样老适配器会以为一切正常，实际请求语义已变）。
    """
    for key in LEGACY_ADAPTER_KEYS:
        if key in body:
            raise HTTPException(
                status_code=400,
                detail=(f"字段 {key} 已移除：请改用 adapter"
                        f"（{endpoint} 请求里写 \"adapter\": \"...\"；"
                        f"旧字段不留别名、不设弃用期）"))


def _parse_optional_game(body: Dict[str, Any]) -> Optional[str]:
    """报到请求的可选 `game`（哪个游戏）：只接收 / 记录 / 回显，不参与路由与隔离。

    不写或 `null` = 未提供；非 `null` 必须是字符串，空白串视为未提供；
    非 `null` 的错误类型 → 400。
    """
    raw = body.get("game")
    if raw is None:
        return None
    if not isinstance(raw, str):
        raise HTTPException(status_code=400, detail="字段 game 必须是字符串（不写表示未提供）")
    return raw.strip() or None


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
    """适配器契约端点：报到（capabilities）/ 对话（talk）/ 动作结果回报（action_result）。"""

    @app.post("/api/capabilities")
    async def capabilities(request: Request):
        body = await json_body(request)
        # 旧 `mod` 字段：出现即 400（必须先于「未知键忽略」口径）
        _reject_legacy_adapter_key(body, "/api/capabilities")
        # 未知键 → 忽略 + warning（x- 开头静默）；运行时宽容、开发期严格
        warnings: List[Dict[str, str]] = unknown_key_warnings(
            body, ("adapter", "game", "protocol_version", "execute_url", "actions"),
            hint="允许的字段：adapter / game / protocol_version / execute_url / actions")
        adapter = _require_text(body, "adapter")
        # game（哪个游戏）：可选；只接收 / 记录 / 回显，不参与任何路由或隔离逻辑
        game = _parse_optional_game(body)

        # 协议版本必填：解析不出主版本 / 主版本不兼容 → 直接 400（v1 草案期已收紧）
        raw_version = body.get("protocol_version")
        if "protocol_version" not in body or raw_version is None:
            raise HTTPException(
                status_code=400,
                detail=(f'字段 protocol_version 必填（当前大脑协议版本为 '
                        f'{protocol.PROTOCOL_VERSION}，例如 '
                        f'"protocol_version": "{protocol.PROTOCOL_VERSION}"）'))
        if not isinstance(raw_version, str):
            raise HTTPException(
                status_code=400,
                detail=(f"字段 protocol_version 必须是字符串（当前大脑协议版本为 "
                        f"{protocol.PROTOCOL_VERSION}）"))
        adapter_major = protocol.parse_major(raw_version)
        if adapter_major is None:
            raise HTTPException(
                status_code=400,
                detail=(f"字段 protocol_version 无法解析出主版本号（收到 "
                        f"{raw_version[:80]!r}）；当前大脑协议版本为 "
                        f"{protocol.PROTOCOL_VERSION}"))
        if adapter_major != protocol.PROTOCOL_MAJOR:
            raise HTTPException(
                status_code=400,
                detail=(f"适配器声明的协议主版本 {adapter_major} 与大脑的 "
                        f"{protocol.PROTOCOL_MAJOR} 不兼容（大脑协议版本为 "
                        f"{protocol.PROTOCOL_VERSION}）"))

        # execute_url：可选；null 视为未提供；非 null 必须是合法 http(s) URL
        execute_url: Optional[str] = None
        raw_url = body.get("execute_url")
        if raw_url is not None:
            if not isinstance(raw_url, str):
                raise HTTPException(
                    status_code=400,
                    detail="字段 execute_url 必须是 http(s) URL 字符串（或不写）")
            stripped = raw_url.strip()
            if not stripped:
                raise HTTPException(
                    status_code=400,
                    detail="字段 execute_url 必须是 http(s) URL 字符串（或不写）")
            parsed = urlparse(stripped)
            if parsed.scheme not in ("http", "https") or not parsed.netloc:
                raise HTTPException(status_code=400,
                                    detail="字段 execute_url 必须是 http(s) URL")
            execute_url = stripped

        actions = body.get("actions")
        if not isinstance(actions, list) or not actions:
            raise HTTPException(status_code=400, detail="字段 actions 必填且必须是非空数组")
        clean = []
        for i, action in enumerate(actions):
            if not isinstance(action, dict):
                raise HTTPException(status_code=400, detail=f"actions[{i}] 必须是对象")
            name = action.get("name")
            if not isinstance(name, str) or not name.strip():
                raise HTTPException(status_code=400, detail=f"actions[{i}].name 必填")
            action_name = name.strip()
            if "desc" in action:
                raise HTTPException(
                    status_code=400,
                    detail=(f'actions[{i}]（动作 "{action_name}"）使用了已移除的 desc 别名，'
                            f'请改用 description（例如 {{"name": "{action_name}", '
                            f'"description": "做什么"}}）'))
            # 未知字段 → 忽略 + warning（x- 开头静默）
            warnings.extend(unknown_key_warnings(
                action, ("name", "description", "params", "timeout_seconds"),
                prefix=f"actions[{i}]",
                hint="允许的字段：name / description / params / timeout_seconds"))
            desc = tools.action_desc(action)
            if not desc.strip():
                raise HTTPException(
                    status_code=400,
                    detail=(f'actions[{i}]（动作 "{action_name}"）缺少 description：'
                            f'必须提供非空字符串（例如 {{"name": "{action_name}", '
                            f'"description": "做什么"}}）'))
            timeout_problem = tools.timeout_seconds_error(action.get("timeout_seconds"))
            if timeout_problem:
                raise HTTPException(
                    status_code=400,
                    detail=(f'actions[{i}]（动作 "{action_name}"）的 {timeout_problem}'))
            params = action.get("params")
            if params is None:                 # 可选字段写 null → 视为未提供（无参数）
                params = {}
            if not isinstance(params, dict):
                raise HTTPException(
                    status_code=400,
                    detail=(f'actions[{i}]（动作 "{action_name}"）的 params 必须是对象'
                            f"（不写或写 {{}} 表示无参数）"))
            for key, spec in params.items():
                problem, spec_warnings = tools.check_param_spec(
                    spec, f"actions[{i}].params.{key}")
                warnings.extend(spec_warnings)
                if problem:
                    raise HTTPException(
                        status_code=400,
                        detail=(f'actions[{i}]（动作 "{action_name}"）的 '
                                f"params.{key}：{problem}"))
            entry = {"name": action_name, "description": desc.strip(), "params": params}
            if action.get("timeout_seconds") is not None:
                entry["timeout_seconds"] = action["timeout_seconds"]
            clean.append(entry)

        ctx.registry.declare(adapter, clean, execute_url=execute_url, game=game)
        log.info("capabilities_declared", adapter=adapter, game=game,
                 actions=len(clean),
                 execute_url=bool(execute_url), warnings=len(warnings))
        # game 原样回显（本次不参与任何路由或隔离逻辑）
        return {"ok": True, "adapter": adapter, "game": game,
                "actions": [a["name"] for a in clean],
                "protocol_version": protocol.PROTOCOL_VERSION,
                "warnings": warnings}

    @app.post("/api/talk")
    async def talk(request: Request):
        body = await json_body(request)
        # 旧 `mod` 字段：出现即 400（必须先于「未知键忽略」口径）
        _reject_legacy_adapter_key(body, "/api/talk")
        # 未知键 → 忽略 + warning：/api/talk 是 SSE，没有 JSON 响应体可带 warnings，
        # 所以只记结构化日志（不改协议；x- 开头静默）
        for w in unknown_key_warnings(
                body, ("npc_id", "message", "observation", "adapter", "save_id",
                       "channel", "voice"),
                hint="允许的字段：npc_id / message / observation / adapter / save_id / channel / voice"):
            log.warning("request_warning", endpoint="/api/talk",
                        code=w["code"], path=w["path"], message=w["message"])
        npc_id = _require_npc_id(_require_text(body, "npc_id"))
        message = _require_text(body, "message")
        # 可选字段写 null → 视为未提供（observation 为 null 时下游按空观测处理）
        observation = body.get("observation")
        # adapter：可选；不写 / null = 不带；非 null 必须是字符串；空白视为未带
        adapter = None
        raw_adapter = body.get("adapter")
        if raw_adapter is not None:
            if not isinstance(raw_adapter, str):
                raise HTTPException(status_code=400,
                                    detail="字段 adapter 必须是字符串（不写表示不带 adapter）")
            adapter = raw_adapter.strip() or None
            if adapter:
                ctx.registry.touch(adapter)

        persona = load_persona(ctx.persona_dir, npc_id)
        # save_id：可选；不写 / null 缺省 default；非 null 必须是合法字符串
        raw_save_id = body.get("save_id")
        if raw_save_id is None:
            save_id = events.DEFAULT_SAVE_ID
        else:
            if not isinstance(raw_save_id, str):
                raise HTTPException(status_code=400,
                                    detail="字段 save_id 必须是字符串（不写使用 default）")
            save_id = _parse_save_id(raw_save_id)
        # 对话通道：缺省 main；不写 / null = main；非 null 只能是 main 或 play
        raw_channel = body.get("channel")
        if raw_channel is None:
            channel = chatlog.CHANNEL_MAIN
        elif not isinstance(raw_channel, str) or raw_channel not in chatlog.CHANNELS:
            raise HTTPException(status_code=400,
                                detail=f"channel 只能是 {' / '.join(chatlog.CHANNELS)}")
        else:
            channel = raw_channel
        # voice：可选布尔；不写 / null = false；非 null 必须是布尔值（不做真值强转）
        raw_voice = body.get("voice")
        if raw_voice is None:
            wants_voice = False
        elif not isinstance(raw_voice, bool):
            raise HTTPException(status_code=400,
                                detail="字段 voice 必须是布尔值（true / false）")
        else:
            wants_voice = raw_voice
        # 动作要"能执行"才进 LLM 的工具定义：合并所有在线 + 给了执行接口的适配器。
        # 单适配器 → 裸动作名（兼容）；多适配器 → `adapter__action`，每条动作自带 execute_url / adapter
        # 由 turn 按条目路由（协议 §1/§3）。请求里的 adapter 只用于心跳与事件按 game 过滤。
        capabilities = ctx.registry.tool_capabilities()
        llm = ctx.llm_holder["client"]     # 页面换过脑就拿到新的
        timeout = ctx.registry.timeout()
        await ctx.expire_pending_actions()  # 每轮对话开始顺手清理过期待定动作（§4）

        return StreamingResponse(
            turn.stream_turn(llm=llm, npc_id=npc_id, message=message, persona=persona,
                             observation=observation, capabilities=capabilities,
                             execute_url=None, adapter=adapter, executor=ctx.executor,
                             lock=ctx.lock_for(npc_id), pending_actions=ctx.pending_actions,
                             wants_voice=wants_voice, save_id=save_id,
                             store_dir=ctx.store_dir, execute_timeout=execute_timeout,
                             summary_scheduler=ctx.summary_scheduler, channel=channel),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no",
                     "X-Adapter-Heartbeat-Timeout": str(timeout),
                     "X-Protocol-Version": protocol.PROTOCOL_VERSION},
        )

    @app.post("/api/action_result")
    async def action_result(request: Request):
        """长动作回报（协议 §3.4）：**只销账，不写记忆卡**（完整约定见 docs/spec/protocol.md）。

        回报只是把 pending 里那条销掉，让它离开近况层的「进行中 / 待确认」。
        1. `call_id` 必填（非空字符串）；命中登记 → 销账，`matched=true`
        2. 没命中（重复回报 / 未知 / 已被 TTL 清掉）→ 仍返回 200，`matched=false`
        """
        body = await json_body(request)
        # 旧 `mod` 字段：出现即 400（必须先于「未知键忽略」口径）
        _reject_legacy_adapter_key(body, "/api/action_result")
        npc_id = _require_npc_id(_require_text(body, "npc_id"))
        action = _require_text(body, "action")
        ok = body.get("ok")
        if not isinstance(ok, bool):
            raise HTTPException(status_code=400, detail="字段 ok 必填且必须是布尔值")
        raw_call_id = body.get("call_id")
        if not isinstance(raw_call_id, str) or not raw_call_id.strip():
            raise HTTPException(status_code=400,
                                detail="字段 call_id 必填且必须是非空字符串")
        call_id = raw_call_id.strip()

        adapter = body.get("adapter")
        adapter_value = adapter.strip() if isinstance(adapter, str) and adapter.strip() else None
        if adapter_value:
            # 捎带 adapter 也算一次心跳（协议 §1）：长动作执行完回报时，适配器不该被判离线。
            # 只刷新已报到过的适配器；不带 adapter 就不猜是哪一个。
            ctx.registry.touch(adapter_value)

        # 按 call_id 精确销账（call_id 首尾空白已在上方归一，见 docs/spec/protocol.md §3.4）。
        # npc_id / action 与登记条目不一致时仍按 call_id 销账（不丢真实执行结果），
        # 只告警（action_result_mismatch）并写日志。
        entry = ctx.pending_actions.resolve(call_id)
        matched = entry is not None
        warnings: List[Dict[str, str]] = []
        if matched:
            mismatched: List[str] = []
            if entry.get("npc_id") != npc_id:
                mismatched.append("npc_id")
                warnings.append(make_warning(
                    CODE_ACTION_RESULT_MISMATCH, "npc_id",
                    f"npc_id 与登记条目不一致（登记为 {entry.get('npc_id')!r}，"
                    f"回报为 {npc_id!r}）；仍按 call_id 销账"))
            if entry.get("action") != action:
                mismatched.append("action")
                warnings.append(make_warning(
                    CODE_ACTION_RESULT_MISMATCH, "action",
                    f"action 与登记条目不一致（登记为 {entry.get('action')!r}，"
                    f"回报为 {action!r}）；仍按 call_id 销账"))
            if mismatched:
                log.warning("action_result_mismatch", call_id=call_id, npc_id=npc_id,
                            action=action, registered_npc_id=entry.get("npc_id"),
                            registered_action=entry.get("action"), fields=mismatched)
        else:
            log.warning("action_result_unmatched", npc_id=npc_id, action=action,
                        call_id=call_id)

        await ctx.expire_pending_actions()  # 每个回报到达顺手清理过期待定动作（§4）
        log.info("action_result_received", npc_id=npc_id, action=action, ok=ok,
                 matched=matched, call_id=call_id, warnings=len(warnings))
        return {"ok": True, "npc_id": npc_id, "call_id": call_id, "matched": matched,
                "warnings": warnings}


def _routes_events(app: FastAPI, ctx: _GameCtx) -> None:
    """玩家行为库端点：POST /api/events（适配器写入，两个库共用）/ GET /api/events（调试）。"""

    @app.post("/api/events")
    async def post_events(request: Request):
        """适配器写入玩家行为事件（Sims 4 用 `"adapter": "sims4"`；数据格式见 docs/spec/protocol.md §4）。

        整批原子：任何一条非法 → 400（detail 指明 `events[i].字段`），整批不落库；
        数据库异常 → 整批回滚并回明确 5xx，不得假成功。`adapter` 可选，带上即刷新心跳。
        """
        body = await json_body(request)
        # 旧 `mod` 字段：出现即 400（必须先于「未知键忽略」口径）
        _reject_legacy_adapter_key(body, "/api/events")
        warnings: List[Dict[str, str]] = unknown_key_warnings(
            body, ("adapter", "save_id", "events"),
            hint="允许的字段：adapter / save_id / events")
        adapter = body.get("adapter")
        if adapter is not None and not isinstance(adapter, str):
            raise HTTPException(status_code=400, detail="字段 adapter 必须是字符串")
        adapter_value = adapter.strip() if isinstance(adapter, str) and adapter.strip() else None
        if adapter_value:
            ctx.registry.touch(adapter_value)     # 捎带心跳（只刷新已报到过的适配器）
        game = adapter_value or events.DEFAULT_GAME
        save_id = _parse_save_id(body.get("save_id"))
        try:
            normalized, event_warnings = events.validate_events(body.get("events"))
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        warnings.extend(event_warnings)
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
                 adapter=adapter_value, game=game, save_id=save_id, warnings=len(warnings))
        return {"ok": True, "accepted": accepted, "merged": merged,
                "warnings": warnings}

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
        return {"ok": True, "kind": kind, "events": rows, "warnings": []}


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
            "adapters": ctx.registry.state(),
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
    缺省走真实 HTTP（`turn._http_execute`）请求适配器的 execute_url。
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

    # ── 控制台（调试面，见 console_api.py，不属于适配器契约）──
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
