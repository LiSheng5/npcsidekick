"""T5 —— scripts/mock_brain.py 与 scripts/adapter_selftest.py。

验收：mock 大脑四端点契约（含 SSE 四类帧 / 音频开关 / 执行触发一次）、
自测工具对 mock 大脑与**真实大脑**（进程内 uvicorn + 临时数据目录）都能跑通，
并能检出非法 status 与执行接口超时。
"""
from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, List, Optional

import httpx
import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import mock_brain                                 # noqa: E402
import adapter_selftest                               # noqa: E402
from core import protocol                          # noqa: E402

NEW_ACTIONS = [{"name": "cook", "description": "做饭",
                "params": {"dish": {"type": "string", "description": "菜名"}}}]


def _frames(text: str) -> List[Dict[str, Any]]:
    out = []
    for line in text.splitlines():
        if line.startswith("data: "):
            out.append(json.loads(line[len("data: "):]))
    return out


@pytest.fixture
def brain():
    """启动一个 mock 大脑（线程）→ (server, base_url)。"""
    started: List[Any] = []

    def _start(**kwargs):
        srv = mock_brain.make_server("127.0.0.1", 0, **kwargs)
        th = threading.Thread(target=srv.serve_forever, daemon=True)
        th.start()
        started.append((srv, th))
        return srv, f"http://127.0.0.1:{srv.server_address[1]}"

    yield _start
    for srv, th in started:
        srv.shutdown()
        srv.server_close()
        th.join(timeout=5)


# ── mock 大脑：真实可用的最小协议对端 ────────────────────────

def test_mock_capabilities_protocol_fields(brain):
    _, base = brain()
    with httpx.Client(base_url=base, timeout=5) as client:
        res = client.post("/api/capabilities", json={
            "adapter": "mygame", "execute_url": "http://127.0.0.1:8766/execute",
            "protocol_version": protocol.PROTOCOL_VERSION, "actions": NEW_ACTIONS})

    assert res.status_code == 200
    data = res.json()
    assert data["ok"] is True and data["adapter"] == "mygame"
    assert data["actions"] == ["cook"]
    assert data["protocol_version"] == protocol.PROTOCOL_VERSION
    assert data["warnings"] == [] and "legacy" not in data


def test_mock_capabilities_strict_validation(brain):
    """mock 大脑与真实大脑同口径：协议版本必填、不兼容 400、未知键/宽松写法 400。"""
    _, base = brain()
    with httpx.Client(base_url=base, timeout=5) as client:
        missing_version = client.post("/api/capabilities", json={
            "adapter": "old", "actions": [{"name": "cook", "description": "做饭", "params": {}}]})
        assert missing_version.status_code == 400
        assert "protocol_version" in missing_version.json()["detail"]

        incompatible = client.post("/api/capabilities", json={
            "adapter": "future", "protocol_version": "2.0", "actions": NEW_ACTIONS})
        assert incompatible.status_code == 400
        assert "2" in incompatible.json()["detail"]

        unparseable = client.post("/api/capabilities", json={
            "adapter": "future", "protocol_version": "abc", "actions": NEW_ACTIONS})
        assert unparseable.status_code == 400
        assert "protocol_version" in unparseable.json()["detail"]

        # 老字符串参数写法 / desc 别名已移除：与真实大脑一致直接 400
        old_string = client.post("/api/capabilities", json={
            "adapter": "old", "protocol_version": protocol.PROTOCOL_VERSION,
            "actions": [{"name": "cook", "description": "做饭",
                         "params": {"dish": "菜名"}}]})
        assert old_string.status_code == 400
        assert "dish" in old_string.json()["detail"]

        desc_alias = client.post("/api/capabilities", json={
            "adapter": "old", "protocol_version": protocol.PROTOCOL_VERSION,
            "actions": [{"name": "cook", "desc": "做饭", "params": {}}]})
        assert desc_alias.status_code == 400
        assert "description" in desc_alias.json()["detail"]
        param_desc = client.post("/api/capabilities", json={
            "adapter": "old", "protocol_version": protocol.PROTOCOL_VERSION,
            "actions": [{"name": "cook", "description": "做饭",
                         "params": {"dish": {"type": "string", "desc": "菜名"}}}]})
        assert param_desc.status_code == 400
        assert "params.dish" in param_desc.json()["detail"] and "description" in param_desc.json()["detail"]

        # 宽容项与真实大脑同口径：未知键忽略 + warning、x- 静默、null 视为未提供
        unknown_action_key = client.post("/api/capabilities", json={
            "adapter": "old", "protocol_version": protocol.PROTOCOL_VERSION,
            "actions": [{"name": "cook", "description": "做饭", "cooldown": 30}]})
        assert unknown_action_key.status_code == 200
        assert [w["code"] for w in unknown_action_key.json()["warnings"]] == ["unknown_key"]
        assert unknown_action_key.json()["warnings"][0]["path"] == "actions[0].cooldown"

        unknown_param_key = client.post("/api/capabilities", json={
            "adapter": "old", "protocol_version": protocol.PROTOCOL_VERSION,
            "actions": [{"name": "cook", "description": "做饭",
                         "params": {"dish": {"type": "string", "x-custom": True}}}]})
        assert unknown_param_key.status_code == 200
        assert unknown_param_key.json()["warnings"] == []       # x- 静默

        null_params = client.post("/api/capabilities", json={
            "adapter": "old", "protocol_version": protocol.PROTOCOL_VERSION,
            "actions": [{"name": "cook", "description": "做饭", "params": None}]})
        assert null_params.status_code == 200

        empty_url = client.post("/api/capabilities", json={
            "adapter": "old", "protocol_version": protocol.PROTOCOL_VERSION,
            "execute_url": "", "actions": NEW_ACTIONS})
        assert empty_url.status_code == 400

        assert client.post("/api/capabilities", json={
            "adapter": "x", "protocol_version": protocol.PROTOCOL_VERSION,
            "actions": []}).status_code == 400
        assert client.post("/api/capabilities", json={
            "protocol_version": protocol.PROTOCOL_VERSION,
            "actions": NEW_ACTIONS}).status_code == 400


