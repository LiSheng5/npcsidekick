"""协议版本与能力协商 —— 版本常量与版本号解析的单一来源。

本模块只放代码侧的版本口径：
  · `PROTOCOL_VERSION` —— 大脑当前说的协议版本（草案期带 `-draft` 后缀）
  · `PROTOCOL_MAJOR` —— 大脑协议主版本（由 PROTOCOL_VERSION 解析而来）
  · `parse_major()` —— 版本号取主版本；`1.0-draft` 这类非严格 semver 也能解析

版本策略（语义化版本、什么算破坏性变更）与协商规则见 `docs/spec/protocol.md`。
报到时 `protocol_version` 必填；解析不出或主版本不兼容由报到端点直接 400 拒绝。
"""
from __future__ import annotations

from typing import Any, Optional

# 草案期版本：不是严格 semver（带 -draft 后缀），主版本取第一个 "." 前的整数。
PROTOCOL_VERSION = "1.0-draft"


def parse_major(version: Any) -> Optional[int]:
    """版本号 → 主版本号（第一个 "." 之前的整数）；解析不出 → None。

    「1.0-draft」→ 1、「1」→ 1、「2.3.4」→ 2；
    非字符串 / 空串 / 「abc」/「v1.0」（带前缀）→ None。
    """
    if not isinstance(version, str):
        return None
    head = version.strip().split(".", 1)[0]
    if not head.isdigit():
        return None
    return int(head)


# 大脑自己的主版本（由 PROTOCOL_VERSION 派生，不另写死数字）。
PROTOCOL_MAJOR = parse_major(PROTOCOL_VERSION)
