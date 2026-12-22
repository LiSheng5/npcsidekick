"""Mock 大脑 —— 不依赖 LLM 的最小协议对端，供适配器作者本地联调 / 自测。

实现适配器面的四个端点（行为与真实大脑同口径，但**不调用任何 LLM**）：
  POST /api/capabilities   报到：记录能力清单 / execute_url，按与真实大脑同一口径校验协议版本与动作声明（宽容项写进 warnings）
  POST /api/talk           对话：SSE 四类帧（delta / action / audio / done），台词固定
  POST /api/action_result  动作结果回报：按 call_id 接受并回 `{ok, npc_id, call_id, matched: false}`
  POST /api/events         玩家行为库写入：复用 events.validate_events 校验，整批原子
附带 GET /api/state（调试 / 就绪探测用）。

与真实大脑的**有意差异**（--help 里同样写明）：
  · /api/talk 对任意非空 npc_id 放行 —— 真实大脑缺角色卡回 400；mock 不复刻，
    免得自测工具被迫先造一张角色卡
  · audio 帧：真实大脑要装 edge-tts 且客户端 voice=true 才出帧；mock 用占位帧，
    是否输出由参数 --audio 控制
  · action 帧：mock 没有 LLM，若已报到过动作，固定把**第一个声明动作**记成一次
    已执行（done），方便客户端调 SSE 解析

命令行参数：
  --audio          在 /api/talk 的 SSE 里输出占位 audio 帧（默认不出）
  --call-execute   适配器报到时给了 execute_url → 后台对其发起**一次**样例执行请求
                   （payload 形状同 execute.request），把回应打到 stdout，供适配器作者调试

用法：
  python scripts/mock_brain.py --port 8765
  python scripts/mock_brain.py --port 8765 --audio --call-execute
"""
from __future__ import annotations

import argparse
import json
import sys
import threading
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlparse
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core import protocol                          # noqa: E402
from core.warnings import unknown_key_warnings     # noqa: E402

import events as events_mod                        # noqa: E402
import tools                                       # noqa: E402

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8765
DEFAULT_REPLY = "行啊，我这就去办。"
# 占位音频（base64，不是真音频；只用于让客户端跑通 audio 帧解析）
AUDIO_PLACEHOLDER = "bW9jay1icmFpbi1hdWRpbw=="
HEARTBEAT_TIMEOUT_S = 60.0


class MockBrainState:
    """一个 mock 大脑实例的内存状态。"""

    def __init__(self, audio: bool = False, call_execute: bool = False,
                 execute_timeout: float = 5.0, reply: str = DEFAULT_REPLY) -> None:
        self.audio = audio
        self.call_execute = call_execute
        self.execute_timeout = execute_timeout
        self.reply = reply
        self.lock = threading.Lock()
        self.adapter: Optional[str] = None
        self.actions: List[Dict[str, Any]] = []
        self.execute_url: Optional[str] = None
        self.execute_triggered = False
        self.execute_result: Optional[str] = None

    def first_action_name(self) -> Optional[str]:
        return str(self.actions[0]["name"]) if self.actions else None

    def trigger_execute_once(self, url: str, adapter: str, action: str) -> None:
        """后台对适配器的 execute_url 发一次样例执行请求并打印回应（只调一次）。"""
        payload = {"npc_id": "mock_npc", "action": action, "params": {},
                   "adapter": adapter, "call_id": uuid.uuid4().hex}
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        req = Request(url, data=data, method="POST",
                      headers={"Content-Type": "application/json"})
        try:
            with urlopen(req, timeout=self.execute_timeout) as res:
                raw = res.read().decode("utf-8", "replace")
                self.execute_result = raw
                print(f"[mock_brain] execute_url 已调用 → HTTP {res.status}: {raw[:300]}",
                      flush=True)
        except Exception as exc:                 # 调试工具：只打印，不影响大脑进程
            self.execute_result = f"error: {type(exc).__name__}: {exc}"
            print(f"[mock_brain] execute_url 调用失败 → {type(exc).__name__}: {exc}",
                  flush=True)