def test_mock_capabilities_new_param_keywords_and_timeout(brain):
    """mock 大脑与真实大脑同口径：新参数关键字与 timeout_seconds 校验。"""
    _, base = brain()
    with httpx.Client(base_url=base, timeout=5) as client:
        ok = client.post("/api/capabilities", json={
            "adapter": "mygame", "protocol_version": protocol.PROTOCOL_VERSION,
            "actions": [{"name": "cook", "description": "做饭", "timeout_seconds": 3,
                         "params": {"dish": {"type": "string", "minLength": 1,
                                              "maxLength": 10, "pattern": "[a-z]+",
                                              "default": "a", "examples": ["a"]}}}]})
        assert ok.status_code == 200 and ok.json()["warnings"] == []

        bad_timeout = client.post("/api/capabilities", json={
            "adapter": "mygame", "protocol_version": protocol.PROTOCOL_VERSION,
            "actions": [{"name": "cook", "description": "做饭", "timeout_seconds": 0}]})
        assert bad_timeout.status_code == 400
        assert "timeout_seconds" in bad_timeout.json()["detail"]

        bad_pattern = client.post("/api/capabilities", json={
            "adapter": "mygame", "protocol_version": protocol.PROTOCOL_VERSION,
            "actions": [{"name": "cook", "description": "做饭",
                         "params": {"dish": {"type": "string", "pattern": "(a+)+"}}}]})
        assert bad_pattern.status_code == 400

        warn = client.post("/api/capabilities", json={
            "adapter": "mygame", "protocol_version": protocol.PROTOCOL_VERSION,
            "actions": [{"name": "cook", "description": "做饭",
                         "params": {"n": {"type": "integer", "minLength": 1}}}]})
        assert warn.status_code == 200
        assert [w["code"] for w in warn.json()["warnings"]] == ["bound_ignored"]


def test_mock_talk_sse_frames_without_audio(brain):
    _, base = brain()
    with httpx.Client(base_url=base, timeout=5) as client:
        client.post("/api/capabilities", json={
            "adapter": "mygame", "protocol_version": protocol.PROTOCOL_VERSION,
            "actions": NEW_ACTIONS})
        # 任意 npc_id 都放行（不查角色卡；真实大脑缺卡会回 400）
        res = client.post("/api/talk", json={"npc_id": "nobody_at_all", "message": "在吗"})

    assert res.status_code == 200
    assert res.headers["content-type"].startswith("text/event-stream")
    assert res.headers["x-protocol-version"] == protocol.PROTOCOL_VERSION
    assert float(res.headers["x-adapter-heartbeat-timeout"]) > 0

    frames = _frames(res.text)
    types = [f["type"] for f in frames]
    assert types[-1] == "done"
    assert types.count("delta") >= 1
    assert "audio" not in types                               # 默认不出占位 audio
    assert "".join(f["text"] for f in frames if f["type"] == "delta") == mock_brain.DEFAULT_REPLY

    action = next(f["action"] for f in frames if f["type"] == "action")
    assert set(action) == {"name", "action", "params", "ok", "status", "call_id", "adapter"}
    assert action["name"] == "cook" and action["action"] == "cook"
    assert action["status"] == "done" and action["adapter"] == "mygame"
    assert action["ok"] is True and action["call_id"]


