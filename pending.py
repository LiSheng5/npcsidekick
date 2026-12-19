"""待定动作登记 —— 结果还没定的动作按 `call_id` 存一张关联表。

同步做完的动作（`status: "done"` / 失败）结果已作为工具消息回到上下文，**不写卡**、不经过这里；本模块只管"还没定论"的：
  · mod 回 `status: "running"`（协议 §3）→ 登记，等 §4 的 `/api/action_result` 回报
  · 同步等待超时（不知道 mod 到底做没做）→ 登记，等回报；TTL 到点还没回报就只告警并移除登记（不写记忆卡）

关联规则（协议 §4）：
  · 回报带 `call_id` → 精确取出（同一 NPC 同名动作并发也不会串）
  · 旧 mod 不带 `call_id` → 按 `(npc_id, action)` 取**最早**一条（FIFO），旧 mod 的回报不能丢

存活上限用 `NPC_PENDING_TTL`（秒，默认 120，现读可热切）。纯内存、无锁：
只在事件循环里同步改，方法内不留 `await`（同一实例挂在 `app.state.pending`）。
"""
from __future__ import annotations

import json
import time
from collections import OrderedDict
from typing import Any, Dict, List, Optional
from uuid import uuid4

from core.config_flags import env_num
from core.logging_config import log

# 待定动作存活上限（秒）：超过 = 只告警并移除登记（不下"没做成"的结论、不写记忆卡；
# 清理是顺手做，不开后台任务）
DEFAULT_PENDING_TTL = 120.0
_ENV_PENDING_TTL = "NPC_PENDING_TTL"


def pending_ttl() -> float:
    """待定动作存活上限（现读，可热切）：NPC_PENDING_TTL 秒，默认 120。"""
    return max(0.0, env_num(_ENV_PENDING_TTL, DEFAULT_PENDING_TTL))


def new_call_id() -> str:
    """大脑生成的动作关联 id（`uuid4().hex`）。

    **不复用** LLM 的 tool_call id —— 那个由模型侧生成，不保证唯一（跨轮重复、缺失都可能）。
    """
    return uuid4().hex


def _norm_params(params: Any) -> str:
    """参数的规范化 JSON 文本（键排序、紧凑分隔）—— 只用来比较"参数是否相同"。"""
    data = params if isinstance(params, dict) else {}
    return json.dumps(data, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


class PendingActions:
    """`call_id -> {call_id, npc_id, action, params, mod, state, created_at}`，插入序即 FIFO 序。

    `state`：`running`（mod 已受理、还在做）/ `unknown`（同步等待超时、
    没收到回应，不确定做没做成）—— 近况层据此把两类**分开写**（「进行中」/「待确认」）。
    """

    def __init__(self, ttl: Optional[float] = None) -> None:
        self._items: "OrderedDict[str, Dict[str, Any]]" = OrderedDict()
        self._ttl = ttl        # None = 每次现读环境变量（可热切）

    def ttl(self) -> float:
        """本实例的 TTL（秒）：构造时给了就用给的，否则现读环境变量。"""
        return pending_ttl() if self._ttl is None else self._ttl

    def __len__(self) -> int:
        return len(self._items)

    def register(self, call_id: str, npc_id: str, action: str,
                 params: Optional[Dict[str, Any]] = None,
                 mod: Optional[str] = None,
                 state: str = "unknown") -> Dict[str, Any]:
        """登记一条待定动作。同 id 重复登记 = 覆盖。

        `state` = `running`（mod 回了「还在做」）或 `unknown`（同步等待超时）。
        """
        info: Dict[str, Any] = {
            "call_id": call_id, "npc_id": npc_id, "action": action,
            "params": dict(params) if isinstance(params, dict) else {},
            "mod": mod, "state": state, "created_at": time.time(),
        }
        self._items[call_id] = info
        log.info("pending_registered", call_id=call_id, npc_id=npc_id, action=action,
                 state=state, pending=len(self._items))
        return info

    def alive(self, npc_id: Optional[str] = None,
              now: Optional[float] = None) -> List[Dict[str, Any]]:
        """未过期的待定动作（按登记序），可按 npc_id 过滤 —— 近况层读这个。

        过期条目在这里就被过滤（调用方没跑 `expire()` 也不会混进返回值，
        直接调 `stream_turn` 的路径同样安全）；把过期项移除登记的清理职责仍在 `expire()`。
        """
        moment = time.time() if now is None else now
        ttl = self.ttl()
        return [info for info in self._items.values()
                if (npc_id is None or info["npc_id"] == npc_id)
                and moment - float(info.get("created_at", moment)) <= ttl]

    def find_in_flight(self, npc_id: str, action: str,
                       params: Optional[Dict[str, Any]] = None,
                       mod: Optional[str] = None) -> Optional[Dict[str, Any]]:
        """同 NPC 下「动作名 + 参数都相同」的在途条目（`running` / `unknown` 都算），没有 → None。

        重复动作保护：LLM 自己重发同一动作会生成**新的** `call_id`，
        `call_id` 幂等拦不住，只能按名 + 参（规范化 JSON 比较）识别。只读，不移除。
        给了 `mod` 就只匹配同一 mod 的条目 —— 多 mod 同名动作（如都有 cook）互不误判。
        """
        target = _norm_params(params)
        for info in self.alive(npc_id):
            if mod is not None and info.get("mod") != mod:
                continue
            if info["action"] == action and _norm_params(info.get("params")) == target:
                return info
        return None

    def resolve(self, call_id: str) -> Optional[Dict[str, Any]]:
        """按 `call_id` 精确取出并移除（取不到 = 重复回报 / 已过期 / 未知）。"""
        return self._items.pop(call_id, None)

    def resolve_legacy(self, npc_id: str, action: str,
                       mod: Optional[str] = None) -> Optional[Dict[str, Any]]:
        """旧 mod（回报不带 `call_id`）：按 `(npc_id, action)` 取最早一条并移除（FIFO）。

        给了 `mod` 就只在同一 mod 的登记里取（多 mod 同名动作不串账）；不给按老口径。
        """
        for call_id, info in self._items.items():
            if (info["npc_id"] == npc_id and info["action"] == action
                    and (mod is None or info.get("mod") == mod)):
                del self._items[call_id]
                return info
        return None

    def expire(self, now: Optional[float] = None) -> List[Dict[str, Any]]:
        """取出并移除超过 TTL 的条目（按登记序返回）；调用方只记告警，不写记忆卡。"""
        moment = time.time() if now is None else now
        ttl = self.ttl()
        expired = [info for info in self._items.values()
                   if moment - float(info.get("created_at", moment)) > ttl]
        for info in expired:
            self._items.pop(info["call_id"], None)
        return expired
