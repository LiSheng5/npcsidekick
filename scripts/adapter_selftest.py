"""适配器自测工具 —— 给适配器作者跑的一致性检查（标准库 + 现有依赖，零第三方 SDK）。

四步检查（每步对应规范条目，见输出里的「规范：」行）：
  (a) 能力协商：向大脑报到（POST /api/capabilities），校验响应形态
      （含 protocol_version / warnings）
  (b) 动作执行：向适配器的 execute_url 发一个样例执行请求（execute.request 形状：
      {npc_id, action, params, adapter, call_id}），校验回应只含合法 status
      （done / running / failed）并检查超时行为（超时 → 失败：真实大脑会判 unknown）；
      ok:false 判失败并输出 note；status 不是规范小写（如 "DONE" / " done "）判警告
  (c) 事件写入：构造一批合法 events 与一批非法 events 调 POST /api/events
      （合法 → 200 + accepted 一致；非法 → 400 整批拒绝）
  (d) 输出通过 / 警告 / 失败清单与对应规范条目（docs/spec/protocol.md 的小节号）

宽容口径（运行时宽容、开发期严格）：任何响应里的非空 warnings 默认视为失败，
加 --allow-warnings 可放行（warnings 形态本身仍会校验）。

退出码：全部检查通过（无警告、无失败）为 0；出现任何警告或失败为 1。

用法：
  python scripts/adapter_selftest.py --brain http://127.0.0.1:8000
  python scripts/adapter_selftest.py --brain http://127.0.0.1:8765 \\
      --adapter sims4 --action cook --execute-url http://127.0.0.1:8766/execute

  · 不给 --execute-url 时，自测工具会起一个**内置示例执行端**（loopback 临时端口，
    只回 {ok, status: done, note}），用于验证流程 / 对 mock_brain 或真实大脑跑通。
    测自己的适配器请传 --execute-url。
  · 对真实大脑跑会写入两条 save_id=selftest、adapter=自测名 的示例事件。
"""
from __future__ import annotations

import argparse
import json
import socket
import sys
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, List, Optional
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core import protocol                          # noqa: E402

# 规范条目引用（docs/spec/protocol.md 的小节号 / 对应 schema）
SPEC_CAPS = "docs/spec/protocol.md §2.1 能力协商（schema：spec/schemas/capabilities.request.json）"
SPEC_EXEC = "docs/spec/protocol.md §3.1 动作执行（schema：spec/schemas/execute.request.json / execute.response.json）"
SPEC_EVENTS = "docs/spec/protocol.md §4.1 玩家行为库写入（schema：spec/schemas/events.request.json）"

LEGAL_EXEC_STATUS = ("done", "running", "failed")


# ── HTTP（标准库；不抛异常，返回统一结果字典）─────────────────

def _post_json(url: str, payload: Dict[str, Any], timeout: float) -> Dict[str, Any]:
    started = time.perf_counter()
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = Request(url, data=data, method="POST",
                  headers={"Content-Type": "application/json"})
    status: Optional[int] = None
    raw = ""
    error: Optional[str] = None
    timed_out = False
    try:
        with urlopen(req, timeout=timeout) as res:
            status = res.status
            raw = res.read().decode("utf-8", "replace")
    except HTTPError as exc:
        status = exc.code
        try:
            raw = exc.read().decode("utf-8", "replace")
        except Exception:
            raw = ""
    except URLError as exc:
        if isinstance(exc.reason, (TimeoutError, socket.timeout)):
            timed_out, error = True, f"超时（>{timeout:g}s 未回应）"
        else:
            error = f"连接失败: {exc.reason}"
    except (TimeoutError, socket.timeout):
        timed_out, error = True, f"超时（>{timeout:g}s 未回应）"
    except Exception as exc:                       # 把底层异常收成一行说明，不裸抛
        error = f"{type(exc).__name__}: {exc}"
    parsed: Optional[Dict[str, Any]] = None
    if raw:
        try:
            value = json.loads(raw)
            if isinstance(value, dict):
                parsed = value
        except Exception:
            pass
    return {"status": status, "json": parsed, "raw": raw, "error": error,
            "timeout": timed_out, "elapsed": time.perf_counter() - started}