def test_mock_talk_audio_flag_emits_placeholder_frame(brain):
    _, base = brain(audio=True)
    with httpx.Client(base_url=base, timeout=5) as client:
        client.post("/api/capabilities", json={
            "adapter": "mygame", "protocol_version": protocol.PROTOCOL_VERSION,
            "actions": NEW_ACTIONS})
        res = client.post("/api/talk", json={"npc_id": "cang", "message": "在吗"})

    frames = _frames(res.text)
    types = [f["type"] for f in frames]
    assert types == ["delta", "delta", "action", "audio", "done"]
    audio = next(f for f in frames if f["type"] == "audio")
    assert audio == {"type": "audio", "audio": mock_brain.AUDIO_PLACEHOLDER,
                     "voice": "mock-voice"}


def test_mock_talk_validation(brain):
    _, base = brain()
    with httpx.Client(base_url=base, timeout=5) as client:
        assert client.post("/api/talk", json={"npc_id": "cang"}).status_code == 400
        assert client.post("/api/talk", json={"message": "hi"}).status_code == 400
        assert client.post("/api/talk", content=b"{bad",
                           headers={"Content-Type": "application/json"}).status_code == 400
        # 可选字段与真实大脑同口径：null 视为未提供；非 null 写错类型仍 400
        for extra in ({"adapter": 123}, {"save_id": "bad/存档"},
                      {"channel": "x"}, {"voice": "false"}, {"voice": 1}):
            assert client.post("/api/talk", json={
                "npc_id": "cang", "message": "hi", **extra}).status_code == 400, extra
        for extra in ({"save_id": None}, {"channel": None}, {"voice": None},
                      {"adapter": None}, {"observation": None}):
            assert client.post("/api/talk", json={
                "npc_id": "cang", "message": "hi", **extra}).status_code == 200, extra
        assert client.post("/api/talk", json={
            "npc_id": "cang", "message": "hi", "voice": False,
            "channel": "play", "save_id": "slot1"}).status_code == 200


def test_mock_action_result_and_events(brain):
    _, base = brain()
    with httpx.Client(base_url=base, timeout=5) as client:
        res = client.post("/api/action_result", json={
            "npc_id": "cang", "action": "cook", "ok": True, "call_id": "abc"})
        assert res.status_code == 200
        assert res.json() == {"ok": True, "npc_id": "cang", "call_id": "abc",
                              "matched": False, "warnings": []}
        assert client.post("/api/action_result", json={
            "npc_id": "cang", "action": "cook", "ok": True}).status_code == 400   # 缺 call_id
        assert client.post("/api/action_result", json={
            "npc_id": "cang", "action": "cook", "ok": "yes", "call_id": "abc"}
        ).status_code == 400

        valid = client.post("/api/events", json={"adapter": "mygame", "events": [
            {"kind": "to_npc", "npc_id": "cang", "type": "hug", "summary": "玩家拥抱了你"},
            {"kind": "by_player", "type": "visit", "summary": "有人来过",
             "witnesses": ["cang"]},
        ]})
        assert valid.status_code == 200
        assert valid.json() == {"ok": True, "accepted": 2, "merged": 0, "warnings": []}

        # 复用 events.validate_events：非法批次同样 400 整批拒绝
        invalid = client.post("/api/events", json={"events": [
            {"kind": "to_npc", "npc_id": "cang", "type": "hug", "summary": "x",
             "severity": True}]})
        assert invalid.status_code == 400
        assert client.get("/api/state").status_code == 200


