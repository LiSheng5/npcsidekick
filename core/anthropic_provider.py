"""
AnthropicProvider — Claude 原生 Messages API 的 Provider 实现。

为什么不能复用 OpenAIProvider（一句话）:
  Anthropic 的 Messages API 与 OpenAI chat/completions 不是同一套协议 ——
  system 是**顶层参数**而不是一条消息、正文与工具调用是 content block 数组、
  工具定义是 {name, input_schema}、工具结果是"user 消息里的 tool_result 块"、
  流式事件是 message_start / content_block_delta / message_delta 这一套。
  拿 OpenAI 兼容层去接 api.anthropic.com，拿到的是 404（没有 /chat/completions），
  所以这里单独做协议转换；对上层仍然只暴露 ProviderProtocol，turn / client 不用改。

与 OpenAI 路径的边界（重要）:
  只有**原生 Anthropic 端点**走这里（api.anthropic.com，或 URL 里含 anthropic 的
  自建/代理端点，判定见 core/vendor.is_anthropic_native）。用户显式配了 OpenRouter、
  自建网关、其它兼容层 → 仍旧走 OpenAIProvider —— 那边用 anthropic/claude-* 这种
  模型名是通的，不能因为模型名像 Claude 就改路由。

思考档位:
  Anthropic 没有"档位名"，只有 thinking.budget_tokens（给多少预算）。档位按
  _THINKING_BUDGET 换算成预算；开思考时 temperature 不能发（只能是 1），
  且带工具时必须把上一轮的思考块（含 signature）原样回传，否则 400 ——
  块只在本进程内存着，取不到时这一次就干脆不开思考（见 _thinking_available）。

不引 anthropic SDK:
  协议本身只是"POST 一次 + 读 SSE 行"，httpx 已是项目依赖；少一个要跟版本的包。
"""

from __future__ import annotations

import hashlib
import json
import re
import uuid
from typing import Any, AsyncGenerator, AsyncIterator, Dict, List, Optional

import httpx

from core.base import ProviderProtocol
from core.config_flags import env_flag, env_text
from core.logging_config import log
from core.settings import DEFAULT_MAX_TOKENS, DEFAULT_TEMPERATURE
from core.types import LLMResponse, StreamChunk, Usage

# Anthropic 要求显式声明协议版本；不带头会 400（不是可选参数的默认值）
ANTHROPIC_VERSION = "2023-06-01"

# 请求超时（秒）：与 OpenAIProvider 同口径，流式按"块间隔"计时
_REQUEST_TIMEOUT_S = 60.0

# 工具名合规：Anthropic 只认 [A-Za-z0-9_-]{1,64}（中文动作名直接发会 400）
_NAME_OK = re.compile(r"^[A-Za-z0-9_-]{1,64}$")

# 思考档位 → 思考预算（token）。Anthropic 只有这一个旋钮，没有档位名
_THINKING_BUDGET = {
    "minimal": 1024, "low": 2048, "medium": 4096,
    "high": 8192, "xhigh": 16384, "max": 32768,
}
_OFF_VALUES = frozenset({"off", "disabled", "none"})

# 开思考时 max_tokens 必须**严格大于** budget（Anthropic 硬校验），
# 所以预算要给正文留出这么多 token，压不到就干脆不开
_MIN_ANSWER_TOKENS = 1024
_MIN_BUDGET = 1024

# stop_reason → OpenAI 口径的 finish_reason（上层只认 stop / tool_calls / length）
_FINISH = {
    "end_turn": "stop",
    "stop_sequence": "stop",
    "tool_use": "tool_calls",
    "max_tokens": "length",
    "refusal": "stop",
    "pause_turn": "stop",
}

# 思考块按 tool_use id 缓存的上限：工具轮很短，超了说明是很久以前的块，
# 已经不可能再被回传（整表清空比按 LRU 维护更简单，也不会漏）
_THINKING_CACHE_MAX = 64


class AnthropicError(RuntimeError):
    """Anthropic 调用失败。

    `status_code` 供 core.client 的宽判别决定要不要补试（429 / 5xx）。
    """

    def __init__(self, message: str, status_code: Optional[int] = None):
        super().__init__(message)
        self.status_code = status_code


class AnthropicConnectionError(AnthropicError):
    """连不上端点（DNS / 超时 / 断连）—— 类名带 connection，会被当作可补试。"""


# ── 无状态小工具 ─────────────────────────────────────────


