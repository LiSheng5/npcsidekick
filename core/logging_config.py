"""
结构化日志配置 — 基于 structlog + Rich 渲染。

使用:
  from core.logging_config import log, configure_logging
  configure_logging(level="INFO", mode="console")
  configure_logging(level="WARNING", mode="json")

  log.info("turn_done", npc_id="cang", rounds=2)
"""

from __future__ import annotations

import logging
import sys
from typing import Any, Optional, cast

import structlog

# Windows 下确保 stdout 使用 UTF-8（stdout 可能被重定向成不支持 reconfigure 的对象）
if sys.platform == "win32" and hasattr(sys.stdout, "reconfigure"):
    # cast：hasattr 已经确认过 reconfigure 存在，但 pyright 不做 hasattr 收窄
    # （sys.stdout 的声明类型是 TextIO，没有 reconfigure —— 那是 TextIOWrapper 的）。
    # 守卫本身是对的（重定向到管道/文件时可能真没有），这里只是把意图告诉检查器。
    cast(Any, sys.stdout).reconfigure(encoding="utf-8")


# ── 共享处理器 ─────────────────────────────────────


def _add_component(_, __, event_dict: dict) -> dict:
    """确保 event_dict 中有 component 字段。"""
    if "component" not in event_dict:
        event_dict["component"] = "agent"
    return event_dict


def _rename_event_to_message(_, __, event_dict: dict) -> dict:
    """将 event 字段重命名为 message (标准日志字段)。"""
    if "event" in event_dict:
        event_dict["message"] = event_dict.pop("event")
    return event_dict


_shared_processors = [
    structlog.stdlib.add_log_level,
    structlog.stdlib.add_logger_name,
    structlog.processors.TimeStamper(fmt="iso"),
    _add_component,
    _rename_event_to_message,
]


# ── 日志配置 ─────────────────────────────────


def configure_logging(
    level: str = "INFO",
    mode: str = "console",
    log_file: Optional[str] = None,
) -> None:
    """
    配置 structlog。

    Args:
      level: 日志级别 (DEBUG / INFO / WARNING / ERROR)
      mode: "console" — Rich 渲染, 适合开发
            "json"   — JSON 输出, 适合生产
            "test"   — 无颜色控制台输出（ConsoleRenderer colors=False）, 适合测试/管道
      log_file: 可选的日志文件路径
    """
    # 显式配置优先：置位后 _LazyLogger 不会再用默认值覆盖掉这里的设置
    _LazyLogger._configured = True

    # ── 标准库日志桥接 ─────────────────────────────────
    logging.basicConfig(
        format="%(message)s",
        stream=sys.stdout,
        level=getattr(logging, level.upper(), logging.INFO),
    )

    # 抑制 noisy 第三方库
    for noisy in ("httpx", "openai", "urllib3"):
        logging.getLogger(noisy).setLevel(logging.WARNING)

    # ── 选择渲染器 ─────────────────────────────────────
    if mode == "json":
        renderer = structlog.processors.JSONRenderer(ensure_ascii=False)
    elif mode == "test":
        renderer = structlog.dev.ConsoleRenderer(colors=False)
    else:
        renderer = structlog.dev.ConsoleRenderer(colors=True)

    processors = _shared_processors + [
        structlog.stdlib.PositionalArgumentsFormatter(),
        structlog.processors.StackInfoRenderer(),
        structlog.processors.format_exc_info,
        structlog.processors.UnicodeDecoder(),
        renderer,
    ]

    structlog.configure(
        processors=processors,
        context_class=dict,
        logger_factory=structlog.stdlib.LoggerFactory(),
        wrapper_class=structlog.stdlib.BoundLogger,
        cache_logger_on_first_use=True,
    )

    if log_file:
        file_handler = logging.FileHandler(log_file, encoding="utf-8")
        file_handler.setLevel(logging.DEBUG)
        file_handler.setFormatter(logging.Formatter("%(message)s"))
        logging.getLogger().addHandler(file_handler)


def get_logger(name: str = "agent") -> structlog.stdlib.BoundLogger:
    """获取绑定组件名的 logger。"""
    return structlog.get_logger(name).bind(component=name)


# ── 默认 logger（无需显式配置）──────────────
# 首次使用 log 时 _LazyLogger 会自动以 INFO/console 配置；
# 需要别的级别 / 输出模式，请先显式调用 configure_logging()。


class _LazyLogger:
    """延迟初始化 — 如果未调用 configure_logging(), 使用合理默认值。"""
    _configured = False

    def __getattr__(self, name):
        if not _LazyLogger._configured:
            configure_logging(level="INFO", mode="console")
            _LazyLogger._configured = True
        return getattr(structlog.get_logger("agent"), name)


log: structlog.stdlib.BoundLogger = _LazyLogger()  # type: ignore[assignment]