def test_mock_call_execute_triggers_adapter_once(brain):
    """报到时给了 execute_url + --call-execute → 只对 adapter 发起一次执行调用。"""
    received: List[Dict[str, Any]] = []
    got_call = threading.Event()

    class AdapterHandler(BaseHTTPRequestHandler):
        def do_POST(self):                                   # noqa: N802
            length = int(self.headers.get("Content-Length") or 0)
            received.append(json.loads(self.rfile.read(length).decode("utf-8")))
            got_call.set()
            body = json.dumps({"ok": True, "status": "done", "note": "ok"}).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    adapter_srv = ThreadingHTTPServer(("127.0.0.1", 0), AdapterHandler)
    adapter_srv.daemon_threads = True
    adapter_th = threading.Thread(target=adapter_srv.serve_forever, daemon=True)
    adapter_th.start()
    adapter_url = f"http://127.0.0.1:{adapter_srv.server_address[1]}/execute"
    try:
        _, base = brain(call_execute=True, execute_timeout=2.0)
        with httpx.Client(base_url=base, timeout=5) as client:
            caps = {"adapter": "mygame", "execute_url": adapter_url,
                    "protocol_version": protocol.PROTOCOL_VERSION,
                    "actions": NEW_ACTIONS}
            assert client.post("/api/capabilities", json=caps).status_code == 200
            assert got_call.wait(3.0), "mock 大脑没有对 execute_url 发起调用"
            time.sleep(0.2)
            # 再次报到不重复触发（只一次）
            assert client.post("/api/capabilities", json=caps).status_code == 200
            time.sleep(0.2)

        assert len(received) == 1
        payload = received[0]
        assert set(payload) == {"npc_id", "action", "params", "adapter", "call_id"}
        assert payload["action"] == "cook" and payload["adapter"] == "mygame"
        assert payload["params"] == {} and payload["call_id"]
    finally:
        adapter_srv.shutdown()
        adapter_srv.server_close()
        adapter_th.join(timeout=5)


# ── adapter_selftest：对 mock 大脑跑通 ───────────────────────────

def _run_selftest_cli(*args: str, timeout: float = 30.0) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(SCRIPTS / "adapter_selftest.py"), *args],
        cwd=str(ROOT), capture_output=True, text=True, encoding="utf-8",
        errors="replace", timeout=timeout,
        env={**os.environ, "PYTHONIOENCODING": "utf-8"},
    )


def test_selftest_passes_against_mock_brain(brain):
    _, base = brain()
    res = _run_selftest_cli("--brain", base)
    out = res.stdout + res.stderr

    assert res.returncode == 0, out
    assert "汇总：通过 7 / 警告 0 / 失败 0" in out
    assert "[失败]" not in out
    assert "docs/spec/protocol.md §2.1" in out        # (d) 每条都带规范条目
    assert "docs/spec/protocol.md §3.1" in out
    assert "docs/spec/protocol.md §4.1" in out


# ── adapter_selftest：对真实大脑跑通 ─────────────────────────────

class _ServedApp:
    """进程内 uvicorn（仅 test 用）：真实 server.create_app + 临时数据目录。"""

    def __init__(self, app: Any):
        import uvicorn
        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        self.port = sock.getsockname()[1]
        sock.close()
        self.server = uvicorn.Server(uvicorn.Config(
            app, host="127.0.0.1", port=self.port, log_level="warning", access_log=False))
        self.thread = threading.Thread(target=self.server.run, daemon=True)

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def __enter__(self) -> "_ServedApp":
        self.thread.start()
        deadline = time.time() + 15
        while time.time() < deadline:
            if getattr(self.server, "started", False):
                return self
            if not self.thread.is_alive():
                break
            time.sleep(0.05)
        raise RuntimeError("uvicorn 没能启动")

    def __exit__(self, *exc: Any) -> None:
        self.server.should_exit = True
        self.thread.join(timeout=10)


class _StubLLM:
    model = "stub"


def test_selftest_passes_against_real_brain(tmp_path):
    import server
    from core.paths import Paths

    app = server.create_app(llm_client=_StubLLM(), paths=Paths(root=tmp_path))
    with _ServedApp(app) as served:
        res = _run_selftest_cli("--brain", served.base_url, "--adapter", "selftest_ci")

    out = res.stdout + res.stderr
    assert res.returncode == 0, out
    assert "汇总：通过 7 / 警告 0 / 失败 0" in out
    # 真实大脑确实登记了这个自测 adapter（副作用可观察）
    assert app.state.registry.online("selftest_ci")


# ── adapter_selftest：能检出非法 status / 超时 ────────────────────

def _stub_exec_site(reply: Dict[str, Any], delay: float = 0.0):
    """可配置的假 adapter 执行端（线程）→ (url, shutdown_fn)。"""
    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):                                   # noqa: N802
            length = int(self.headers.get("Content-Length") or 0)
            if length:
                self.rfile.read(length)
            if delay:
                time.sleep(delay)
            body = json.dumps(reply, ensure_ascii=False).encode("utf-8")
            try:
                self.send_response(200)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            except OSError:                                  # 客户端已超时断开
                pass

        def log_message(self, *args):
            pass

    srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    srv.daemon_threads = True
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()

    def _shutdown() -> None:
        srv.shutdown()
        srv.server_close()
        th.join(timeout=5)

    return f"http://127.0.0.1:{srv.server_address[1]}/execute", _shutdown