# ── 内置示例执行端（没给 --execute-url 时用）───────────────────

class _StubAdapterHandler(BaseHTTPRequestHandler):
    reply = {"ok": True, "status": "done", "note": "内置示例执行端：已收到执行请求"}

    def do_POST(self) -> None:                      # noqa: N802
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = 0
        if length:
            self.rfile.read(length)
        body = json.dumps(self.reply, ensure_ascii=False).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args: Any) -> None:   # noqa: A002
        pass


class _StubAdapter:
    """线程内的内置示例执行端（端口 0 → 系统分配）。"""

    def __enter__(self) -> str:
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), _StubAdapterHandler)
        self.httpd.daemon_threads = True
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()
        return f"http://127.0.0.1:{self.httpd.server_address[1]}/execute"

    def __exit__(self, *exc: Any) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(timeout=5)


# ── 检查项 ────────────────────────────────────────────────

def _check(cid: str, title: str, spec: str, ok: bool, detail: str = "",
           status: Optional[str] = None) -> Dict[str, Any]:
    state = status if status is not None else ("pass" if ok else "fail")
    return {"id": cid, "title": title, "spec": spec, "status": state,
            "detail": detail}


def _warnings_brief(warnings: List[Any]) -> str:
    parts: List[str] = []
    for w in warnings[:3]:
        if isinstance(w, dict):
            code = w.get("code", "?")
            path = w.get("path", "?")
            parts.append(f"{code}@{path}")
        else:
            parts.append(str(w))
    more = f" 等 {len(warnings)} 条" if len(warnings) > 3 else ""
    return "、".join(parts) + more


def _warnings_gate(data: Any, allow_warnings: bool) -> Optional[str]:
    """响应里的非空 warnings：默认视为失败；allow_warnings=True 时放行。"""
    if allow_warnings or not isinstance(data, dict):
        return None
    warnings = data.get("warnings")
    if not isinstance(warnings, list) or not warnings:
        return None
    return (f"响应带 {len(warnings)} 条 warnings（默认视为失败；"
            f"--allow-warnings 可放行）：{_warnings_brief(warnings)}")


def _execute_ok_false_detail(data: Dict[str, Any]) -> str:
    """ok:false 的失败说明（带 note，避免「执行桥没起」仍判通过）。"""
    note = data.get("note")
    if isinstance(note, str) and note.strip():
        note_text = note.strip()
    elif note is not None:
        note_text = repr(note)
    else:
        note_text = "（note 为空）"
    return f"ok=false（执行失败）：{note_text}"


