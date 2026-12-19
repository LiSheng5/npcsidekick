"""
OpenAIProvider — OpenAI / DeepSeek / 任何 OpenAI 兼容 API 的 Provider 实现。

支持:
  - OpenAI 官方 API (api.openai.com)
  - DeepSeek API (api.deepseek.com)
  - 任何兼容 OpenAI chat/completions 格式的服务
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import re

from typing import Any, AsyncGenerator, Dict, List, Optional

from openai import OpenAI, AsyncOpenAI

from core.config_flags import env_flag, env_text
from core.logging_config import log
from core.settings import DEFAULT_MAX_TOKENS, DEFAULT_TEMPERATURE
from core.types import LLMResponse, StreamChunk, Usage
from core.base import ProviderProtocol
from core.vendor import dialect_of


# NPC_LLM_EXTRA_BODY 里允许直接覆盖的 SDK 具名参数（其余字段一律进 extra_body）
_TOP_LEVEL_KEYS = frozenset({
    "temperature", "top_p", "max_tokens", "max_completion_tokens",
    "presence_penalty", "frequency_penalty", "stop", "seed",
    "parallel_tool_calls", "tool_choice", "response_format", "user",
})

# 思考档位归一：DeepSeek 官方只认 none/low/high/max（minimal→low、medium/xhigh→high）；
# OpenAI 官方认 minimal/low/medium/high（max 归一到 high）。
_DEEPSEEK_EFFORT = {
    "minimal": "low", "low": "low", "medium": "high",
    "high": "high", "xhigh": "high", "max": "max",
}
_OPENAI_EFFORT = {
    "minimal": "minimal", "low": "low", "medium": "medium",
    "high": "high", "xhigh": "high", "max": "high",
}
_OFF_VALUES = frozenset({"off", "disabled", "none"})

# Qwen/DashScope 的思考档位翻译成「思考预算」（token 数）。
# 它不认 reasoning_effort，只认 thinking_budget 这个数值；档位越高预算越大。
# 上限压在 32768 —— DashScope 对超范围的 budget 会直接报错。
_QWEN_BUDGET = {
    "minimal": 1024, "low": 2048, "medium": 4096,
    "high": 8192, "xhigh": 16384, "max": 32768,
}

# Gemini 的 OpenAI 兼容层认 reasoning_effort，档位集合与 OpenAI 官方一致
_GEMINI_EFFORT = {
    "minimal": "low", "low": "low", "medium": "medium",
    "high": "high", "xhigh": "high", "max": "high",
}

# 请求超时（秒）：SDK 默认 600s，挂死的网关会一直占住回合（与 talk 60s 预算对齐）。
# 流式按"块间隔"计时，不是整段生成的总时长。
_REQUEST_TIMEOUT_S = 60.0


def _reasoning_text(payload: Any) -> str:
    """把各家的思考内容统一成纯文本（可能是 str / 对象 / 对象列表）。"""
    if not payload:
        return ""
    if isinstance(payload, str):
        return payload
    if isinstance(payload, (list, tuple)):
        return "".join(_reasoning_text(item) for item in payload)
    text = getattr(payload, "text", None)
    if isinstance(text, str):
        return text
    return str(payload)


def _message_reasoning(message: Any) -> str:
    """非流式 message 里的思考内容：OpenRouter: reasoning；DeepSeek: reasoning_content。"""
    for attr in ("reasoning", "reasoning_content"):
        value = getattr(message, attr, None)
        if value:
            return _reasoning_text(value)
    extra = getattr(message, "model_extra", None) or {}
    return _reasoning_text(extra.get("reasoning") or extra.get("reasoning_content"))


def _delta_reasoning(delta: Any) -> str:
    """流式 delta 里的思考增量（DeepSeek: reasoning_content，OpenRouter: reasoning）。"""
    if delta is None:
        return ""
    for attr in ("reasoning_content", "reasoning"):
        value = getattr(delta, attr, None)
        if value:
            return _reasoning_text(value)
    extra = getattr(delta, "model_extra", None) or {}
    return _reasoning_text(extra.get("reasoning_content") or extra.get("reasoning"))


class OpenAIProvider(ProviderProtocol):
    """
    OpenAI 兼容 API 的 Provider 实现。

    同一个类支持 OpenAI 和 DeepSeek — 区别仅在于 base_url 和 model_name。

    使用方式:
      # OpenAI
      provider = OpenAIProvider(
          api_key="sk-...", base_url="https://api.openai.com/v1", model="gpt-4",
      )
      # DeepSeek
      provider = OpenAIProvider(
          api_key="sk-...", base_url="https://api.deepseek.com", model="deepseek-v4-pro",
      )
    """

    def __init__(
        self,
        api_key: str,
        base_url: str,
        model: str,
        temperature: float = DEFAULT_TEMPERATURE,
        max_tokens: int = DEFAULT_MAX_TOKENS,
        reasoning_effort: str | None = None,
        extra_body: Optional[dict] = None,
        dialect: str = "",
    ):
        if not api_key:
            raise RuntimeError("API Key 不能为空")

        self._model = model
        self._temperature = temperature
        self._max_tokens = max_tokens
        self._reasoning_effort = reasoning_effort
        self._extra_body = extra_body or None
        self._base_url = base_url
        self._api_key = api_key
        # 直接构造时按 core/vendor 的单一口径现场判定方言
        self._dialect = dialect if dialect else dialect_of(model, base_url)

        # 同步客户端
        self._client = OpenAI(api_key=api_key, base_url=base_url,
                              timeout=_REQUEST_TIMEOUT_S)
        # 异步客户端 (惰性创建)
        self._async_client: Optional[AsyncOpenAI] = None

    def close(self) -> None:
        """释放 HTTP 连接池（换脑时调用，别等 GC）。

        同步实现：当前线程没有事件循环就自己关干净；有就交给循环收尾。
        """
        self._client.close()
        async_client, self._async_client = self._async_client, None
        if async_client is None:
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            asyncio.run(async_client.close())
        else:
            loop.create_task(async_client.close())

    # ── 协议接口实现（ProviderProtocol）────────────────────────────

    @property
    def model_name(self) -> str:
        return self._model

    def _thinking_params(self, re_value: str) -> dict:
        """把 reasoning_effort 档位翻译成请求体字段 —— **一律顶层，绝不互相嵌套**。

        DeepSeek 官方（Thinking Mode）要求 `reasoning_effort` 与 `thinking` 平级：
            {"model": ..., "reasoning_effort": "high",
             "thinking": {"type": "enabled"}}
        把 reasoning_effort 塞进 thinking 里是非法的（服务端可能 400 或静默忽略）。

        各家方言：
          DeepSeek / 兼容网关 : {"thinking": {"type": "enabled"}, "reasoning_effort": 值}
          OpenAI 官方         : {"reasoning_effort": 值}（没有 thinking 开关）
          OpenRouter          : {"reasoning": {"effort": 值, "exclude": False}}
          Zhipu GLM(<5.2)     : {"thinking": {"type": "enabled"}}（只支持开/关）
          off/disabled/none   : DeepSeek 系 → {"thinking": {"type": "disabled"}}；
                                OpenAI / OpenRouter → 不发（它们没有关闭开关）
        """
        val = str(re_value).lower()
        off = val in _OFF_VALUES

        if self._is_openrouter():
            if off:
                # OpenRouter 无显式关闭:不发 reasoning 参数即不回传思考
                return {}
            # OpenRouter effort 仅支持 low/medium/high; max 等高档位归一到 high
            effort = val if val in ("low", "medium", "high") else "high"
            return {"reasoning": {"effort": effort, "exclude": False}}

        if self._is_openai_official():
            # OpenAI 官方只有顶层 reasoning_effort（minimal/low/medium/high），
            # 既没有 thinking 开关，也没有"关闭思考"的参数
            return {} if off else {"reasoning_effort": _OPENAI_EFFORT.get(val, "medium")}

        if self._is_glm():
            if off:
                return {"thinking": {"type": "disabled"}}
            params: Dict[str, Any] = {"thinking": {"type": "enabled"}}
            if self._glm_supports_effort():
                params["reasoning_effort"] = _DEEPSEEK_EFFORT.get(val, "high")
            return params

        if self._is_qwen():
            # DashScope 兼容模式：只认 enable_thinking(bool) + thinking_budget(数值)。
            # 发 reasoning_effort 不会报错但也不会生效 —— 那是"看起来设了其实没设"，
            # 所以这里必须把档位换算成预算，而不是原样透传档位字符串。
            if off:
                return {"enable_thinking": False}
            return {"enable_thinking": True,
                    "thinking_budget": _QWEN_BUDGET.get(val, 4096)}

        if self._is_gemini():
            # 兼容层只认顶层 reasoning_effort，没有 thinking 开关，也没有关闭方法；
            # 原生 thinkingConfig 走的是另一个协议，不在这条路径上。
            return {} if off else {"reasoning_effort": _GEMINI_EFFORT.get(val, "high")}

        # DeepSeek 及 OpenAI 兼容网关：两个字段都在顶层
        if off:
            return {"thinking": {"type": "disabled"}}
        return {"thinking": {"type": "enabled"},
                "reasoning_effort": _DEEPSEEK_EFFORT.get(val, "high")}

    def _user_body(self) -> dict:
        """用户透传的请求体片段（环境变量 NPC_LLM_EXTRA_BODY，现读可热切）。

        各家方言（思考参数、长度参数名…）由用户自己填，这里不做模型画像；
        非法 JSON → 记一条 warning 后忽略，绝不因此打断对话。
        """
        merged: Dict[str, Any] = {}
        raw = env_text("NPC_LLM_EXTRA_BODY").strip()
        if raw:
            try:
                parsed = json.loads(raw)
            except json.JSONDecodeError:
                log.warning("llm_extra_body_bad_json", raw=raw[:120])
                parsed = None
            if isinstance(parsed, dict):
                merged.update(parsed)
            elif parsed is not None:
                log.warning("llm_extra_body_not_object", raw=raw[:120])
        if self._extra_body:
            merged.update(self._extra_body)
        return merged

    def _apply_extra_body(self, kwargs: dict) -> dict:
        """把透传片段合进请求参数：SDK 具名参数走顶层，其余进 extra_body。

        透传最后合并 —— 可覆盖这里自己拼的 thinking / 默认值。
        """
        user = self._user_body()
        if not user:
            return kwargs
        body = dict(kwargs.get("extra_body") or {})
        for key, value in user.items():
            if key in _TOP_LEVEL_KEYS:
                kwargs[key] = value
            else:
                body[key] = value
        if body:
            kwargs["extra_body"] = body
        return kwargs

    def _is_openrouter(self) -> bool:
        """OpenRouter 聚合端点:思考请求/响应字段与 DeepSeek 直连不同（方言见 core/vendor）。"""
        return self._dialect == "openrouter"

    def _is_openai_official(self) -> bool:
        """OpenAI 官方端点:只有顶层 reasoning_effort,不认 thinking / reasoning 包装。"""
        return self._dialect == "openai"

    def _is_glm(self) -> bool:
        return self._dialect == "zhipu"

    def _is_qwen(self) -> bool:
        """Qwen / DashScope 兼容模式 —— 思考参数是 enable_thinking + thinking_budget。"""
        return self._dialect == "qwen"

    def _is_gemini(self) -> bool:
        """Gemini 的 OpenAI 兼容层 —— 只认顶层 reasoning_effort（同 OpenAI 官方）。"""
        return self._dialect == "gemini"

    def _is_deepseek(self) -> bool:
        """DeepSeek（直连或其代理/网关）—— 带 tools 时 reasoning_content 必须回传。

        OpenRouter 即使跑的是 deepseek/* 模型也走它自己的 reasoning 协议，
        别把 DeepSeek 直连的 reasoning_content 塞过去。
        """
        return self._dialect == "deepseek"

    @property
    def replays_reasoning_content(self) -> bool:
        """是否必须把 assistant 的 reasoning_content 随消息回传。

        DeepSeek 官方硬要求：请求里带 `tools` 时，历史每一轮 assistant 的
        reasoning_content 都要原样回传，缺了直接 400。其它家（OpenAI/OpenRouter）
        没有这个字段，别把未知字段塞给它们。
        """
        return self._is_deepseek()

    def _glm_supports_effort(self) -> bool:
        """GLM 系列仅在 5.2 及以上支持 reasoning_effort 分级思考。

        版本按 `(major, minor)` 元组比较 —— 别当小数：glm-5.10 是 5.10 > 5.2，
        float("5.10")=5.1 会把新版误判成不支持。
        """
        m = self._model.lower()
        if "glm" not in m:
            return True
        mm = re.search(r"glm[-_]?(\d+)(?:\.(\d+))?", m)
        if not mm:
            return True
        return (int(mm.group(1)), int(mm.group(2) or 0)) >= (5, 2)

    def _build_kwargs(self, messages: List[Dict[str, Any]],
                      tools: Optional[List[dict]] = None,
                      tool_choice: str = "auto",
                      temperature: Optional[float] = None,
                      max_tokens: Optional[int] = None,
                      reasoning_effort: str | None = None,
                      response_format: Optional[dict] = None,
                      stream: bool = False) -> dict:
        """拼 chat.completions.create 的请求参数（chat 与 stream 共用这一段）。

        reasoning_effort -> 各家顶层字段（见 _thinking_params；extra_body 的上层键
        就是 HTTP 请求体的顶层键，不会被再包一层）
          off/disabled/none -> DeepSeek 系 {thinking:{type:disabled}}；OpenAI/OpenRouter 不发
          deepseek/兼容网关 -> {thinking:{type:enabled}, reasoning_effort:值}
          openai 官方       -> {reasoning_effort:值}
          zhipu GLM(<5.2)   -> {thinking:{type:enabled}} (仅支持开/关)
          None -> 不指定(服务端默认)
        用户透传（NPC_LLM_EXTRA_BODY）最后合并，可覆盖上面拼好的思考参数。
        """
        # 显式标 Dict[str, Any]：不标的话 pyright 会从这四个初值推断出窄联合类型
        # （str | List[...] | float | int），后面塞 stream_options / extra_body 这些
        # dict 值就全报错 —— 而这些键本来就是 SDK 的异构参数表。
        kwargs: Dict[str, Any] = dict(
            model=self._model,
            messages=messages,
            temperature=temperature if temperature is not None else self._temperature,
            max_tokens=max_tokens if max_tokens is not None else self._max_tokens,
        )
        if stream:
            kwargs["stream"] = True
            kwargs["stream_options"] = {"include_usage": True}
        if tools:
            kwargs["tools"] = tools
            kwargs["tool_choice"] = tool_choice
        if response_format:
            kwargs["response_format"] = response_format
        _re = reasoning_effort if reasoning_effort is not None else self._reasoning_effort
        if _re:
            kwargs["extra_body"] = self._thinking_params(_re)
        self._apply_cache_key(kwargs, messages, tools)
        return self._apply_extra_body(kwargs)

    # ── Prompt 缓存 ───────────────────────────────────────────

    def _apply_cache_key(self, kwargs: Dict[str, Any], messages: List[Dict[str, Any]],
                         tools: Optional[List[dict]]) -> None:
        """加 prompt_cache_key，提高 OpenAI 自动缓存的路由粘性（原地改 kwargs）。

        OpenAI 的 prompt 缓存是**自动**的：前缀一致且够长（1024 token 起）就缓存，
        不需要任何标记。这里加的 key 只影响路由 —— 让相同前缀的请求更可能落到
        同一台机器复用 KV 状态（官方案例：命中率 60% → 87%）。不发 key 缓存照样工作。

        key 的粒度：**模型 + 端点 + system 前缀的哈希**。同一角色卡的对话共享一个 key，
        不同角色卡分开 —— 这样一个 NPC 的对话不会跟另一个 NPC 抢同一个 15 RPM 配额。

        只在 OpenAI 官方端点发（dialect == openai）：自建代理 / 其它兼容层不认这个
        字段，发过去可能 400。开关 NPC_PROMPT_CACHE=0 可整体关掉。
        """
        if not self._is_openai_official():
            return
        if not env_flag("NPC_PROMPT_CACHE", True):
            return

        # 只取 system 消息做指纹：它是提示词里唯一逐回合稳定的部分
        system = "\n".join(
            str(m.get("content") or "") for m in messages
            if str(m.get("role")) == "system")
        if not system:
            return                      # 没有稳定前缀就没有分组意义
        digest = hashlib.sha256(
            f"{self._base_url}|{self._model}|{system}".encode("utf-8")).hexdigest()[:16]
        kwargs["extra_body"] = {**(kwargs.get("extra_body") or {}),
                                "prompt_cache_key": f"npc-{digest}"}

    def chat(
        self,
        messages: List[Dict[str, Any]],
        tools: Optional[List[dict]] = None,
        tool_choice: str = "auto",
        temperature: Optional[float] = None,
        max_tokens: Optional[int] = None,
        response_format: Optional[dict] = None,
        reasoning_effort: str | None = None,
    ) -> LLMResponse:
        """同步非流式对话。"""
        kwargs = self._build_kwargs(messages, tools, tool_choice, temperature,
                                    max_tokens, reasoning_effort,
                                    response_format=response_format)

        completion = self._client.chat.completions.create(**kwargs)
        choice = completion.choices[0]

        # 思考可视化: 兼容 OpenRouter/DeepSeek 的思考内容字段
        # (OpenRouter: message.reasoning / reasoning_details; DeepSeek: message.reasoning_content)
        reasoning = _message_reasoning(choice.message)

        return LLMResponse(
            content=choice.message.content or "",
            tool_calls=list(choice.message.tool_calls) if choice.message.tool_calls else [],
            finish_reason=choice.finish_reason,
            model=completion.model,
            usage=completion.usage,
            reasoning=reasoning,
        )

    async def stream(
        self,
        messages: List[Dict[str, Any]],
        tools: Optional[List[dict]] = None,
        tool_choice: str = "auto",
        temperature: Optional[float] = None,
        max_tokens: Optional[int] = None,
        reasoning_effort: str | None = None,
    ) -> AsyncGenerator[StreamChunk, None]:
        """异步流式对话。"""
        if self._async_client is None:
            self._async_client = AsyncOpenAI(
                api_key=self._api_key,
                base_url=self._base_url,
                timeout=_REQUEST_TIMEOUT_S,
            )

        kwargs = self._build_kwargs(messages, tools, tool_choice, temperature,
                                    max_tokens, reasoning_effort, stream=True)

        stream_response = await self._async_client.chat.completions.create(**kwargs)

        chunk_index = 0
        usage: Optional[Usage] = None
        async for event in stream_response:
            # usage 的落点各家不同，两种都要接住：
            #   · 单独一帧：choices 为空、只有 usage（OpenAI / OpenRouter 的 include_usage 约定）
            #   · 挂在最后一个带 choices 的帧上（DeepSeek 实测如此：finish_reason=stop 那一帧）
            # 以前只在「choices 为空」时取 usage，DeepSeek 的尾帧带着 choices 就被整帧漏掉，
            # 账本一条都记不上。有 choices 的帧取完 usage 还要继续往下吐 delta。
            if getattr(event, "usage", None) is not None:
                usage = Usage.from_any(event.usage)
                if not event.choices:
                    continue

            choice = event.choices[0] if event.choices else None

            if choice is None:
                continue  # 其它没有 choices 的帧

            finish_reason = choice.finish_reason
            delta = choice.delta if choice.delta else None

            if delta is None and finish_reason is None:
                continue

            content = (delta.content or "") if delta else ""
            # 思考增量：DeepSeek 走 reasoning_content，OpenRouter 走 reasoning。
            # 带 tools 时 DeepSeek 要求把 CoT 原样回传，所以不能在这里丢掉。
            reasoning = _delta_reasoning(delta)

            # 并行工具调用在一个 delta 里带多段 tool_calls —— 逐个产出；
            # 只取 [0] 会把其余调用整段丢掉（并行动作丢一半，还拼不回来）
            tool_deltas: List[Optional[Dict[str, Any]]] = [None]
            if delta is not None and delta.tool_calls:
                tool_deltas = [{
                    "index": getattr(tc, "index", 0),
                    "id": getattr(tc, "id", None),
                    "function_name": getattr(tc.function, "name", None) if tc.function else None,
                    "function_arguments": getattr(tc.function, "arguments", None) if tc.function else None,
                } for tc in delta.tool_calls]

            for pos, tool_call_delta in enumerate(tool_deltas):
                chunk_index += 1
                yield StreamChunk(
                    content=content if pos == 0 else "",
                    reasoning=reasoning if pos == 0 else "",
                    tool_call_delta=tool_call_delta,
                    finish_reason=finish_reason if pos == 0 else None,
                    model=event.model,
                    index=chunk_index,
                )

        # 循环里拿到过 usage（不管是单独的尾帧还是挂在 finish 帧上）就补一帧带出去
        # —— 上层按「带 usage 的 chunk」记账。端点不支持 include_usage 时 usage 是 None，
        # 这一帧就不发（上层按"没拿到"处理）。
        if usage is not None:
            chunk_index += 1
            yield StreamChunk(model=self._model, index=chunk_index, usage=usage)

    # ── 便捷方法 ─────────────────────────────────────────

    def chat_with_structured_output(
        self,
        messages: List[Dict[str, str]],
        tools: List[dict],
    ) -> LLMResponse:
        """强制返回工具调用 (或文本)。"""
        return self.chat(messages, tools=tools, tool_choice="auto")

    @property
    def base_url(self) -> str:
        return self._base_url

    def __repr__(self) -> str:
        return f"<OpenAIProvider model={self._model} base_url={self._base_url}>"