def test_selftest_detects_invalid_execute_status(brain):
    _, base = brain()
    url, stop = _stub_exec_site({"ok": True, "status": "finished", "note": "?"})
    try:
        results = adapter_selftest.run_checks(base, execute_url=url, timeout=3.0)
    finally:
        stop()

    by_id = {r["id"]: r for r in results}
    assert by_id["b1"]["status"] == "pass"                    # 200 + JSON 对象没问题
    assert by_id["b2"]["status"] == "fail"
    assert "finished" in by_id["b2"]["detail"]
    assert by_id["a1"]["status"] == "pass" and by_id["c1"]["status"] == "pass"
    report = adapter_selftest.render_report(results, brain=base)
    assert "[失败] b2" in report and "规范：docs/spec/protocol.md §3.1" in report


def test_selftest_detects_execute_timeout(brain):
    _, base = brain()
    url, stop = _stub_exec_site({"ok": True, "status": "done"}, delay=1.0)
    try:
        results = adapter_selftest.run_checks(base, execute_url=url, timeout=0.25)
    finally:
        stop()

    by_id = {r["id"]: r for r in results}
    assert by_id["b1"]["status"] == "fail"
    assert "超时" in by_id["b1"]["detail"] and "unknown" in by_id["b1"]["detail"]
    assert by_id["b2"]["status"] == "fail"


def test_selftest_ok_false_fails_b1_b2_and_outputs_note(brain):
    """执行回应 ok:false：b1 / b2 都判失败并输出 note（不能因 200 就判通过）。"""
    _, base = brain()
    url, stop = _stub_exec_site({"ok": False, "status": "done", "note": "执行桥没起"})
    try:
        results = adapter_selftest.run_checks(base, execute_url=url, timeout=3.0)
    finally:
        stop()

    by_id = {r["id"]: r for r in results}
    assert by_id["b1"]["status"] == "fail"
    assert by_id["b2"]["status"] == "fail"
    assert "ok=false" in by_id["b1"]["detail"] and "执行桥没起" in by_id["b1"]["detail"]
    assert "执行桥没起" in by_id["b2"]["detail"]
    report = adapter_selftest.render_report(results, brain=base)
    assert "[失败] b1" in report and "[失败] b2" in report
    assert "执行桥没起" in report


@pytest.mark.parametrize("raw_status,canonical", [
    ("DONE", "done"), (" done ", "done"), ("Running", "running"),
])
def test_selftest_non_canonical_status_is_warning(brain, raw_status, canonical):
    """status 大小写 / 空白不是规范小写：判 warning（不判失败），报告单列警告。"""
    _, base = brain()
    url, stop = _stub_exec_site({"ok": True, "status": raw_status, "note": ""})
    try:
        results = adapter_selftest.run_checks(base, execute_url=url, timeout=3.0)
    finally:
        stop()

    by_id = {r["id"]: r for r in results}
    assert by_id["b1"]["status"] == "pass"
    assert by_id["b2"]["status"] == "warn"
    assert raw_status in by_id["b2"]["detail"]
    assert "规范小写" in by_id["b2"]["detail"] and canonical in by_id["b2"]["detail"]
    report = adapter_selftest.render_report(results, brain=base)
    assert "[警告] b2" in report
    assert "汇总：通过 6 / 警告 1 / 失败 0" in report


def _fake_post_factory(*, caps_warnings=None, exec_warnings=None, events_warnings=None,
                       exec_reply=None):
    caps_warnings = [] if caps_warnings is None else caps_warnings
    exec_warnings = [] if exec_warnings is None else exec_warnings
    events_warnings = [] if events_warnings is None else events_warnings
    exec_reply = exec_reply or {"ok": True, "status": "done", "note": "ok"}

    def fake_post(url: str, payload: Dict[str, Any], timeout: float) -> Dict[str, Any]:
        base = {"status": 200, "raw": "", "error": None, "timeout": False, "elapsed": 0.01}
        if url.endswith("/api/capabilities"):
            if "mod" in payload:            # 旧字段已移除 → 400（a3 检查）
                return {**base, "status": 400,
                        "json": {"detail": "字段 mod 已移除：请改用 adapter"}}
            data = {"ok": True, "adapter": payload["adapter"],
                    "game": payload.get("game"),
                    "actions": [a["name"] for a in payload["actions"]],
                    "protocol_version": protocol.PROTOCOL_VERSION,
                    "warnings": caps_warnings}
        elif url.endswith("/execute"):
            data = dict(exec_reply)
            if exec_warnings:
                data["warnings"] = exec_warnings
        elif url.endswith("/api/events"):
            events = payload.get("events") or []
            if events and events[0].get("severity") is True:
                return {**base, "status": 400, "json": {"detail": "severity 非法"}}
            data = {"ok": True, "accepted": len(events), "merged": 0,
                    "warnings": events_warnings}
        else:
            raise AssertionError(f"unexpected url {url}")
        return {**base, "json": data}

    return fake_post