def _run_capabilities(brain: str, adapter: str, action: str, execute_url: str,
                      protocol_version: Any, timeout: float,
                      allow_warnings: bool = False) -> List[Dict[str, Any]]:
    """(a) 向大脑报到并校验响应。"""
    payload: Dict[str, Any] = {
        "adapter": adapter,
        "game": adapter,
        "execute_url": execute_url,
        "protocol_version": protocol_version,
        "actions": [{"name": action, "description": "adapter_selftest 示例动作", "params": {}}],
    }
    res = _post_json(brain + "/api/capabilities", payload, timeout)
    data = res["json"] or {}
    problems: List[str] = []
    if res["error"]:
        problems.append(res["error"])
    elif res["status"] != 200:
        problems.append(f"HTTP {res['status']}：{res['raw'][:160]}")
    else:
        if data.get("ok") is not True:
            problems.append(f"ok != true（{data.get('ok')!r}）")
        if data.get("adapter") != adapter:
            problems.append(f"adapter 回显不符（{data.get('adapter')!r}）")
        if data.get("game") != adapter:
            problems.append(f"game 回显不符（{data.get('game')!r}）")
        if data.get("actions") != [action]:
            problems.append(f"actions 回显不符（{data.get('actions')!r}）")
    checks = [_check(
        "a1", "能力协商：报到回 200 且 ok / adapter / game / actions 回显一致", SPEC_CAPS,
        not problems, "；".join(problems) if problems else "ok",
    )]

    # a2：响应字段形状（protocol_version / warnings）
    problems = []
    if not data:
        problems.append("响应不是 JSON 对象")
    else:
        pv = data.get("protocol_version")
        if not isinstance(pv, str) or not pv.strip():
            problems.append("缺少 protocol_version（应为非空字符串）")
        warnings = data.get("warnings")
        if not isinstance(warnings, list):
            problems.append("缺少 warnings（应为数组）")
        else:
            for i, w in enumerate(warnings):
                if (not isinstance(w, dict) or not isinstance(w.get("code"), str)
                        or not w.get("code", "").strip()
                        or not isinstance(w.get("path"), str)
                        or not isinstance(w.get("message"), str)):
                    problems.append(f"warnings[{i}] 应为 {{code, path, message}}（三个字段均为字符串）")
        gate = _warnings_gate(data, allow_warnings)
        if gate:
            problems.append(gate)
    checks.append(_check(
        "a2", "能力协商：响应含 protocol_version / warnings（{code, path, message}）",
        SPEC_CAPS, not problems, "；".join(problems) if problems else "ok",
    ))

    # a3：旧 `mod` 字段必须 400（不留别名、不静默忽略）
    legacy = _post_json(brain + "/api/capabilities",
                        {**payload, "adapter": adapter, "mod": adapter}, timeout)
    problems = []
    if legacy["error"]:
        problems.append(legacy["error"])
    elif legacy["status"] != 400:
        problems.append(f"旧 mod 字段应被拒绝（期望 400，实得 {legacy['status']}）")
    checks.append(_check(
        "a3", "能力协商：请求带旧 mod 字段 → 400（提示改用 adapter）",
        SPEC_CAPS, not problems, "；".join(problems) if problems else "ok",
    ))
    return checks


def _run_execute(execute_url: str, adapter: str, action: str, npc_id: str,
                 timeout: float, allow_warnings: bool = False) -> List[Dict[str, Any]]:
    """(b) 向适配器的 execute_url 发样例执行请求，校验回应与超时行为。"""
    payload = {"npc_id": npc_id, "action": action, "params": {}, "adapter": adapter,
               "call_id": uuid.uuid4().hex}
    res = _post_json(execute_url, payload, timeout)
    data = res["json"]

    if res["timeout"]:
        first_detail = (f"执行接口在 {timeout:g}s 内未回应 —— 真实大脑会判 unknown 并登记待定；"
                        "适配器应尽快回 status=running，别让请求超时")
    elif res["error"]:
        first_detail = res["error"]
    elif res["status"] != 200:
        first_detail = f"HTTP {res['status']}：{res['raw'][:160]}"
    elif not isinstance(data, dict):
        first_detail = "回应不是 JSON 对象"
    elif "ok" in data and not isinstance(data.get("ok"), bool):
        first_detail = f"ok 应为布尔（收到 {data.get('ok')!r}）"
    elif data.get("ok") is False:
        first_detail = _execute_ok_false_detail(data)
    else:
        first_detail = ""
    checks = [_check(
        "b1", "动作执行：execute_url 在超时内回 200、JSON 对象且 ok 不为 false",
        SPEC_EXEC, not first_detail,
        first_detail or f"耗时 {res['elapsed'] * 1000:.0f}ms（超时上限 {timeout:g}s）",
    )]

    problems: List[str] = []
    warnings: List[str] = []
    if res["timeout"] or res["error"] or res["status"] != 200 or not isinstance(data, dict):
        problems.append("执行请求没有拿到可校验的 JSON 回应")
    else:
        if data.get("ok") is False:
            problems.append(_execute_ok_false_detail(data))
        if "status" in data:
            status = data.get("status")
            if not isinstance(status, str):
                problems.append(f"status={status!r} 应为字符串（{list(LEGAL_EXEC_STATUS)}）")
            elif status.strip().lower() not in LEGAL_EXEC_STATUS:
                problems.append(f"status={status!r} 不在合法取值 {list(LEGAL_EXEC_STATUS)}")
            elif status not in LEGAL_EXEC_STATUS:
                # 大脑容忍大小写 / 空白（按规范小写处理），但开发期应写规范小写
                warnings.append(
                    f"status={status!r} 不是规范小写（应写 {status.strip().lower()!r}；"
                    "大脑容忍，但 execute.response.json 的 enum 保持小写）")
        gate = _warnings_gate(data, allow_warnings)
        if gate:
            problems.append(gate)
        # 缺 status → 大脑按 done 处理，合法
    detail = "；".join(problems + warnings)
    state = "fail" if problems else ("warn" if warnings else "pass")
    checks.append(_check(
        "b2", "动作执行：回应 status 规范小写且合法（done / running / failed；缺省按 done）",
        SPEC_EXEC, not problems, detail or "ok", status=state,
    ))
    return checks