def _text_of(content: Any) -> str:
    """消息 content → 纯文本。

    本项目只产文本，但 content 也可能是 OpenAI 的多段数组（历史/外部注入），
    这里只取 text 段，图片之类直接丢掉（Anthropic 那套块格式由本模块自己拼）。
    """
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if isinstance(content, (list, tuple)):
        parts: List[str] = []
        for part in content:
            if isinstance(part, str):
                parts.append(part)
            elif isinstance(part, dict) and part.get("type") == "text":
                parts.append(str(part.get("text") or ""))
        return "".join(parts)
    return str(content)


def _json_args(raw: Any) -> dict:
    """工具参数 → dict（模型吐的可能是 JSON 字符串，也可能已经是对象）。"""
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str) and raw.strip():
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError:
            return {}
        return parsed if isinstance(parsed, dict) else {}
    return {}


def _error_text(status: int, body: str) -> str:
    """错误体压成一行：`{"error": {"message": ...}}` → 那句 message。"""
    detail = ""
    try:
        parsed = json.loads(body or "")
    except (json.JSONDecodeError, TypeError):
        parsed = None
    if isinstance(parsed, dict):
        err = parsed.get("error")
        if isinstance(err, dict):
            detail = str(err.get("message") or err.get("type") or "")
        elif err:
            detail = str(err)
        if not detail:
            detail = str(parsed.get("message") or "")
    return f"Anthropic 请求失败（HTTP {status}）：{detail or (body or '').strip()[:160]}"


def _thinking_rejected(exc: AnthropicError, body: dict) -> bool:
    """这个 400 是不是"端点不认思考参数"？是的话调用方会去掉思考重发一次。

    各家 Claude 模型/网关对 extended thinking 的支持面不一致（老模型不支持、
    部分代理不认 budget_tokens），报错文案里一定带 thinking —— 用文案当判据，
    比维护一张"哪些模型支持思考"的名单可靠（名单一定会过期）。
    """
    if exc.status_code != 400 or not body.get("thinking"):
        return False
    return "thinking" in str(exc).lower()


def _cache_rejected(exc: AnthropicError, body: dict) -> bool:
    """这个 400 是不是"端点不认缓存标记"？是的话调用方会去掉标记重发一次。

    与 _thinking_rejected 同一套思路：按报错文案判据，比维护"哪些端点支持缓存"
    的名单可靠（名单一定会过期）。自建 Anthropic 兼容代理、部分云厂商代理不认
    cache_control，报错里一定带 cache_control 或 cache breakpoint 字样。
    """
    if exc.status_code != 400 or not _has_cache_marks(body):
        return False
    text = str(exc).lower()
    return ("cache_control" in text or "cache breakpoint" in text
            or "cache control" in text)


def _has_cache_marks(body: dict) -> bool:
    """请求体里有没有我们打的缓存标记（顶层 / system / tools 任一处）。"""
    if not isinstance(body, dict):
        return False
    if "cache_control" in body:
        return True
    for block in body.get("system") or []:
        if isinstance(block, dict) and "cache_control" in block:
            return True
    for tool in body.get("tools") or []:
        if isinstance(tool, dict) and "cache_control" in tool:
            return True
    return False


def _strip_cache_marks(body: dict) -> dict:
    """去掉请求体里所有缓存标记（端点不认时的重发用）。

    system 要退回字符串形状 —— 不认 cache_control 的端点通常也不认 block 数组形式的
    system（那是缓存功能引入的），退回字符串最保险。
    """
    out = {k: v for k, v in body.items() if k != "cache_control"}

    system = out.get("system")
    if isinstance(system, list):
        texts = [str(b.get("text") or "") for b in system
                 if isinstance(b, dict) and b.get("type") == "text"]
        cleaned = [{k: v for k, v in b.items() if k != "cache_control"}
                   for b in system if isinstance(b, dict)]
        # 只有单块且是纯文本时退回字符串（与未开启缓存时完全一致）
        if len(cleaned) == 1 and cleaned[0].get("type") == "text":
            out["system"] = "".join(texts)
        else:
            out["system"] = cleaned

    tools = out.get("tools")
    if isinstance(tools, list):
        out["tools"] = [{k: v for k, v in t.items() if k != "cache_control"}
                        if isinstance(t, dict) else t for t in tools]
    return out