def _protocol_version_error(raw_version: Any) -> Optional[str]:
    """协议版本校验（与真实大脑 server.py 同口径）→ 错误文案；None = 通过。"""
    if raw_version is None:
        return (f'字段 protocol_version 必填（当前大脑协议版本为 '
                f'{protocol.PROTOCOL_VERSION}，例如 '
                f'"protocol_version": "{protocol.PROTOCOL_VERSION}"）')
    if not isinstance(raw_version, str):
        return (f'字段 protocol_version 必须是字符串（当前大脑协议版本为 '
                f'{protocol.PROTOCOL_VERSION}）')
    adapter_major = protocol.parse_major(raw_version)
    if adapter_major is None:
        return (f'字段 protocol_version 无法解析出主版本号（收到 '
                f'{raw_version[:80]!r}）；当前大脑协议版本为 '
                f'{protocol.PROTOCOL_VERSION}')
    if adapter_major != protocol.PROTOCOL_MAJOR:
        return (f'适配器声明的协议主版本 {adapter_major} 与大脑的 '
                f'{protocol.PROTOCOL_MAJOR} 不兼容（大脑协议版本为 '
                f'{protocol.PROTOCOL_VERSION}）')
    return None


def _legacy_adapter_key_error(body: Dict[str, Any], endpoint: str) -> Optional[str]:
    """旧 `mod` 字段已移除：出现即 400（与真实大脑同口径，不留别名）。"""
    if "mod" in body:
        return (f"字段 mod 已移除：请改用 adapter（{endpoint} 请求里写 "
                f'"adapter": "..."；旧字段不留别名、不设弃用期）')
    return None


def _validate_capabilities(body: Dict[str, Any]
                           ) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
    """报到请求的校验（与真实大脑同一口径的简化实现）→ (结果, 错误文案)。

    运行时宽容、开发期严格（同 server.py）：未知键忽略 + warning（x- 静默）、
    可选字段 null 视为未提供、约束写在不适用的类型上忽略 + warning。
    """
    legacy = _legacy_adapter_key_error(body, "/api/capabilities")
    if legacy:
        return None, legacy
    adapter = body.get("adapter")
    if not isinstance(adapter, str) or not adapter.strip():
        return None, "字段 adapter 必填且必须是非空字符串"
    adapter = adapter.strip()
    # game（哪个游戏）：可选；只接收 / 回显，不参与任何路由或隔离逻辑
    raw_game = body.get("game")
    if raw_game is not None and not isinstance(raw_game, str):
        return None, "字段 game 必须是字符串（不写表示未提供）"
    game = raw_game.strip() if isinstance(raw_game, str) and raw_game.strip() else None
    version_problem = _protocol_version_error(body.get("protocol_version"))
    if version_problem:
        return None, version_problem
    warnings = unknown_key_warnings(
        body, ("adapter", "game", "protocol_version", "execute_url", "actions"),
        hint="允许的字段：adapter / game / protocol_version / execute_url / actions")
    raw_url = body.get("execute_url")
    url: Optional[str] = None
    if raw_url is not None:
        if not isinstance(raw_url, str):
            return None, "字段 execute_url 必须是 http(s) URL 字符串（或不写）"
        stripped = raw_url.strip()
        if not stripped:
            return None, "字段 execute_url 必须是 http(s) URL 字符串（或不写）"
        parsed = urlparse(stripped)
        if parsed.scheme not in ("http", "https") or not parsed.netloc:
            return None, "字段 execute_url 必须是 http(s) URL"
        url = stripped
    actions = body.get("actions")
    if not isinstance(actions, list) or not actions:
        return None, "字段 actions 必填且必须是非空数组"
    clean: List[Dict[str, Any]] = []
    for i, action in enumerate(actions):
        if not isinstance(action, dict):
            return None, f"actions[{i}] 必须是对象"
        name = action.get("name")
        if not isinstance(name, str) or not name.strip():
            return None, f"actions[{i}].name 必填"
        action_name = name.strip()
        if "desc" in action:
            return None, (f'actions[{i}]（动作 "{action_name}"）使用了已移除的 desc 别名，'
                          f'请改用 description（例如 {{"name": "{action_name}", '
                          f'"description": "做什么"}}）')
        warnings.extend(unknown_key_warnings(
            action, ("name", "description", "params", "timeout_seconds"),
            prefix=f"actions[{i}]",
            hint="允许的字段：name / description / params / timeout_seconds"))
        desc = tools.action_desc(action)
        if not desc.strip():
            return None, (f'actions[{i}]（动作 "{action_name}"）缺少 description：'
                          f'必须提供非空字符串（例如 {{"name": "{action_name}", '
                          f'"description": "做什么"}}）')
        timeout_problem = tools.timeout_seconds_error(action.get("timeout_seconds"))
        if timeout_problem:
            return None, f'actions[{i}]（动作 "{action_name}"）的 {timeout_problem}'
        params = action.get("params")
        if params is None:
            params = {}
        if not isinstance(params, dict):
            return None, (f'actions[{i}]（动作 "{action_name}"）的 params 必须是对象'
                          f"（不写或写 {{}} 表示无参数）")
        for key, spec in params.items():
            problem, spec_warnings = tools.check_param_spec(
                spec, f"actions[{i}].params.{key}")
            warnings.extend(spec_warnings)
            if problem:
                return None, (f'actions[{i}]（动作 "{action_name}"）的 '
                              f"params.{key}：{problem}")
        entry = {"name": action_name, "description": desc.strip(), "params": params}
        if action.get("timeout_seconds") is not None:
            entry["timeout_seconds"] = action["timeout_seconds"]
        clean.append(entry)
    return {
        "ok": True, "adapter": adapter, "game": game,
        "actions": [a["name"] for a in clean],
        "protocol_version": protocol.PROTOCOL_VERSION, "warnings": warnings,
    }, None


