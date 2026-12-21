"""协议 warnings 的统一形态与收集工具。

warning 形如 `{"code": str, "path": str, "message": str}`：
  · `code` —— 机器可读的告警代码（unknown_key / label_truncated / bound_ignored /
    action_result_mismatch …）
  · `path` —— 请求体里的位置（如 `actions[0].params.dish.minimum`、`events[0].label`；
    顶层键就是键名本身）
  · `message` —— 给人看的一句说明

总方向是「运行时宽容、开发期严格」：大脑对 mod 的小偏差尽量放行，并把偏差写进
响应里的 `warnings` 数组；`scripts/mod_selftest.py` 默认把非空 warnings 当失败，
开发期照样抓得到。

以 `x-` 开头的键是 mod 私有元数据（如 `x-category` / `x-cooldown`）：静默忽略、不告警。
"""
from __future__ import annotations

from typing import Any, Dict, Iterable, List

# 告警 code 常量（文档、测试与实现共用，避免各处手写字符串写歪）
CODE_UNKNOWN_KEY = "unknown_key"
CODE_LABEL_TRUNCATED = "label_truncated"
CODE_BOUND_IGNORED = "bound_ignored"
CODE_ACTION_RESULT_MISMATCH = "action_result_mismatch"


def make_warning(code: str, path: str, message: str) -> Dict[str, str]:
    """构造一条 warning（键序固定：code → path → message）。"""
    return {"code": code, "path": path, "message": message}


def is_private_key(key: Any) -> bool:
    """以 `x-` 开头的键是 mod 私有元数据：静默忽略、不告警。"""
    return isinstance(key, str) and key.startswith("x-")


def join_path(prefix: str, key: Any) -> str:
    """把键接到路径前缀后面：`actions[0]` + `foo` → `actions[0].foo`。"""
    key_text = str(key)
    return f"{prefix}.{key_text}" if prefix else key_text


def unknown_key_warnings(raw: Dict[str, Any], allowed: Iterable[str], *,
                         prefix: str = "", hint: str = "") -> List[Dict[str, str]]:
    """未知键 → 忽略 + 告警（code `unknown_key`）；`x-` 开头的键静默忽略。

    `raw` 的键序即告警顺序（dict 保序）；`prefix` 是所在位置的路径前缀；
    `hint` 附在 message 末尾（例如「允许的字段：…」），帮 mod 作者一眼改对。
    """
    allowed_set = set(allowed)
    out: List[Dict[str, str]] = []
    for key in raw:
        if key in allowed_set or is_private_key(key):
            continue
        message = f"未知键「{key}」已忽略"
        if hint:
            message += f"（{hint}）"
        out.append(make_warning(CODE_UNKNOWN_KEY, join_path(prefix, key), message))
    return out