def test_selftest_response_warnings_fail_by_default_and_allow_flag(monkeypatch):
    """任何响应里的非空 warnings 默认判失败；allow_warnings=True 放行。"""
    warning = {"code": "unknown_key", "path": "extra", "message": "未知键「extra」已忽略"}
    monkeypatch.setattr(adapter_selftest, "_post_json",
                        _fake_post_factory(caps_warnings=[warning]))

    strict = adapter_selftest.run_checks("http://brain", execute_url="http://adapter/execute",
                                     timeout=1.0)
    by_id = {r["id"]: r for r in strict}
    assert by_id["a2"]["status"] == "fail"
    assert "unknown_key@extra" in by_id["a2"]["detail"]
    assert "--allow-warnings" in by_id["a2"]["detail"]
    assert all(r["status"] == "pass" for r in strict if r["id"] != "a2")

    relaxed = adapter_selftest.run_checks("http://brain", execute_url="http://adapter/execute",
                                      timeout=1.0, allow_warnings=True)
    assert all(r["status"] == "pass" for r in relaxed)


def test_selftest_execute_and_events_response_warnings_are_gated(monkeypatch):
    """execute 与 events 响应里的非空 warnings 同样默认失败，allow_warnings 放行。"""
    warning = {"code": "label_truncated", "path": "events[0].label", "message": "已截断"}
    monkeypatch.setattr(adapter_selftest, "_post_json",
                        _fake_post_factory(exec_warnings=[warning],
                                           events_warnings=[warning]))

    strict = adapter_selftest.run_checks("http://brain", execute_url="http://adapter/execute",
                                     timeout=1.0)
    by_id = {r["id"]: r for r in strict}
    assert by_id["b2"]["status"] == "fail" and "warnings" in by_id["b2"]["detail"]
    assert by_id["c1"]["status"] == "fail" and "warnings" in by_id["c1"]["detail"]
    assert by_id["a2"]["status"] == "pass"

    relaxed = adapter_selftest.run_checks("http://brain", execute_url="http://adapter/execute",
                                      timeout=1.0, allow_warnings=True)
    assert all(r["status"] == "pass" for r in relaxed)


def test_selftest_a2_warning_shape_requires_path_even_with_allow(monkeypatch):
    """a2 校验 warnings 元素必须含 {code, path, message}；--allow-warnings 不放行形态错误。"""
    bad = {"code": "unknown_key", "message": "缺少 path"}
    monkeypatch.setattr(adapter_selftest, "_post_json",
                        _fake_post_factory(caps_warnings=[bad]))
    results = adapter_selftest.run_checks("http://brain", execute_url="http://adapter/execute",
                                      timeout=1.0, allow_warnings=True)
    by_id = {r["id"]: r for r in results}
    assert by_id["a2"]["status"] == "fail"
    assert "path" in by_id["a2"]["detail"]


def test_selftest_main_returns_nonzero_on_warning_only(monkeypatch, capsys):
    """只有警告（如 status 非规范小写）时 CLI 退出码也为 1（开发期严格）。"""
    results = [{
        "id": "b2", "title": "动作执行：status 检查", "spec": "docs/spec/protocol.md §3.1",
        "status": "warn", "detail": "status='DONE' 不是规范小写",
    }]
    monkeypatch.setattr(adapter_selftest, "run_checks", lambda *a, **k: results)
    assert adapter_selftest.main(["--brain", "http://brain"]) == 1
    out = capsys.readouterr().out
    assert "[警告] b2" in out
    assert "汇总：通过 0 / 警告 1 / 失败 0" in out


def test_selftest_main_returns_zero_only_when_all_pass(monkeypatch):
    results = [{"id": "a1", "title": "t", "spec": "s", "status": "pass", "detail": "ok"}]
    monkeypatch.setattr(adapter_selftest, "run_checks", lambda *a, **k: results)
    assert adapter_selftest.main(["--brain", "http://brain"]) == 0


