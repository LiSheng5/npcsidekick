"""导出 OpenAPI 端点清单与版本快照 → spec/openapi.json。

定位（D1）：这份 openapi.json 只当**端点清单 / 版本快照**用；请求与响应契约以手写的
`spec/schemas/*.json` 为准（本项目的端点都是 `Request` + `json_body()` 手工校验，没有
Pydantic 模型，FastAPI 自动导出的 OpenAPI 没有任何 requestBody，只是空壳）。

  · 不 import 模块级 `server.app`（那样 import 就会建 avatars/、读 store/、打日志）——
    本脚本自建 app：`server.create_app(llm_client=<桩>, paths=Paths(root=<临时目录>))`，
    运行期数据全落在临时目录里，跑完即删，不碰真实 store/ 与 avatars/
  · 只导出适配器面端点（显式清单见 ADAPTER_FACE_ENDPOINTS）；控制台端点是调试面，不属于契约
  · 输出稳定：sort_keys=True、固定缩进、末尾换行 —— 重复生成逐字节一致

用法：
  python scripts/export_openapi.py                 # 写到 spec/openapi.json
  python scripts/export_openapi.py --out <path>    # 写到别处（测试用来比对可重复性）
"""
from __future__ import annotations

import argparse
import json
import sys
import tempfile
from pathlib import Path
from typing import Any, Dict, Tuple

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import server                                    # noqa: E402
from core.paths import Paths                     # noqa: E402

# 导出范围（唯一清单，别靠猜）：适配器面 / 游戏面端点，含非契约的调试端点（说明见 docs/spec/protocol.md）。
# 控制台端点（console_api：/api/personas、/api/llm、/api/npcs/{id}/memory、/api/relationships…）
# 是本地调试面，不在本清单里 → 导出时过滤掉。
ADAPTER_FACE_ENDPOINTS: Tuple[Tuple[str, str], ...] = (
    ("post", "/api/capabilities"),
    ("post", "/api/talk"),
    ("post", "/api/action_result"),
    ("post", "/api/events"),
    ("get", "/api/events"),
    ("post", "/api/tts"),
    ("get", "/api/state"),
    ("get", "/api/npcs"),
    ("post", "/api/usage/reset"),
)

DEFAULT_OUT = ROOT / "spec" / "openapi.json"

_HTTP_METHODS = ("get", "post", "put", "patch", "delete", "head", "options")


class _StubLLM:
    """占位 LLM 客户端：只为跳过 create_app 的自动建脑，不参与 OpenAPI 生成。"""

    model = "stub"


def _filter_adapter_face(doc: Dict[str, Any]) -> Dict[str, Any]:
    """只留 ADAPTER_FACE_ENDPOINTS 里的操作（其余端点整体丢弃），并标注本快照的定位。"""
    allowed = set(ADAPTER_FACE_ENDPOINTS)
    kept_paths: Dict[str, Any] = {}
    for path, ops in (doc.get("paths") or {}).items():
        if not isinstance(ops, dict):
            continue
        kept = {method: op for method, op in ops.items()
                if method.lower() in _HTTP_METHODS and (method.lower(), path) in allowed}
        if kept:
            kept_paths[path] = kept
    out = dict(doc)
    out["paths"] = kept_paths
    out["x-contract-source"] = "spec/schemas/*.json"
    out["x-note"] = ("端点清单 / 版本快照（由 scripts/export_openapi.py 生成，不手改）；"
                     "请求与响应的契约以手写 spec/schemas/*.json 为准")
    return out


def build_document() -> Dict[str, Any]:
    """自建 app（临时数据目录 + 桩 LLM）→ openapi() → 过滤为适配器面端点。"""
    with tempfile.TemporaryDirectory(prefix="npc-openapi-") as tmp:
        app = server.create_app(llm_client=_StubLLM(), paths=Paths(root=Path(tmp)))
        doc = app.openapi()
    return _filter_adapter_face(doc)


def render(doc: Dict[str, Any]) -> str:
    """稳定序列化：键排序 + 2 空格缩进 + 末尾换行。"""
    return json.dumps(doc, ensure_ascii=False, indent=2, sort_keys=True) + "\n"


def export(out_path: Path = DEFAULT_OUT) -> int:
    """生成并写出 openapi.json → 返回导出的操作数。"""
    doc = build_document()
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(render(doc), encoding="utf-8", newline="\n")
    return sum(len(ops) for ops in doc["paths"].values())


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        description="导出适配器面端点的 OpenAPI 端点清单 / 版本快照（spec/openapi.json）")
    parser.add_argument("--out", default=str(DEFAULT_OUT),
                        help=f"输出路径（默认 {DEFAULT_OUT.relative_to(ROOT)}）")
    args = parser.parse_args(argv)
    out_path = Path(args.out)
    count = export(out_path)
    print(f"已写出 {out_path}（{count} 个操作）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