class _Handler(BaseHTTPRequestHandler):
    server_version = "MockBrain/1.0"

    @property
    def state(self) -> MockBrainState:
        return self.server.brain_state          # type: ignore[attr-defined]

    def log_message(self, format: str, *args: Any) -> None:   # noqa: A002 - 静默默认访问日志
        pass

    # ── 基础收发 ──────────────────────────────────────────

    def _send_json(self, status: int, data: Any) -> None:
        body = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _bad(self, detail: str) -> None:
        self._send_json(400, {"detail": detail})

    def _read_json(self) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = 0
        raw = self.rfile.read(max(0, length)) if length else b""
        try:
            data = json.loads(raw.decode("utf-8"))
        except Exception:
            return None, "请求体不是合法 JSON"
        if not isinstance(data, dict):
            return None, "请求体必须是 JSON 对象"
        return data, None

    def _sse_frame(self, data: Dict[str, Any]) -> None:
        self.wfile.write(b"data: " + json.dumps(data, ensure_ascii=False).encode("utf-8")
                         + b"\n\n")
        self.wfile.flush()

    # ── 路由 ──────────────────────────────────────────────

    def do_GET(self) -> None:                  # noqa: N802 - BaseHTTPRequestHandler 约定
        path = urlparse(self.path).path
        if path == "/api/state":
            adapters: Dict[str, Any] = {}
            if self.state.adapter:
                adapters[self.state.adapter] = {
                    "online": True,
                    "actions": len(self.state.actions),
                    "execute_url": self.state.execute_url,
                }
            self._send_json(200, {"ok": True, "mock": True, "adapters": adapters,
                                  "protocol_version": protocol.PROTOCOL_VERSION})
            return
        self._send_json(404, {"detail": f"mock 大脑未实现 GET {path}"})

    def do_POST(self) -> None:                 # noqa: N802
        path = urlparse(self.path).path
        routes = {
            "/api/capabilities": self._capabilities,
            "/api/talk": self._talk,
            "/api/action_result": self._action_result,
            "/api/events": self._events,
        }
        handler = routes.get(path)
        if handler is None:
            self._send_json(404, {"detail": f"mock 大脑未实现 POST {path}"})
            return
        handler()

    # ── 端点实现 ──────────────────────────────────────────

    def _capabilities(self) -> None:
        body, err = self._read_json()
        if err:
            return self._bad(err)
        result, problem = _validate_capabilities(body or {})
        if problem:
            return self._bad(problem)
        state = self.state
        adapter = result["adapter"]
        raw_url = (body or {}).get("execute_url")
        url = raw_url.strip() if isinstance(raw_url, str) else None
        actions = [dict(a) for a in ((body or {}).get("actions") or [])]
        # 存档 / 同步状态（存进 state 供 talk 的 action 帧与 --call-execute 用）
        with state.lock:
            state.adapter = adapter
            state.actions = actions
            state.execute_url = url
            trigger = bool(state.call_execute and state.execute_triggered is False
                           and url and actions)
            if trigger:
                state.execute_triggered = True
        self._send_json(200, result)
        if trigger and url:
            # 回复已写出，再在后台触发一次执行调用（不阻塞报到响应）
            threading.Thread(target=state.trigger_execute_once,
                             args=(url, adapter, str(actions[0].get("name", "ping"))),
                             daemon=True).start()

    def _talk(self) -> None:
        body, err = self._read_json()
        if err:
            return self._bad(err)
        data = body or {}
        legacy = _legacy_adapter_key_error(data, "/api/talk")
        if legacy:
            return self._bad(legacy)
        npc_id = data.get("npc_id")
        if not isinstance(npc_id, str) or not npc_id.strip():
            return self._bad("字段 npc_id 必填且必须是非空字符串")
        message = data.get("message")
        if not isinstance(message, str) or not message.strip():
            return self._bad("字段 message 必填且必须是非空字符串")
        # 未知键与真实大脑同口径：忽略；/api/talk 是 SSE 没有 JSON 响应体，告警只打到 stderr
        for w in unknown_key_warnings(
                data, ("npc_id", "message", "observation", "adapter", "save_id",
                       "channel", "voice"),
                hint="允许的字段：npc_id / message / observation / adapter / save_id / channel / voice"):
            print(f"[mock_brain] request_warning endpoint=/api/talk code={w['code']} "
                  f"path={w['path']} message={w['message']}", file=sys.stderr, flush=True)
        # 可选字段与真实大脑同口径：不写 / null 用默认；非 null 必须是标准类型
        if data.get("adapter") is not None and not isinstance(data["adapter"], str):
            return self._bad("字段 adapter 必须是字符串（不写表示不带 adapter）")
        if data.get("save_id") is not None:
            save_id = data["save_id"]
            if not isinstance(save_id, str) or not events_mod.valid_save_id(save_id.strip()):
                return self._bad("字段 save_id 必须是合法字符串（不写使用 default）")
        if data.get("channel") is not None:
            channel = data["channel"]
            if not isinstance(channel, str) or channel not in ("main", "play"):
                return self._bad("channel 只能是 main / play")
        if data.get("voice") is not None and not isinstance(data["voice"], bool):
            return self._bad("字段 voice 必须是布尔值（true / false）")

        state = self.state
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("X-Accel-Buffering", "no")
        self.send_header("X-Adapter-Heartbeat-Timeout", str(HEARTBEAT_TIMEOUT_S))
        self.send_header("X-Protocol-Version", protocol.PROTOCOL_VERSION)
        self.end_headers()

        # 台词通道：固定台词拆成两段 delta（模拟逐字输出）
        reply = state.reply
        cut = max(1, len(reply) // 2)
        for piece in (reply[:cut], reply[cut:]):
            if piece:
                self._sse_frame({"type": "delta", "text": piece})

        # 结构化通道：已报到过动作 → 固定把第一个动作记为一次已执行（done）
        with state.lock:
            first = state.first_action_name()
            adapter = state.adapter
        if first:
            self._sse_frame({"type": "action", "action": {
                "name": first, "action": first, "params": {}, "ok": True,
                "status": "done", "call_id": uuid.uuid4().hex, "adapter": adapter,
            }})

        # 语音通道：仅 --audio 时输出占位帧（真实大脑要 edge-tts + voice=true）
        if state.audio:
            self._sse_frame({"type": "audio", "audio": AUDIO_PLACEHOLDER,
                             "voice": "mock-voice"})

        self._sse_frame({"type": "done"})

    def _action_result(self) -> None:
        body, err = self._read_json()
        if err:
            return self._bad(err)
        data = body or {}
        legacy = _legacy_adapter_key_error(data, "/api/action_result")
        if legacy:
            return self._bad(legacy)
        npc_id = data.get("npc_id")
        if not isinstance(npc_id, str) or not npc_id.strip():
            return self._bad("字段 npc_id 必填且必须是非空字符串")
        action = data.get("action")
        if not isinstance(action, str) or not action.strip():
            return self._bad("字段 action 必填且必须是非空字符串")
        if not isinstance(data.get("ok"), bool):
            return self._bad("字段 ok 必填且必须是布尔值")
        call_id = data.get("call_id")
        if not isinstance(call_id, str) or not call_id.strip():
            return self._bad("字段 call_id 必填且必须是非空字符串")
        # mock 不维护待定动作表：一律 matched=false（真实大脑按 call_id 销账，口径同形）
        self._send_json(200, {"ok": True, "npc_id": npc_id.strip(),
                              "call_id": call_id.strip(), "matched": False,
                              "warnings": []})

    def _events(self) -> None:
        body, err = self._read_json()
        if err:
            return self._bad(err)
        data = body or {}
        legacy = _legacy_adapter_key_error(data, "/api/events")
        if legacy:
            return self._bad(legacy)
        warnings = unknown_key_warnings(
            data, ("adapter", "save_id", "events"),
            hint="允许的字段：adapter / save_id / events")
        adapter = data.get("adapter")
        if adapter is not None and not isinstance(adapter, str):
            return self._bad("字段 adapter 必须是字符串")
        save_id = data.get("save_id")
        if save_id is not None and not isinstance(save_id, str):
            return self._bad("字段 save_id 必须是字符串")
        try:
            normalized, event_warnings = events_mod.validate_events(data.get("events"))
        except ValueError as exc:
            return self._bad(str(exc))
        warnings.extend(event_warnings)
        self._send_json(200, {"ok": True, "accepted": len(normalized), "merged": 0,
                              "warnings": warnings})


def make_server(host: str = DEFAULT_HOST, port: int = DEFAULT_PORT, *,
                audio: bool = False, call_execute: bool = False,
                execute_timeout: float = 5.0, reply: str = DEFAULT_REPLY) -> ThreadingHTTPServer:
    """构造（未启动的）mock 大脑 HTTP 服务；port=0 → 由系统分配端口。"""
    httpd = ThreadingHTTPServer((host, port), _Handler)
    httpd.daemon_threads = True
    httpd.brain_state = MockBrainState(audio=audio, call_execute=call_execute,
                                       execute_timeout=execute_timeout,
                                       reply=reply)      # type: ignore[attr-defined]
    return httpd


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Mock 大脑：不依赖 LLM 的最小协议对端（实现 capabilities / talk / "
                    "action_result / events 四个适配器面端点，台词固定）",
        epilog=(
            "与真实大脑的有意差异：\n"
            "  · /api/talk 对任意非空 npc_id 放行（真实大脑缺角色卡回 400；mock 不复刻，"
            "免得自测前先造卡）\n"
            "  · audio 帧输出占位数据，是否出现在 SSE 里由 --audio 控制"
            "（真实大脑需 edge-tts 且 voice=true）\n"
            "  · action 帧：已报到过动作时固定把第一个动作记为一次 done（mock 无 LLM）\n"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--host", default=DEFAULT_HOST, help=f"监听地址（默认 {DEFAULT_HOST}）")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT,
                        help=f"监听端口（默认 {DEFAULT_PORT}；0 = 系统分配）")
    parser.add_argument("--audio", action="store_true",
                        help="在 /api/talk 的 SSE 里输出占位 audio 帧（默认不出）")
    parser.add_argument("--call-execute", action="store_true",
                        help="适配器报到时给了 execute_url → 后台对其发起一次样例执行请求并打印回应")
    parser.add_argument("--execute-timeout", type=float, default=5.0,
                        help="--call-execute 调用的等待上限（秒，默认 5）")
    parser.add_argument("--reply", default=DEFAULT_REPLY, help="固定台词（默认「行啊，我这就去办。」）")
    args = parser.parse_args(argv)

    httpd = make_server(args.host, args.port, audio=args.audio,
                        call_execute=args.call_execute,
                        execute_timeout=args.execute_timeout, reply=args.reply)
    host, port = httpd.server_address[0], httpd.server_address[1]
    print(f"mock_brain listening on http://{host}:{port}  "
          f"(audio={'on' if args.audio else 'off'}, call_execute={'on' if args.call_execute else 'off'})",
          flush=True)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\nmock_brain 已停止", flush=True)
    finally:
        httpd.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