async def _sse_events(lines: AsyncIterator[str]) -> AsyncGenerator[dict, None]:
    """SSE 行流 → 事件对象（只解析 `data:` 的 JSON）。

    事件类型在 data 的 `type` 字段里，`event:` 行是重复信息，不靠它分发
    （少一个会跟丢的游标）；`[DONE]` / 心跳 / 半截 JSON 一律跳过 ——
    宁可少认一条事件，也不能因为一条坏行把整段流打断。
    """
    async for line in lines:
        text = (line or "").strip()
        if not text.startswith("data:"):
            continue
        raw = text[len("data:"):].strip()
        if not raw or raw == "[DONE]":
            continue
        try:
            event = json.loads(raw)
        except json.JSONDecodeError:
            continue
        if isinstance(event, dict):
            yield event


class _Function:
    """OpenAI tool_call.function 的最小形状（caller 只读 name / arguments）。"""

    def __init__(self, name: str, arguments: str):
        self.name = name
        self.arguments = arguments


class _ToolCall:
    """OpenAI tool_call 的最小形状：id / type / function。"""

    def __init__(self, call_id: str, name: str, arguments: str):
        self.id = call_id
        self.type = "function"
        self.function = _Function(name, arguments)


class _Usage:
    """OpenAI 风格的 usage（上层只做展示/记账，字段名对齐 prompt/completion）。"""

    def __init__(self, prompt_tokens: Any = 0, completion_tokens: Any = 0):
        # 收 Any 而非 int：调用方传的是 `usage.get("input_tokens")`，端点不返回
        # usage 时就是 None。None 由下面的 `or 0` 兜住 —— 行为与标 int 时完全一致，
        # 只是不再骗类型检查器说「这里一定是 int」。
        self.prompt_tokens = int(prompt_tokens or 0)
        self.completion_tokens = int(completion_tokens or 0)
        self.total_tokens = self.prompt_tokens + self.completion_tokens


