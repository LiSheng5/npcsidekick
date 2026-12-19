"""快回复段（NPC_FAST_ACK）真实端点验证脚本。

背景：快回复段会往本回合 messages 里塞一条**没有 reasoning_content** 的 assistant
消息（思考显式关、不带工具生成），随后**带 tools** 的慢决策段请求会把它一起发给端点。
DeepSeek 带 tools 时要求回传 assistant 的 reasoning_content，补丁作者担心这里会 400，
但只用假 Provider 测过 —— 本脚本用真实端点把这个请求形状实测一遍。

做法（全非流式，量极小，4 次请求以内）：
  1 快回复段：[system, user]，不带 tools、思考显式关 → 拿到台词 spoken
  2 慢决策段（风险点）：[system, user, assistant(spoken，无 reasoning_content), user（继续）]
    + tools + 思考参数 —— 预期 200；若 400 就是补丁作者担心的那个坑
  3 对照组：[system, user] + tools（= 原行为第一轮的请求形状，参考基线）
  4 变体：同 2 但**不带（继续）**（请求以 assistant 结尾）——
    验证那条中性续话是不是真有必要（400 → 必要；200 → 可删）

用法：
  python scripts/verify_fast_ack_replay.py                # 思考参数默认 high（更容易触发校验）
  python scripts/verify_fast_ack_replay.py --effort ""    # 按现有 LLM 设置发思考参数
  python scripts/verify_fast_ack_replay.py --effort low

说明：
  · 配置一律取现有 LLM 设置（store/llm_config.json > 环境变量），不另造一份；
  · 没有 key / 三件套不齐 → 打印该配什么后退出（退出码 2），不发任何请求；
  · 输出里绝不打印 key（只报模型名、端点与状态码）；
  · 脚本里的 SYSTEM 只是测试夹具，不代表生产规矩（生产规矩见 core.personas.build_system_prompt）。
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.verify_reasoning_replay import (  # noqa: E402
    TOOLS, VerifyError, endpoint_url, load_settings, post_chat, thinking_body)
from turn import _FAST_ACK_CONTINUE  # noqa: E402

_DEFAULT_OUT = ROOT / "out" / "v2_fast_ack_replay.json"

# 测试夹具（不是生产规矩）：本脚本只验证「快回复段产生的无 reasoning_content 的
# assistant 消息」在带 tools 的后续请求里会不会 400，故意用一句简短的 system；
# 生产提示词的规矩段由 core.personas.build_system_prompt 生成，不要拿这段对照生产契约。
SYSTEM = ("你是部落的老猎手「叔」。寡言直接，短句，不废话。"
          "玩家请你做事时，先口头答应或拒绝，再考虑要不要调用工具。")
USER = "去做碗面"


def _chat(url: str, settings: Dict[str, Any], body_extra: Dict[str, Any],
          messages: List[Dict[str, Any]], *, tools: Optional[List[dict]],
          max_tokens: int = 512, timeout: float = 120.0) -> Dict[str, Any]:
    """一次 chat/completions（tools 可为 None = 不带工具字段）。"""
    payload: Dict[str, Any] = {
        "model": settings["model"],
        "messages": messages,
        "max_tokens": max_tokens,
        "temperature": 0.2,
    }
    if tools is not None:
        payload["tools"] = tools
        payload["tool_choice"] = "auto"   # 思考模式不支持 required
    payload.update(body_extra)
    return post_chat(url, settings["key"], payload, timeout=timeout)


def _content(data: Dict[str, Any]) -> str:
    choices = data.get("choices") or []
    message = (choices[0] or {}).get("message") if choices else {}
    return str((message or {}).get("content") or "")


def _brief(response: Dict[str, Any]) -> Dict[str, Any]:
    return {"status": response["status"], "error": response["error"]}


def _verdict(results: Dict[str, Dict[str, Any]]) -> str:
    slow = results["慢决策段"]["status"]
    no_cont = results["无（继续）变体"]["status"]
    if slow == 200:
        v1 = "慢决策段通过：快回复那条无 reasoning_content 的 assistant 消息不会被该端点拒绝（400 风险排除）"
    else:
        v1 = ("慢决策段被拒（%s）—— 补丁作者担心的坑坐实了：快回复消息需要补 "
              "reasoning_content 字段或该端点不兼容；台词不受影响，但动作会丢" % slow)
    if no_cont == 200:
        v2 = "无（继续）变体也通过：端点接受请求以 assistant 结尾，那条中性续话可删（可选优化）"
    else:
        v2 = "无（继续）变体被拒（%s）：中性续话「（继续）」确有必要，保持现状" % no_cont
    return v1 + "；" + v2


def run(settings: Dict[str, Any], out_path: Optional[Path] = None,
        effort: Optional[str] = "high", timeout: float = 120.0) -> Dict[str, Any]:
    url = endpoint_url(settings["base_url"])
    off_body = thinking_body(settings, "off")            # 快回复段：思考显式关
    slow_body = thinking_body(settings, effort)          # 慢决策段：按 --effort / 设置

    base: List[Dict[str, Any]] = [{"role": "system", "content": SYSTEM},
                                  {"role": "user", "content": USER}]

    # 1 快回复段（不带工具、关思考）→ spoken
    first = _chat(url, settings, off_body, base, tools=None,
                  max_tokens=256, timeout=timeout)
    if first["status"] != 200:
        raise VerifyError("快回复段请求失败（%s）：%s" % (first["status"], first["error"]))
    spoken = _content(first["data"]).strip()
    if not spoken:
        raise VerifyError("快回复段没有回文字，无法构造后续请求形状")

    fast_msg = {"role": "assistant", "content": spoken}   # 故意不带 reasoning_content

    # 2 慢决策段（风险点）：快回复消息 + （继续） + tools
    slow = _chat(url, settings, slow_body,
                 base + [fast_msg, {"role": "user", "content": _FAST_ACK_CONTINUE}],
                 tools=TOOLS, timeout=timeout)

    # 3 对照组：原行为第一轮（user 后直接带 tools）
    control = _chat(url, settings, slow_body, base, tools=TOOLS, timeout=timeout)

    # 4 变体：请求以 assistant 结尾（不带（继续））
    no_cont = _chat(url, settings, slow_body, base + [fast_msg],
                    tools=TOOLS, timeout=timeout)

    results: Dict[str, Dict[str, Any]] = {
        "慢决策段": {**_brief(slow), "思考参数": slow_body},
        "对照组（原行为）": _brief(control),
        "无（继续）变体": _brief(no_cont),
    }
    record: Dict[str, Any] = {
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "model": settings["model"],
        "base_url": settings["base_url"],
        "endpoint": url,
        "fast_ack_thinking_body": off_body,
        "spoken_preview": spoken[:60],
        "setup": {"快回复段": {**_brief(first), "有思考": "reasoning_content"
                              in ((first["data"].get("choices") or [{}])[0]
                                  .get("message") or {})}},
        "variants": results,
        "verdict": _verdict(results),
    }
    if out_path is not None:
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(record, ensure_ascii=False, indent=2),
                            encoding="utf-8")
    return record


def _print_table(record: Dict[str, Any]) -> None:
    print("")
    print("模型 %s    端点 %s" % (record["model"], record["endpoint"]))
    print("快回复段台词：%r" % record["spoken_preview"])
    print("%-16s %-6s %s" % ("请求形状", "状态", "错误"))
    for name, entry in record["variants"].items():
        print("%-16s %-6s %s" % (name, entry["status"], entry["error"] or "-"))
    print("")
    print("结论：%s" % record["verdict"])


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="NPC_FAST_ACK 真实端点验证")
    parser.add_argument("--out", default=str(_DEFAULT_OUT), help="结果 JSON 路径")
    parser.add_argument("--effort", default="high",
                        help="慢决策段思考档位（默认 high；给空串 = 按现有设置）")
    parser.add_argument("--timeout", type=float, default=120.0, help="单次请求超时（秒）")
    args = parser.parse_args(argv)

    settings = load_settings()
    if not settings["ready"]:
        print("LLM 配置不齐：%s —— 先在设置页配好模型 / 端点 / key 再跑"
              % "、".join(settings["missing"]) or "（未知缺项）")
        return 2

    effort = args.effort.strip() or None
    try:
        record = run(settings, out_path=Path(args.out),
                     effort=effort, timeout=args.timeout)
    except VerifyError as exc:
        print("中止：%s" % exc)
        return 1
    _print_table(record)
    print("结果已写 %s" % args.out)
    return 0 if "排除" in record["verdict"] or "通过" in record["verdict"] else 1


if __name__ == "__main__":
    sys.exit(main())