def test_selftest_cli_help_documents_allow_warnings():
    res = subprocess.run([sys.executable, str(SCRIPTS / "adapter_selftest.py"), "--help"],
                         cwd=str(ROOT), capture_output=True, text=True, encoding="utf-8",
                         errors="replace", timeout=30,
                         env={**os.environ, "PYTHONIOENCODING": "utf-8"})
    assert res.returncode == 0
    assert "--allow-warnings" in (res.stdout + res.stderr)


def test_selftest_ok_false_fails_b1_b2_and_outputs_note(brain):
    """执行回应 ok:false：b1 / b2 都判失败并输出 note（不能因 200 就判通过）。"""
    _, base = brain()
    url, stop = _stub_exec_site({"ok": False, "status": "done", "note": "执行桥没起"})
    try:
        results = adapter_selftest.run_checks(base, execute_url=url, timeout=3.0)
    finally:
        stop()

    by_id = {r["id"]: r for r in results}
    assert by_id["b1"]["status"] == "fail"
    assert by_id["b2"]["status"] == "fail"
    assert "ok=false" in by_id["b1"]["detail"] and "执行桥没起" in by_id["b1"]["detail"]
    assert "执行桥没起" in by_id["b2"]["detail"]
    report = adapter_selftest.render_report(results, brain=base)
    assert "[失败] b1" in report and "[失败] b2" in report
    assert "执行桥没起" in report


@pytest.mark.parametrize("raw_status,canonical", [
    ("DONE", "done"), (" done ", "done"), ("Running", "running"),
])
def test_selftest_non_canonical_status_is_warning(brain, raw_status, canonical):
    """status 大小写 / 空白不是规范小写：判 warning（不判失败），报告单列警告。"""
    _, base = brain()
    url, stop = _stub_exec_site({"ok": True, "status": raw_status, "note": ""})
    try:
        results = adapter_selftest.run_checks(base, execute_url=url, timeout=3.0)
    finally:
        stop()

    by_id = {r["id"]: r for r in results}
    assert by_id["b1"]["status"] == "pass"
    assert by_id["b2"]["status"] == "warn"
    assert raw_status in by_id["b2"]["detail"]
    assert "规范小写" in by_id["b2"]["detail"] and canonical in by_id["b2"]["detail"]
    report = adapter_selftest.render_report(results, brain=base)
    assert "[警告] b2" in report
    assert "汇总：通过 6 / 警告 1 / 失败 0" in report


def _fake_post_factory(*, caps_warnings=None, exec_warnings=None, events_warnings=None,
                       exec_reply=None):
    caps_warnings = [] if caps_warnings is None else caps_warnings
    exec_warnings = [] if exec_warnings is None else exec_warnings
    events_warnings = [] if events_warnings is None else events_warnings
    exec_reply = exec_reply or {"ok": True, "status": "done", "note": "ok"}

    def fake_post(url: str, payload: Dict[str, Any], timeout: float) -> Dict[str, Any]:
        base = {"status": 200, "raw": "", "error": None, "timeout": False, "elapsed": 0.01}
        if url.endswith("/api/capabilities"):
            if "mod" in payload:            # 旧字段已移除 → 400（a3 检查）
                return {**base, "status": 400,
                        "json": {"detail": "字段 mod 已移除：请改用 adapter"}}
            data = {"ok": True, "adapter": payload["adapter"],
                    "game": payload.get("game"),
                    "actions": [a["name"] for a in payload["actions"]],
                    "protocol_version": protocol.PROTOCOL_VERSION,
                    "warnings": caps_warnings}
        elif url.endswith("/execute"):
            data = dict(exec_reply)
            if exec_warnings:
                data["warnings"] = exec_warnings
        elif url.endswith("/api/events"):
            events = payload.get("events") or []
            if events and events[0].get("severity") is True:
                return {**base, "status": 400, "json": {"detail": "severity 非法"}}
            data = {"ok": True, "accepted": len(events), "merged": 0,
                    "warnings": events_warnings}
        else:
            raise AssertionError(f"unexpected url {url}")
        return {**base, "json": data}

    return fake_post