def _run_events(brain: str, adapter: str, npc_id: str, timeout: float,
                allow_warnings: bool = False) -> List[Dict[str, Any]]:
    """(c) 构造合法 / 非法 events 批次，校验大脑的接收与拒绝行为。"""
    valid = {
        "adapter": adapter,
        "save_id": "selftest",
        "events": [
            {"kind": "to_npc", "npc_id": npc_id, "type": "selftest", "label": "自测",
             "summary": "adapter_selftest 示例：玩家触发了自测事件", "severity": 1,
             "detail": {"source": "adapter_selftest"}},
            {"kind": "by_player", "type": "selftest_act", "label": "自测",
             "summary": "adapter_selftest 示例：一般行为事件", "visibility": "public",
             "witnesses": [npc_id]},
        ],
    }
    res = _post_json(brain + "/api/events", valid, timeout)
    data = res["json"] or {}
    problems: List[str] = []
    if res["error"]:
        problems.append(res["error"])
    elif res["status"] != 200:
        problems.append(f"HTTP {res['status']}：{res['raw'][:160]}")
    else:
        if data.get("ok") is not True:
            problems.append(f"ok != true（{data.get('ok')!r}）")
        if data.get("accepted") != 2:
            problems.append(f"accepted 应为 2（收到 {data.get('accepted')!r}）")
        gate = _warnings_gate(data, allow_warnings)
        if gate:
            problems.append(gate)
    checks = [_check(
        "c1", "事件写入：合法批次（to_npc + by_player）→ 200 且 accepted=2",
        SPEC_EVENTS, not problems, "；".join(problems) if problems else "ok",
    )]

    invalid = {
        "adapter": adapter,
        "save_id": "selftest",
        "events": [{"kind": "to_npc", "npc_id": npc_id, "type": "selftest",
                    "summary": "非法示例：severity 给布尔", "severity": True}],
    }
    res = _post_json(brain + "/api/events", invalid, timeout)
    problems = []
    if res["error"]:
        problems.append(res["error"])
    elif res["status"] != 400:
        problems.append(f"非法批次应被整批拒绝（期望 400，实得 {res['status']}）")
    checks.append(_check(
        "c2", "事件写入：非法批次（severity 为布尔）→ 400 整批拒绝",
        SPEC_EVENTS, not problems, "；".join(problems) if problems else "ok",
    ))
    return checks