class AnthropicProvider(ProviderProtocol):
    """Claude（Anthropic Messages API）的 Provider 实现。

    使用方式:
      provider = AnthropicProvider(
          api_key="sk-ant-...", base_url="https://api.anthropic.com",
          model="claude-sonnet-4-5",
      )
    也可以在 base_url 里带 /v1（照 OpenAI 习惯填的），_url() 会自己避重。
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
    ):
        if not api_key:
            raise RuntimeError("API Key 不能为空")

        self._api_key = api_key
        self._base_url = (base_url or "https://api.anthropic.com").rstrip("/")
        self._model = model
        self._temperature = temperature
        self._max_tokens = max_tokens
        self._reasoning_effort = reasoning_effort
        self._extra_body = extra_body or None

        # tool_use id → 这一轮 assistant 的思考块（含 signature）。
        # 只存内存：带工具时 Anthropic 要求原样回传，进程重启后取不到就不开思考。
        self._thinking_by_call: Dict[str, List[dict]] = {}
        # 别名 → 原始工具名（中文动作名合规化之后，响应里要映射回原名）
        self._tool_alias: Dict[str, str] = {}

    # ── 协议接口实现（ProviderProtocol）────────────────────────────

    @property
    def model_name(self) -> str:
        return self._model

    @property
    def base_url(self) -> str:
        return self._base_url

    def close(self) -> None:
        """无长连接可关：每个请求现开现关 httpx 客户端（见 _post / _events）。"""
        return None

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
        """同步非流式对话（摘要 / 评测这类一次性调用；对话主链路走 stream）。"""
        body = self._payload(messages, tools, tool_choice, temperature,
                             max_tokens, reasoning_effort, stream=False)
        try:
            data = self._post(body)
        except AnthropicError as exc:
            if _thinking_rejected(exc, body):
                # 该模型/网关不认思考参数 → 去掉思考重发一次（否则每轮都 400）
                log.warning("anthropic_thinking_rejected", model=self._model,
                            error=str(exc)[:160])
                body = self._payload(messages, tools, tool_choice, temperature,
                                     max_tokens, reasoning_effort, stream=False,
                                     force_no_thinking=True)
                data = self._post(body)
            elif _cache_rejected(exc, body):
                # 该端点不认缓存标记（自建代理 / 部分云厂商代理）→ 去掉标记重发。
                # 自动降级，用户不必手动关 NPC_PROMPT_CACHE。
                log.warning("anthropic_cache_rejected", model=self._model,
                            error=str(exc)[:160],
                            hint="该端点不支持 prompt 缓存；可设 NPC_PROMPT_CACHE=0 关掉重试")
                body = _strip_cache_marks(body)
                data = self._post(body)
            else:
                raise

        content: List[str] = []
        reasoning: List[str] = []
        calls: List[_ToolCall] = []
        thinking_blocks: List[dict] = []
        for block in data.get("content") or []:
            if not isinstance(block, dict):
                continue
            kind = block.get("type")
            if kind == "text":
                content.append(str(block.get("text") or ""))
            elif kind == "thinking":
                reasoning.append(str(block.get("thinking") or ""))
                thinking_blocks.append(block)      # 原样留着，可能要给工具轮回传
            elif kind == "redacted_thinking":
                thinking_blocks.append(block)      # 加密思考块同样要原样回传
            elif kind == "tool_use":
                calls.append(_ToolCall(
                    str(block.get("id") or ""),
                    self._real_name(str(block.get("name") or "")),
                    json.dumps(block.get("input") or {}, ensure_ascii=False),
                ))

        if body.get("thinking"):
            self._remember_thinking(thinking_blocks, [c.id for c in calls])

        usage = data.get("usage") or {}
        return LLMResponse(
            content="".join(content),
            tool_calls=calls,
            finish_reason=_FINISH.get(str(data.get("stop_reason") or ""), "stop"),
            model=str(data.get("model") or self._model),
            usage=_Usage(usage.get("input_tokens"), usage.get("output_tokens")),
            reasoning="".join(reasoning),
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
        """异步流式对话：转成 StreamChunk（content / reasoning / tool_call_delta）。"""
        body = self._payload(messages, tools, tool_choice, temperature,
                             max_tokens, reasoning_effort, stream=True)

        emitted = False
        try:
            async for chunk in self._chunks(body):
                emitted = True
                yield chunk
            return
        except AnthropicError as exc:
            # 已经吐过内容就不能重来（台词会重复一遍）；
            # 只有"思考参数被拒"或"缓存标记被拒"才值得重发，且都只在首包之前。
            if emitted:
                raise
            if _thinking_rejected(exc, body):
                log.warning("anthropic_thinking_rejected", model=self._model, stream=True,
                            error="端点不接受思考参数，去掉后重发一次")
                body = self._payload(messages, tools, tool_choice, temperature,
                                     max_tokens, reasoning_effort, stream=True,
                                     force_no_thinking=True)
            elif _cache_rejected(exc, body):
                log.warning("anthropic_cache_rejected", model=self._model, stream=True,
                            error="端点不接受缓存标记，去掉后重发一次",
                            hint="可设 NPC_PROMPT_CACHE=0 关掉重试")
                body = _strip_cache_marks(body)
            else:
                raise
        async for chunk in self._chunks(body):
            yield chunk

    async def _chunks(self, body: dict) -> AsyncGenerator[StreamChunk, None]:
        """一次流式请求 → StreamChunk 序列（SSE 事件到本项目 chunk 的映射）。"""
        chunk_index = 0
        model = self._model
        finish = "stop"
        # usage 分两处到：message_start 带 input_tokens（+缓存），message_delta 带
        # 累计的 output_tokens。分开攒，最后合成一个 Usage 跟着终止帧发出去。
        usage_in: Dict[str, Any] = {}
        usage_out: Dict[str, Any] = {}
        # 按 content block 序号攒思考块：Anthropic 的思考是"块内增量"，signature
        # 单独一条 delta 才到，拼齐了才能回传
        open_thinking: Dict[int, dict] = {}
        message_thinking: List[dict] = []
        tool_ids: List[str] = []

        async for event in self._events(body):
            kind = str(event.get("type") or "")

            if kind == "message_start":
                message = event.get("message") or {}
                model = str(message.get("model") or model)
                usage_in = dict(message.get("usage") or {})
                continue

            if kind == "error":
                # 流已经建立后才报的错（过载/参数非法）—— 抛出去交给上层补试/降级
                raise AnthropicError(_error_text(200, json.dumps(event, ensure_ascii=False)))

            if kind == "content_block_start":
                block = event.get("content_block") or {}
                index = int(event.get("index") or 0)
                btype = block.get("type")
                if btype == "thinking":
                    open_thinking[index] = {"type": "thinking",
                                            "thinking": "", "signature": ""}
                elif btype == "redacted_thinking":
                    message_thinking.append(block)
                elif btype == "tool_use":
                    call_id = str(block.get("id") or "")
                    tool_ids.append(call_id)
                    chunk_index += 1
                    # 名字只发一次：_ToolCallBuffer 是按字符串**拼接**的
                    yield StreamChunk(tool_call_delta={
                        "index": index,
                        "id": call_id,
                        "function_name": self._real_name(str(block.get("name") or "")),
                        "function_arguments": "",
                    }, model=model, index=chunk_index)
                continue

            if kind == "content_block_delta":
                delta = event.get("delta") or {}
                dtype = str(delta.get("type") or "")
                index = int(event.get("index") or 0)
                if dtype == "text_delta" and delta.get("text"):
                    chunk_index += 1
                    yield StreamChunk(content=str(delta["text"]), model=model,
                                      index=chunk_index)
                elif dtype == "thinking_delta" and delta.get("thinking"):
                    piece = str(delta["thinking"])
                    if index in open_thinking:
                        open_thinking[index]["thinking"] += piece
                    chunk_index += 1
                    yield StreamChunk(reasoning=piece, model=model, index=chunk_index)
                elif dtype == "signature_delta":
                    if index in open_thinking:
                        open_thinking[index]["signature"] += str(delta.get("signature") or "")
                elif dtype == "input_json_delta" and delta.get("partial_json"):
                    # 参数是逐片 JSON 文本，按块序号累加到同一个工具调用上
                    chunk_index += 1
                    yield StreamChunk(tool_call_delta={
                        "index": index,
                        "function_arguments": str(delta["partial_json"]),
                    }, model=model, index=chunk_index)
                continue

            if kind == "content_block_stop":
                block = open_thinking.pop(int(event.get("index") or 0), None)
                if block is not None:
                    message_thinking.append(block)
                continue

            if kind == "message_delta":
                delta_obj = event.get("delta") or {}
                stop = delta_obj.get("stop_reason")
                if stop:
                    finish = _FINISH.get(str(stop), finish)
                # output_tokens 是累计值，最后一次 message_delta 才是终值
                if event.get("usage"):
                    usage_out = dict(event["usage"])
                continue

            # ping / message_stop / 未知事件：不产出 chunk

        if body.get("thinking"):
            self._remember_thinking(message_thinking, tool_ids)
        # 终止原因单独一帧（OpenAI 侧也是最后一个 chunk 才带 finish_reason），
        # usage 跟着这一帧一起走 —— 两个来源合成一个 Usage。
        merged_usage = {**usage_in, **usage_out} if (usage_in or usage_out) else None
        yield StreamChunk(finish_reason=finish, model=model, index=chunk_index + 1,
                          usage=Usage.from_any(merged_usage) if merged_usage else None)

    # ── HTTP 层 ─────────────────────────────────────────────

    def _url(self) -> str:
        """messages 端点：base_url 可能已经带 /v1（用户照 OpenAI 习惯填的），别拼重。"""
        base = self._base_url.rstrip("/")
        return base + "/messages" if base.endswith("/v1") else base + "/v1/messages"

    def _headers(self) -> Dict[str, str]:
        """x-api-key 而不是 Bearer —— Anthropic 不认 Authorization 头。"""
        return {
            "x-api-key": self._api_key,
            "anthropic-version": ANTHROPIC_VERSION,
            "content-type": "application/json",
        }

    def _json(self, resp: httpx.Response) -> dict:
        """响应体 → dict；非 2xx / 错误体一律抛 AnthropicError（带 status 供补试）。"""
        if resp.status_code >= 400:
            raise AnthropicError(_error_text(resp.status_code, resp.text), resp.status_code)
        try:
            data = resp.json()
        except ValueError as exc:
            raise AnthropicError(f"Anthropic 回的不是 JSON：{(resp.text or '')[:160]}") from exc
        if isinstance(data, dict) and data.get("type") == "error":
            raise AnthropicError(_error_text(resp.status_code, resp.text), resp.status_code)
        return data if isinstance(data, dict) else {}

    def _post(self, body: dict) -> dict:
        """发一次非流式请求 → 响应 dict（不含重试逻辑，见调用方）。"""
        try:
            resp = httpx.post(self._url(), headers=self._headers(), json=body,
                              timeout=_REQUEST_TIMEOUT_S)
        except httpx.HTTPError as exc:
            raise AnthropicConnectionError(f"连不上 Anthropic 端点：{exc}") from exc
        return self._json(resp)

    async def _events(self, body: dict) -> AsyncGenerator[dict, None]:
        """POST /v1/messages（stream=true）→ 解析后的 SSE 事件流。"""
        async with httpx.AsyncClient(timeout=_REQUEST_TIMEOUT_S) as client:
            try:
                async with client.stream("POST", self._url(),
                                         headers=self._headers(), json=body) as resp:
                    if resp.status_code >= 400:
                        raw = (await resp.aread()).decode("utf-8", "replace")
                        raise AnthropicError(_error_text(resp.status_code, raw),
                                             resp.status_code)
                    async for event in _sse_events(resp.aiter_lines()):
                        yield event
            except httpx.HTTPError as exc:
                raise AnthropicConnectionError(f"连不上 Anthropic 端点：{exc}") from exc

    # ── 请求体拼装 ──────────────────────────────────────────

    def _user_body(self) -> dict:
        """用户透传片段（环境变量 NPC_LLM_EXTRA_BODY，现读可热切）。

        注意这里填的是 **Anthropic 形状**的字段（如 {"top_k": 5}），不是 OpenAI 的；
        非法 JSON → 告警后忽略，绝不因此打断对话。
        """
        merged: dict = {}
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

    def _thinking_budget(self, effort: Optional[str], max_tokens: int) -> int:
        """档位 → thinking.budget_tokens；0 = 这次不开思考。

        硬约束：max_tokens 必须严格大于 budget，所以预算按 max_tokens 压顶
        （留 _MIN_ANSWER_TOKENS 给正文）；压不到 _MIN_BUDGET 就干脆不开 ——
        小 max_tokens 的调用方本来也没空间思考，硬开只会 400。
        """
        value = str(effort or "").lower()
        if not value or value in _OFF_VALUES:
            return 0
        room = int(max_tokens or 0) - _MIN_ANSWER_TOKENS
        budget = min(_THINKING_BUDGET.get(value, 4096), room)
        return budget if budget >= _MIN_BUDGET else 0

    def _thinking_available(self, messages: List[Dict[str, Any]]) -> bool:
        """这次请求能不能安全开思考（带工具的轮次每一处都有思考块可回传）。

        Anthropic 硬要求：开了思考又给工具时，assistant 里的 tool_use 必须连着
        它自己的 thinking 块（含 signature）回传，缺了直接 400。这些块只在本进程
        内存着（_remember_thinking），所以在下面两种情况下退回"不发思考参数":
          · 进程重启 / 换实例后，历史里的工具轮没有配套块
          · 一次请求里出现多个带工具的 assistant 轮（旧轮的思考块不该再回传）
        宁可一次不开思考，也不拿 400 把整轮对话打死。
        """
        with_tools = 0
        for msg in messages or []:
            if str(msg.get("role")) != "assistant":
                continue
            calls = msg.get("tool_calls") or []
            if not calls:
                continue
            with_tools += 1
            if with_tools > 1:
                return False
            for call in calls:
                call_id = str((call or {}).get("id") or "")
                if not call_id or not self._thinking_by_call.get(call_id):
                    return False
        return True

    def _remember_thinking(self, blocks: List[dict], tool_ids: List[str]) -> None:
        """把这轮的思考块挂到它产出的每个 tool_use id 上（供下一轮回传）。

        没工具调用就没什么要记的（Anthropic 会自己忽略历史轮的思考块）。
        """
        if not blocks or not tool_ids:
            return
        if len(self._thinking_by_call) >= _THINKING_CACHE_MAX:
            self._thinking_by_call.clear()
        for call_id in tool_ids:
            self._thinking_by_call[str(call_id)] = [dict(b) for b in blocks]

    def _thinking_for(self, calls: List[dict]) -> List[dict]:
        """这轮 assistant 的工具调用对应的思考块（取不到 = 空，调用方据此不开思考）。"""
        for call in calls or []:
            blocks = self._thinking_by_call.get(str((call or {}).get("id") or ""))
            if blocks:
                return [dict(b) for b in blocks]
        return []

    def _alias(self, name: str) -> str:
        """工具名合规化 → [A-Za-z0-9_-]{1,64}。

        动作名来自 mod，可能是中文（"拥抱"），Anthropic 会直接 400。别名用**确定性**
        哈希生成：同一个名字永远同一个别名，工具定义前缀稳定（利于前缀缓存），
        响应里再用 _real_name 映射回原名（上层只认原名）。
        """
        if _NAME_OK.match(name or ""):
            return name
        alias = "tool_" + hashlib.sha1((name or "").encode("utf-8")).hexdigest()[:16]
        self._tool_alias[alias] = name
        return alias

    def _real_name(self, name: str) -> str:
        """别名 → 原始工具名（不是别名就原样返回）。"""
        return self._tool_alias.get(name, name)

    def _tools(self, tools: Optional[List[dict]]) -> List[dict]:
        """OpenAI tools → Anthropic tools（{name, description, input_schema}）。"""
        out: List[dict] = []
        for item in tools or []:
            spec = (item or {}).get("function") or item
            name = str(spec.get("name") or "").strip()
            if not name:
                continue
            schema = spec.get("parameters")
            if not isinstance(schema, dict) or not schema:
                schema = {"type": "object", "properties": {}}
            else:
                schema = dict(schema)
            schema.setdefault("type", "object")
            out.append({
                "name": self._alias(name),
                "description": str(spec.get("description") or ""),
                "input_schema": schema,
            })
        return out

    def _convert_messages(self, messages: List[Dict[str, Any]],
                          include_thinking: bool) -> List[dict]:
        """OpenAI 消息 → Anthropic messages（system 另行提到顶层）。

        三件必须做对的事（做错就是 400）:
          1. system 消息不进 messages（由 _system_text 提到顶层 system 参数）
          2. role="tool" 的消息 → user 消息里的 tool_result 块，且同一个
             assistant 轮的全部 tool_result 要在**同一条** user 消息里
          3. 相邻同角色消息合并成一条（Anthropic 只接受 user / assistant 交替）
        """
        turns: List[dict] = []

        def push(role: str, blocks: List[dict]) -> None:
            if not blocks:
                return
            if turns and turns[-1]["role"] == role:
                turns[-1]["content"].extend(blocks)
            else:
                turns.append({"role": role, "content": list(blocks)})

        for raw in messages or []:
            role = str(raw.get("role") or "user")
            if role == "system":
                continue

            if role in ("tool", "function"):
                call_id = str(raw.get("tool_call_id") or raw.get("id") or "").strip()
                if not call_id:
                    continue
                # 空内容会被 Anthropic 拒绝，给个占位（工具确实可能什么也没说）
                text = _text_of(raw.get("content")).strip() or "（空）"
                push("user", [{"type": "tool_result",
                               "tool_use_id": call_id, "content": text}])
                continue

            if role == "assistant":
                calls = raw.get("tool_calls") or []
                blocks: List[dict] = []
                if include_thinking:
                    blocks.extend(self._thinking_for(calls))
                text = _text_of(raw.get("content"))
                if text.strip():
                    blocks.append({"type": "text", "text": text})
                for call in calls:
                    fn = (call or {}).get("function") or {}
                    name = str(fn.get("name") or "").strip()
                    if not name:
                        continue
                    blocks.append({
                        "type": "tool_use",
                        "id": str(call.get("id") or "") or f"toolu_{uuid.uuid4().hex[:20]}",
                        "name": self._alias(name),
                        "input": _json_args(fn.get("arguments")),
                    })
                push("assistant", blocks)
                continue

            text = _text_of(raw.get("content"))
            push("user", [{"type": "text", "text": text if text.strip() else "（空）"}])

        if not turns:
            turns.append({"role": "user", "content": [{"type": "text", "text": "（空）"}]})
        if turns[0]["role"] != "user":
            turns.insert(0, {"role": "user", "content": [{"type": "text", "text": "（继续）"}]})
        # tool_result 必须排在 user 消息最前（Anthropic 的推荐顺序，混排容易被判非法）
        for turn in turns:
            if turn["role"] != "user":
                continue
            results = [b for b in turn["content"] if b.get("type") == "tool_result"]
            if results:
                turn["content"] = results + [b for b in turn["content"]
                                             if b.get("type") != "tool_result"]
        return turns

    def _system_text(self, messages: List[Dict[str, Any]]) -> str:
        """system 消息拼成顶层 system 字符串（多条按空行连，顺序保持）。"""
        parts = [_text_of(m.get("content")).strip() for m in messages or []
                 if str(m.get("role")) == "system"]
        return "\n\n".join(p for p in parts if p)

    def _system_blocks(self, messages: List[Dict[str, Any]]) -> List[dict]:
        """system 消息 → 顶层 system 的 block 数组（开启缓存时用）。

        为什么要 block 数组：cache_control 只能挂在 content block 上，字符串形式的
        system 挂不了。语义与 _system_text 完全一致（多条按空行连成一段），
        只是包成 `[{"type":"text","text":...}]`。
        """
        text = self._system_text(messages)
        return [{"type": "text", "text": text}] if text else []

    def _payload(self, messages: List[Dict[str, Any]],
                 tools: Optional[List[dict]], tool_choice: str,
                 temperature: Optional[float], max_tokens: Optional[int],
                 reasoning_effort: Optional[str], stream: bool,
                 force_no_thinking: bool = False) -> dict:
        """拼 /v1/messages 的请求体（chat 与 stream 共用这一段）。

        force_no_thinking: 端点拒过思考参数时用（重发一次，别把整轮对话拖死）。
        """
        limit = int(max_tokens if max_tokens is not None else self._max_tokens)
        effort = reasoning_effort if reasoning_effort is not None else self._reasoning_effort
        budget = 0 if force_no_thinking else self._thinking_budget(effort, limit)
        thinking = bool(budget) and self._thinking_available(messages)

        body: Dict[str, Any] = {
            "model": self._model,
            "max_tokens": limit,
            "messages": self._convert_messages(messages, include_thinking=thinking),
        }
        system = self._system_text(messages)
        if system:
            body["system"] = system
        if thinking:
            # 开思考时 temperature 只能是 1：发 0.2 会被拒，干脆不发（用服务端默认）
            body["thinking"] = {"type": "enabled", "budget_tokens": budget}
        else:
            body["temperature"] = (temperature if temperature is not None
                                   else self._temperature)
        if tools:
            body["tools"] = self._tools(tools)
            choice = self._tool_choice(tool_choice)
            if choice:
                if thinking and choice["type"] == "any":
                    # 思考与"必须调工具"不兼容，退回 auto（否则整请求 400）
                    choice = {"type": "auto"}
                body["tool_choice"] = choice
        if stream:
            body["stream"] = True
        self._apply_cache_control(body, tools)
        # 透传最后合并：用户能覆盖上面任何一项（含思考参数）
        body.update(self._user_body())
        return body

    # ── Prompt 缓存 ───────────────────────────────────────────

    def _apply_cache_control(self, body: Dict[str, Any],
                             tools: Optional[List[dict]]) -> None:
        """给请求体打缓存标记（原地改 body）。

        两条配合使用，缺一不可：

        1. **顶层 `cache_control` = 自动缓存**。断点会自动前移到最后一个可缓存块，
           随对话增长自己走 —— 多轮对话正是它的场景，不用手动维护断点位置。
        2. **system 与 tools 上各一个显式断点**。因为自动缓存会被思考模式切换打掉
           （快回复段关思考、主循环开思考 → 消息缓存失效），而 system / tools 的
           缓存**不受思考参数影响**，是三段式下最稳的那部分。

        显式断点共占 2 个槽（上限 4 个），自动缓存再占 1 个，不会撞上限。

        低于最小可缓存长度（约 1024 token，Haiku 2048）时服务端静默跳过缓存、
        不报错 —— 所以这里不用自己估算长度，够不着只是没收益，不会 400。
        """
        if not self._cache_enabled():
            return

        ttl = self._cache_ttl()
        marker: Dict[str, Any] = {"type": "ephemeral"}
        if ttl:
            marker["ttl"] = ttl

        # system：字符串 → block 数组，才能挂 cache_control
        system_text = body.get("system")
        if isinstance(system_text, str) and system_text:
            body["system"] = [{"type": "text", "text": system_text,
                               "cache_control": dict(marker)}]

        # tools：断点打在**最后一个**工具上（缓存的是整个 tools 前缀）
        tool_list = body.get("tools")
        if isinstance(tool_list, list) and tool_list:
            tool_list[-1] = {**tool_list[-1], "cache_control": dict(marker)}

        # 顶层自动缓存：让断点跟着对话往前走
        body["cache_control"] = dict(marker)

    def _cache_enabled(self) -> bool:
        """缓存开关（现读环境变量，可热切）。默认**开**。

        关掉的理由：端点不支持（比如自建 Anthropic 兼容代理、Azure 代理）时
        cache_control 是未知字段，可能 400。默认开是因为官方端点明确支持，
        而不支持的端点可以用 NPC_PROMPT_CACHE=0 一键关掉。
        """
        return env_flag("NPC_PROMPT_CACHE", True)

    def _cache_ttl(self) -> str:
        """缓存 TTL（现读）：默认 5 分钟（不写 ttl 字段）；"1h" = 一小时。

        5 分钟对本项目够用：NPC 陪伴是连续对话，回合间隔通常在几分钟内，
        每次命中还会把 TTL 续上。一小时 TTL 写入贵一倍，只有缓存能复用 5 次以上
        才划算 —— 陪伴场景下用户离开一小时后回来，缓存本来也用不上了。
        """
        raw = env_text("NPC_PROMPT_CACHE_TTL").strip().lower()
        return "1h" if raw in ("1h", "1hour", "3600") else ""

    @staticmethod
    def _tool_choice(tool_choice: str) -> Optional[dict]:
        """tool_choice → Anthropic 形状；auto 是默认值，不发。"""
        value = str(tool_choice or "").lower()
        if value == "none":
            return {"type": "none"}
        if value in ("required", "any"):
            return {"type": "any"}
        return None

    def __repr__(self) -> str:
        return f"<AnthropicProvider model={self._model} base_url={self._base_url}>"