def test_selftest_response_warnings_fail_by_default_and_allow_flag(monkeypatch):
    """任何响应里的非空 warnings 默认判失败；allow_warnings=True 放行。"""
    warning = {"code": "unknown_key", "path": "extra", "message": "未知键「extra」已忽略"}
    monkeypatch.setattr(adapter_selftest, "_post_json",
                        _fake_post_factory(caps_warnings=[warning]))

    strict = adapter_selftest.run_checks("http://brain", execute_url="http://adapter/execute",
                                     timeout=1.0)
    by_id = {r["id"]: r for r in strict}
    assert by_id["a2"]["status"] == "fail"
    assert "unknown_key@extra" in by_id["a2"]["detail"]
    assert "--allow-warnings" in by_id["a2"]["detail"]
    assert all(r["status"] == "pass" for r in strict if r["id"] != "a2")

    relaxed = adapter_selftest.run_checks("http://brain", execute_url="http://adapter/execute",
                                      timeout=1.0, allow_warnings=True)
    assert all(r["status"] == "pass" for r in relaxed)


def test_selftest_execute_and_events_response_warnings_are_gated(monkeypatch):
    """execute 与 events 响应里的非空 warnings 同样默认失败，allow_warnings 放行。"""
    warning = {"code": "label_truncated", "path": "events[0].label", "message": "已截断"}
    monkeypatch.setattr(adapter_selftest, "_post_json",
                        _fake_post_factory(exec_warnings=[warning],
                                           events_warnings=[warning]))

    strict = adapter_selftest.run_checks("http://brain", execute_url="http://adapter/execute",
                                     timeout=1.0)
    by_id = {r["id"]: r for r in strict}
    assert by_id["b2"]["status"] == "fail" and "warnings" in by_id["b2"]["detail"]
    assert by_id["c1"]["status"] == "fail" and "warnings" in by_id["c1"]["detail"]
    assert by_id["a2"]["status"] == "pass"

    relaxed = adapter_selftest.run_checks("http://brain", execute_url="http://adapter/execute",
                                      timeout=1.0, allow_warnings=True)
    assert all(r["status"] == "pass" for r in relaxed)


def test_selftest_a2_warning_shape_requires_path_even_with_allow(monkeypatch):
    """a2 校验 warnings 元素必须含 {code, path, message}；--allow-warnings 不放行形态错误。"""
    bad = {"code": "unknown_key", "message": "缺少 path"}
    monkeypatch.setattr(adapter_selftest, "_post_json",
                        _fake_post_factory(caps_warnings=[bad]))
    results = adapter_selftest.run_checks("http://brain", execute_url="http://adapter/execute",
                                      timeout=1.0, allow_warnings=True)
    by_id = {r["id"]: r for r in results}
    assert by_id["a2"]["status"] == "fail"
    assert "path" in by_id["a2"]["detail"]


def test_selftest_main_returns_nonzero_on_warning_only(monkeypatch, capsys):
    """只有警告（如 status 非规范小写）时 CLI 退出码也为 1（开发期严格）。"""
    results = [{
        "id": "b2", "title": "动作执行：status 检查", "spec": "docs/spec/protocol.md §3.1",
        "status": "warn", "detail": "status='DONE' 不是规范小写",
    }]
    monkeypatch.setattr(adapter_selftest, "run_checks", lambda *a, **k: results)
    assert adapter_selftest.main(["--brain", "http://brain"]) == 1
    out = capsys.readouterr().out
    assert "[警告] b2" in out
    assert "汇总：通过 0 / 警告 1 / 失败 0" in out


def test_selftest_main_returns_zero_only_when_all_pass(monkeypatch):
    results = [{"id": "a1", "title": "t", "spec": "s", "status": "pass", "detail": "ok"}]
    monkeypatch.setattr(adapter_selftest, "run_checks", lambda *a, **k: results)
    assert adapter_selftest.main(["--brain", "http://brain"]) == 0


def test_selftest_cli_help_documents_allow_warnings():
    res = subprocess.run([sys.executable, str(SCRIPTS / "adapter_selftest.py"), "--help"],
                         cwd=str(ROOT), capture_output=True, text=True, encoding="utf-8",
                         errors="replace", timeout=30,
                         env={**os.environ, "PYTHONIOENCODING": "utf-8"})
    assert res.returncode == 0
    assert "--allow-warnings" in (res.stdout + res.stderr)


# ── --help 写明与真实大脑的差异 ──────────────────────────────

def test_mock_brain_help_documents_differences():
    res = subprocess.run([sys.executable, str(SCRIPTS / "mock_brain.py"), "--help"],
                         cwd=str(ROOT), capture_output=True, text=True, encoding="utf-8",
                         errors="replace", timeout=30,
                         env={**os.environ, "PYTHONIOENCODING": "utf-8"})
    out = res.stdout + res.stderr
    assert res.returncode == 0
    assert "npc_id" in out and "400" in out                    # 任意 npc_id 放行的差异
    assert "--audio" in out and "--call-execute" in out