def run_checks(brain: str, adapter: str = "selftest", action: str = "ping",
               execute_url: Optional[str] = None, npc_id: str = "selftest_npc",
               timeout: float = 5.0,
               protocol_version: Any = protocol.PROTOCOL_VERSION,
               allow_warnings: bool = False) -> List[Dict[str, Any]]:
    """跑 (a)(b)(c) 全部检查 → 检查结果清单（status: pass / warn / fail）。"""
    brain = brain.rstrip("/")
    if execute_url:
        results = _run_capabilities(brain, adapter, action, execute_url, protocol_version,
                                    timeout, allow_warnings=allow_warnings)
        results += _run_execute(execute_url, adapter, action, npc_id, timeout,
                                allow_warnings=allow_warnings)
        results += _run_events(brain, adapter, npc_id, timeout,
                               allow_warnings=allow_warnings)
        return results
    with _StubAdapter() as stub_url:                    # 内置示例执行端
        results = _run_capabilities(brain, adapter, action, stub_url, protocol_version,
                                    timeout, allow_warnings=allow_warnings)
        results += _run_execute(stub_url, adapter, action, npc_id, timeout,
                                allow_warnings=allow_warnings)
        results += _run_events(brain, adapter, npc_id, timeout,
                               allow_warnings=allow_warnings)
        return results


# ── 输出 ──────────────────────────────────────────────────

def render_report(results: List[Dict[str, Any]], brain: str = "") -> str:
    """通过 / 警告 / 失败清单 + 对应规范条目（(d)）。"""
    lines: List[str] = []
    if brain:
        lines.append(f"目标大脑：{brain}")
    marks = {"pass": "通过", "warn": "警告", "fail": "失败"}
    for r in results:
        mark = marks.get(r["status"], "失败")
        lines.append(f"[{mark}] {r['id']} {r['title']}")
        if r.get("detail"):
            lines.append(f"       {r['detail']}")
        lines.append(f"       规范：{r['spec']}")
    passed = sum(1 for r in results if r["status"] == "pass")
    warned = sum(1 for r in results if r["status"] == "warn")
    failed = sum(1 for r in results if r["status"] == "fail")
    lines.append(f"汇总：通过 {passed} / 警告 {warned} / 失败 {failed}")
    return "\n".join(lines)


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="适配器一致性自测：对大脑做 (a) 能力协商 / (b) 动作执行 / (c) 事件写入 检查，"
                    "输出通过 / 警告 / 失败清单与对应规范条目",
        epilog=(
            "不给 --execute-url 时启动内置示例执行端（loopback 临时端口）用于验证流程 / "
            "试跑大脑；测自己的适配器请传 --execute-url。\n"
            "对真实大脑跑会写入两条 save_id=selftest 的示例事件。\n"
            "对 mock 大脑跑：python scripts/adapter_selftest.py --brain http://127.0.0.1:8765"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--brain", default="http://127.0.0.1:8000",
                        help="大脑地址（默认 http://127.0.0.1:8000；mock_brain 默认 8765）")
    parser.add_argument("--adapter", default="selftest", help="报到用的适配器名（默认 selftest）")
    parser.add_argument("--action", default="ping", help="样例动作名（默认 ping）")
    parser.add_argument("--execute-url", default=None,
                        help="适配器的执行接口（不给 → 用内置示例执行端）")
    parser.add_argument("--npc-id", default="selftest_npc",
                        help="示例事件用的 npc_id（默认 selftest_npc）")
    parser.add_argument("--timeout", type=float, default=5.0,
                        help="单次 HTTP 等待上限（秒，默认 5）")
    parser.add_argument("--protocol-version", default=protocol.PROTOCOL_VERSION,
                        help=f"报到时声明的协议版本（默认 {protocol.PROTOCOL_VERSION}）")
    parser.add_argument("--allow-warnings", action="store_true",
                        help="放行响应里的非空 warnings（默认视为失败；warnings 形态仍校验）")
    args = parser.parse_args(argv)

    results = run_checks(args.brain, adapter=args.adapter, action=args.action,
                         execute_url=args.execute_url, npc_id=args.npc_id,
                         timeout=args.timeout, protocol_version=args.protocol_version,
                         allow_warnings=args.allow_warnings)
    print(render_report(results, brain=args.brain))
    # 开发期严格：只有全部通过才返回 0；警告与失败都返回 1
    return 0 if all(r["status"] == "pass" for r in results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
