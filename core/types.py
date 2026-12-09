"""
LLM 数据类型 — 请求/响应管道的数据契约。

StreamChunk: LLM 流式响应的最小单位（provider → client → turn）
LLMResponse: LLM 非流式响应的封装（provider → client / 摘要等调用方）

放一起的理由：两者同属跨层数据契约；此前 LLMResponse 长在实现层
（core/client.py）里、抽象层（core/base.py）还要反向 import 它，层次是拧的。
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, List, Optional


@dataclass
class Usage:
    """一次调用的 token 用量（跨 provider 归一后的最小形状）。

    为什么要有它：两个 provider 的 usage 形状不同（OpenAI 是 SDK 对象、Anthropic 是
    自己拼的 `_Usage`），上层要记账就都得会读。这里只收记账真正需要的四个数，
    拿不到的一律 0 —— **0 表示"没拿到"，不是"用了 0 个"**，由调用方决定怎么展示。

    缓存字段（cache_read / cache_write）多数端点不返回，默认 0；真开了 prompt 缓存
    才会有值 —— 那时候成本估算要按缓存价算（比正价便宜得多）。
    """

    prompt_tokens: int = 0
    completion_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0

    @property
    def total_tokens(self) -> int:
        return self.prompt_tokens + self.completion_tokens

    @classmethod
    def from_any(cls, usage: Any) -> "Usage":
        """从各家形状里抠出四个数；认不出来 → 全 0（绝不抛异常）。

        认三种来源：
          · 本模块的 Usage（幂等）
          · OpenAI SDK 的 CompletionUsage（prompt_tokens / completion_tokens，
            缓存读在 prompt_tokens_details.cached_tokens）
          · Anthropic 的 usage 字典 / _Usage（input_tokens / output_tokens，
            缓存在 cache_read_input_tokens / cache_creation_input_tokens）
        """
        if usage is None:
            return cls()
        if isinstance(usage, cls):
            return usage

        def _int(value: Any) -> int:
            # 端点可能给 None / 字符串 / 浮点；一律尽力转 int，转不动算 0
            try:
                return max(0, int(value or 0))
            except (TypeError, ValueError):
                return 0

        # dict 与对象两路都取（Anthropic 走 dict，OpenAI 走 SDK 对象）
        def pick(*names: str) -> int:
            for name in names:
                if isinstance(usage, dict):
                    if name in usage:
                        return _int(usage.get(name))
                else:
                    value = getattr(usage, name, None)
                    if value is not None:
                        return _int(value)
            return 0

        prompt = pick("prompt_tokens", "input_tokens")
        completion = pick("completion_tokens", "output_tokens")

        # OpenAI 把缓存读放在 prompt_tokens_details.cached_tokens 里
        cache_read = pick("cache_read_input_tokens", "cache_read_tokens")
        cache_write = pick("cache_creation_input_tokens", "cache_write_tokens")
        if not cache_read:
            details = (usage.get("prompt_tokens_details") if isinstance(usage, dict)
                       else getattr(usage, "prompt_tokens_details", None))
            if details is not None:
                cached = (details.get("cached_tokens") if isinstance(details, dict)
                          else getattr(details, "cached_tokens", None))
                cache_read = _int(cached)

        return cls(prompt_tokens=prompt, completion_tokens=completion,
                   cache_read_tokens=cache_read, cache_write_tokens=cache_write)


@dataclass
class StreamChunk:
    """
    LLM 流式响应的单个 chunk。

    对应 OpenAI streaming API 的一个 delta:
      - content: 文本增量（空串 = 无文本，看 has_content）
      - reasoning: 思考增量 (DeepSeek: reasoning_content / OpenRouter: reasoning)
      - tool_call_delta: 工具调用增量 (None 表示无工具调用)
      - finish_reason: 终止原因 (最后一个 chunk 才有值)
      - usage: token 用量（**只在最后一个 chunk 有值**，其余为 None）

    使用示例:
      async for chunk in client.stream(messages):
          if chunk.has_content:
              print(chunk.content, end="", flush=True)
          if chunk.has_tool_call:
              ...
    """
    content: str = ""
    reasoning: str = ""              # 思考增量；带 tools 时 DeepSeek 要求原样回传
    tool_call_delta: Optional[Dict[str, Any]] = None
    finish_reason: Optional[str] = None
    model: str = ""
    index: int = 0  # chunk 序号
    # token 用量。流式下 usage 单独成一个尾帧（OpenAI 靠 stream_options.include_usage，
    # Anthropic 靠 message_start + message_delta），所以只有最后一块带值。
    usage: Optional[Usage] = None

    @property
    def has_content(self) -> bool:
        return bool(self.content)

    @property
    def has_tool_call(self) -> bool:
        return self.tool_call_delta is not None

    @property
    def has_reasoning(self) -> bool:
        return bool(self.reasoning)

    def __repr__(self) -> str:
        parts = []
        if self.has_content:
            parts.append(f"content={self.content[:40]}...")
        if self.has_reasoning:
            parts.append("reasoning=...")
        if self.has_tool_call:
            parts.append("tool_delta=...")
        if self.finish_reason:
            parts.append(f"finish={self.finish_reason}")
        if self.usage is not None:
            parts.append(f"usage={self.usage.total_tokens}t")
        return f"<StreamChunk [{self.index}] {' '.join(parts) or 'empty'}>"


class LLMResponse:
    """
    LLM 响应封装。

    属性:
      content: 文本内容
      tool_calls: OpenAI tool_call 对象列表
      finish_reason: "stop" | "tool_calls" | "length"
      model: 使用的模型名
      usage: token 用量统计
    """

    def __init__(self, content: str, tool_calls: List, finish_reason: str,
                 model: str, usage: Any, reasoning: str = ""):
        self.content = content
        self.tool_calls = tool_calls
        self.finish_reason = finish_reason
        self.model = model
        self.usage = usage
        self.reasoning = reasoning   # 思考可视化: 模型思考内容(无则空串)

    @property
    def has_tool_calls(self) -> bool:
        return len(self.tool_calls) > 0

    @property
    def is_stop(self) -> bool:
        return self.finish_reason == "stop"

    def __repr__(self) -> str:
        tc = f", {len(self.tool_calls)} tool_calls" if self.tool_calls else ""
        return f"<LLMResponse finish={self.finish_reason}{tc} content={self.content[:60]}...>"
