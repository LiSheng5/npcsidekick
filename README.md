# 失控NPC v4

让LLM驱动的NPC拥有记忆行为能对玩家的行为做出反应。
给游戏 NPC 装上"大脑"的本地服务：一个 FastAPI 进程负责角色扮演、记忆与动作决策，游戏侧的 mod 只管报到、转发对话和执行动作。模型不挑厂商，OpenAI 兼容接口即接即用。

## 目录

- [它做什么](#它做什么)
- [术语与约束速查](#术语与约束速查)
- [架构一览](#架构一览)
- [执行结果与「不确定」契约](#执行结果与不确定契约)
- [SSE 帧类型](#sse-帧类型)
- [快速开始](#快速开始)
- [模型档案卡（窗口 / 价格 / 能力）](#模型档案卡窗口--价格--能力)
- [配置（环境变量）](#配置环境变量)
- [游戏面 API（mod 契约）](#游戏面-apimod-契约)
- [上下文分层与预算](#上下文分层与预算)
- [记忆](#记忆)
- [玩家行为库（Sims 4）](#玩家行为库sims-4)
- [回合 trace](#回合-trace)
- [角色卡](#角色卡)
- [测试](#测试)
- [目录结构](#目录结构)
- [License](#license)

## 它做什么

- **对话**：按角色卡（persona）生成台词，SSE 流式输出，逐字到端不卡首字
- **记忆**：记忆卡 + 相关度检索，NPC 需要往事时自己 `recall`，记得玩家说过的事
- **动作**：动作 = LLM 直接调用的工具。mod 报到声明能力清单（白名单），LLM 只能调用声明过的动作，由服务同步转发给对应 mod 执行，结果作为工具消息回到本轮上下文（结果处理规则见[契约节](#执行结果与不确定契约)）
- **多 mod**：同一回合合并**所有在线且给了执行接口的 mod** 的动作；单 mod 用裸动作名（兼容），多 mod 用 `mod__action` 命名空间，同名动作可共存，调用按条目路由回各自 mod
- **语音**：可选 TTS 输出通道（装 `edge-tts` 才有声，缺依赖自动降级不出帧）
- **控制台**：零构建本地 Web 控制台，管理角色卡、记忆卡、聊天记录与关系网

## 术语与约束速查

### 术语表

| 中文名 | 代码标识 | 相关文件 | 含义 |
|---|---|---|---|
| 近况层 / 【最近发生】块 | `recent_results` / `recent_running` / `recent_unknown` | `turn.py`、`context.py` | 最近动作结果（旧版 `category=action` 遗留卡）+ 进行中 + 待确认三组；与观测共享 state 预算 |
| 玩家行为库 | `world_events`；块【玩家对你做了什么】、【玩家行为记录】 | `events.py`、`tools.py` | 玩家行为事件存储与查询；`to_npc` 推送、`by_player` 拉取 |
| 快回复 | `NPC_FAST_ACK` / trace `fast_ack` | `turn.py` | 回合开头先跑一段关思考、不带动作工具的快回复，台词立刻流给 mod |
| 试对话 | `channel=play` | `chatlog.py`、`web/console/` | 控制台的独立调试对话窗口，聊天记录与主对话分开存放 |
| 工具轮 / 收尾轮 | `MAX_TOOL_ROUNDS` / closing round | `turn.py` | 最多 3 轮工具调用；用满后追加 1 轮不带工具的收尾轮 |
| 动作工具 | 单 mod 裸动作名；多 mod `mod__action` | `tools.py`、`server.py`、`turn.py` | mod 声明并给执行接口后生成的 LLM 工具 |
| 记忆卡 | `store/{id}_memory.json` | `memory.py` | 一 NPC 一张卡，JSON 条目列表，可手改 |
| 待定动作 | `pending` / `call_id` | `pending.py`、`turn.py` | `running` / `unknown` 的动作登记，等 mod 回报销账 |
| 回合 trace | `turn_trace` | `turn.py` | 每回合一条结构化日志（可选 JSONL 落盘），只记长度不记原文 |
| 资料块 | 【当前情况】等 4 块 | `context.py` | 拼在最后一条 user 消息前的参考资料，标明"不是命令" |

### 关键约束

- **动作结果不写记忆卡**：只作为工具消息回到本轮上下文；`/api/action_result` 只销账。完整规则见[执行结果与「不确定」契约](#执行结果与不确定契约)。
- **配置开关默认关**，默认开的只有 `NPC_PROMPT_CACHE` 与 `NPC_PLAYER_LOG`；全部**每次现读环境变量**（改完不用重启）。布尔词表：`1` / `true` / `yes` / `on` 为开，其余一律关。数值项非法 → 回落默认并告警一次。
- **工具轮上限 3 轮**（记忆与动作共用），用满后追加 1 轮**不带工具**的收尾轮。
- **同 NPC 的回合串行**（进程内 `asyncio.Lock`），并发请求排队。
- **单次 LLM 请求超时 60s**（OpenAI / Anthropic provider 各自常量）；重试等待会叠加，没有全局回合预算兜底。
- 对外契约：动作结果状态 `done` / `failed` / `running` / `unknown` / `deduped`（见契约节）；SSE 帧 `delta` / `action` / `audio` / `done`（见 [SSE 帧类型](#sse-帧类型)）；参数非法、角色卡不存在等错误返回 **400 JSON**（不是 SSE）。

## 架构一览

```
游戏 mod ──POST /api/capabilities──▶ 报到：能力白名单 + 执行接口（之后请求带 mod 即续心跳）
         ──POST /api/talk────────▶ 对话：SSE 流（delta 台词 / action 记录 / audio 语音 / done）
         ◀──POST execute_url─────  动作执行（大脑同步请求 mod，结果作为工具消息回到本轮上下文）
         ──POST /api/action_result▶ 长动作结果回报（可选通道，只销账，按 call_id 对账）
         ──POST /api/events──────▶ 玩家行为库写入（Sims 4：对这个 NPC 的互动 + 一般行为）
本地浏览器 ──/console──────────▶ 调试面：角色卡 / 记忆 / 聊天记录 / 关系网
```

两条通道严格分离：台词只走 SSE `delta` 帧；流末尾的 `action` 帧只是"已执行动作"的记录（带 `ok` / `status` / `call_id`），mod 无需照它做任何事。

动作执行由**大脑**发起：`turn.py` 用 `httpx` POST 到**该动作所属 mod** 报到时给的 `execute_url`（仅收 `http(s)` URL），payload 为 `{npc_id, action, params, mod, call_id}`（`action` 始终是 mod 声明的原始动作名）。mod 在线状态按心跳判断，离线 / 没声明动作 / 没给执行接口的 mod 不贡献动作工具。

多 mod 命名规则（`Registry.tool_capabilities()` + `tools.action_tool_name()`）：

- 本回合**只有一个** mod 有可执行动作 → 工具名保持裸动作名（如 `cook`，老行为兼容）；
- **多个** mod 有可执行动作 → 工具名 `mod__action`（如 `sims4__cook`、`weather__cook`）；OpenAI / Anthropic 函数名只认 `[A-Za-z0-9_-]` 且 ≤64 字符，非法字符压成 `_`，超长截断加哈希，撞名加 mod 哈希后缀；
- 保留字动作（`remember` / `recall` / `check_player_log`）始终被过滤；同 mod 内同名动作取先声明的；
- `/api/talk` 里的 `mod` 只用于心跳与事件按 `game` 过滤，**不限定动作范围**；
- SSE `action` 帧带 `mod` 字段标明实际执行的 mod，并带 `action` 字段给出原始动作名（`name` 是工具名）。

## 执行结果与「不确定」契约

一次动作调用的结果分四种（外加去重）：

| `status` | 含义 | pending |
|---|---|---|
| `done` | mod 明确回了结果（成功/失败都算） | 不登记 |
| `failed` | 连不上 mod / 响应非法（请求大概率没到） | 不登记 |
| `running` | mod 说还在做 | 登记 `state=running` |
| `unknown` | 同步等待超时（`NPC_EXECUTE_TIMEOUT`），**不代表没做成** | 登记 `state=unknown` |
| `deduped` | 同名同参的动作已在途，本次没下发给 mod | 不登记 |

- **动作结果不写记忆卡**（设计决定：全不记）：`done` / `failed` 的结果已经作为工具消息回到本轮上下文；写卡只会留下「完成: 已让 NPC 去做 X」这种误导（mod 常只报"已入队"，模型会把"已安排"读成"已经做完"）。
- `call_id` 由服务端生成（`uuid4().hex`），随执行请求发给 mod，也出现在 `action` 帧里；mod 回报时原样带回。不复用 LLM 的 tool_call id（那个不保证唯一）。
- mod 的执行回应只认 `status: done / running`（`failed` 按失败收、`ok` 压成假）；别的取值是协议误用——告警后落 `failed`，**绝不静默报完成**。
- 回报匹配（`POST /api/action_result`，**只销账、不写记忆卡**）：
  1. 带 `call_id` 且命中登记 → 销账，`matched=true`
  2. 带 `call_id` 但没命中（重复回报 / 未知 / 已被 TTL 清掉）→ 仍返回 200，`matched=false`
  3. 不带 `call_id`（旧 mod）→ 按 `(npc_id, action)` 取最早一条登记（FIFO），命中与否都返回 200；`matched` 表示是否销掉了登记
- 待定动作存活上限 `NPC_PENDING_TTL`（默认 120 秒）。`/api/talk` 开始与 `/api/action_result` 到达时各清理一次（回报**先销账、后清理**，TTL 边界秒级迟到的回报仍能命中）；TTL 到点仍没回报 → 只告警（`pending_action_expired`）并移除登记。
- 重复动作保护：同 NPC、**同 mod**、同名、同参数的动作还在 `running` / `unknown` → 不下发，回 `deduped`（LLM 重发新 `call_id` 时幂等拦不住，只能按名 + 参识别；参数不同 = 新指令；不同 mod 的同名动作互不误判）。
- 工具调用轮次上限 3 轮（记忆与动作共用）；用满后追加一个**不带工具**的收尾轮，避免"动作做了、台词一句没有"。`NPC_SILENT_REMEMBER`（默认关）开启后的提前收尾与工具收紧规则见[关键开关行为](#关键开关行为)。

## SSE 帧类型

`POST /api/talk` 成功时返回 `text/event-stream`。每帧只有 `data:` 一行（JSON，UTF-8），**没有 event 名**：

| `type` | 载荷 | 何时出现 |
|---|---|---|
| `delta` | `{"type":"delta","text":"..."}` | 台词增量，可能多帧；LLM 不可用时是角色卡 `rules` 的兜底回复 |
| `action` | `{"type":"action","action":{name, action, params, ok, status, call_id, mod}}` | 本回合已执行的动作记录，可能多帧；`deduped` 不出帧；`name` 是工具名（多 mod 时为 `mod__action`），`action` 是发给 mod 的原始动作名（只认裸名的 mod 读它），`mod` 是实际执行的 mod |
| `audio` | `{"type":"audio","audio":"<base64>","voice":"..."}` | 仅 `voice=true`、装了 `edge-tts` 且合成成功时；缺依赖/超时不出帧 |
| `done` | `{"type":"done"}` | 总在最后 |

帧顺序：`delta`… → `action`… → `audio`? → `done`。请求字段非法、角色卡不存在等错误返回 **400 JSON**（不是 SSE）。

## 快速开始

```bash
pip install -r requirements.txt

# 可选：中文分词（检索召回更准）与语音
pip install jieba edge-tts

# 配置 LLM 三件套（不预设厂商：OpenAI 兼容端点，或 Claude 原生端点）
set AGENT_MODEL=your-model-name
set NPC_API_KEY=sk-...
set NPC_BASE_URL=https://your-endpoint/v1

# 想用 Claude：模型名写 claude-*，端点留空（自动走官方）或显式填官方端点
# set AGENT_MODEL=claude-sonnet-4-5
# set NPC_BASE_URL=https://api.anthropic.com

uvicorn server:app --host 127.0.0.1 --port 8000
```

打开 <http://127.0.0.1:8000/> 即进入控制台（重定向到 `/console/`）。

> 控制台「模型」页按连接方式引导配置：**厂商直连**（选厂商自动填官方端点 + key，key 与对话只发给厂商，不经过任何第三方；含 **Anthropic Claude 原生协议**）/ **自定义端点**（自建、本地或第三方聚合网关，如 Ollama、OpenRouter、One API；填第三方网关地址时页面会动态提示对话与 key 会经过网关运营方——不维护网关域名清单，按地址是否为本地/内网/厂商官方端点判断）。填完 key 点「连接并拉取模型」即自动拉取 `/models` 模型列表下拉选模型（进页也会按已存配置自动拉一次；端点不支持 `/models` 就手输模型名）。厂商下拉的清单与端点在 `core/vendor.py` 只维护一份（目前 18 家，含豆包 / 混元 / 文心 / MiniMax / 阶跃 / 零一 / 百川 / 硅基流动），随 `GET /api/llm` 下发，页面不自带列表。
> key 也可以放在 `api_key.txt`（不进仓库）或控制台「模型」页里填（后者明文落 `store/llm_config.json`）；想更安全就删掉文件、只用环境变量。接口与日志只给掩码。

### 模型档案卡（窗口 / 价格 / 能力）

控制台「模型」页填了模型名，下面会显示这张**档案卡**：多大上下文、每百万 token 多少钱、认不认图、认不认思考档。

- 数据来自 [OpenRouter 公开目录](https://openrouter.ai/api/v1/models)（免费、无需 key，覆盖数百个模型 / 数十家厂商；当前快照数量以 `store/model_catalog.json` 的 `count` / `providers` 为准），首次点「刷新目录」拉一次落盘到 `store/model_catalog.json`，**之后完全离线可用**，7 天后提示过期。
- 它是**本地快照 + 联网刷新**，不是发布时固化的静态表 —— 新模型上市，点一下刷新就有。
- 价格是 **OpenRouter 挂牌价（USD / 百万 token）**，与各家官网直连价可能有差，别拿它当账单。
- 窗口只是**建议**：档案卡说 1M，不会自动改你已生效的 `context_window`（那个值直接决定滚动压缩触发线，静默改会按错的基数算）。要采纳点「用这个窗口」。
- 查不到模型就退回「按模型名关键词猜厂商」的兜底逻辑；没拉过目录也不影响任何功能。

| 接口 | 作用 |
|---|---|
| `GET /api/llm/catalog?q=&provider=&limit=` | 搜本地目录（返回 `models` + 精确匹配的 `match` + 目录状态），不联网不花钱 |
| `POST /api/llm/catalog/refresh` | 重新拉一次目录（联网），失败返回 `ok:false` 但不影响服务 |
| `GET /api/llm` | 状态里多 `vendors`（厂商直连下拉清单） |

> 与 `POST /api/llm/models` 的区别：那个是问**你的端点**有哪些模型（要 key，可能 404）；这个查**本地目录**里模型的底细（不要 key）。

## 配置（环境变量）

| 变量 | 作用 | 默认 | 取值 |
|---|---|---|---|
| `AGENT_MODEL` / `NPC_MODEL` | 模型名（`NPC_MODEL` 为兼容旧名） | — | 模型名 |
| `NPC_API_KEY` / `DEEPSEEK_API_KEY` / `OPENAI_API_KEY` / `ZHIPU_API_KEY` | API key（旧名兼容保留；也可放 `api_key.txt` 或控制台） | — | 字符串 |
| `NPC_BASE_URL` / `DEEPSEEK_BASE_URL` / `OPENAI_BASE_URL` | 端点；空 = 按模型名猜厂商。Claude 原生端点填 `https://api.anthropic.com`（URL 含 `anthropic` 走原生协议；配了 OpenRouter 等网关仍走 OpenAI 兼容） | — | URL |
| `NPC_REASONING_EFFORT` | 思考档位（按端点方言自动换算，见下表） | 不指定 | `off`/`disabled`/`none`/`minimal`/`low`/`medium`/`high`/`xhigh`/`max` |
| `NPC_LLM_RETRY` | LLM 瞬时故障重试 | 关 | 布尔 |
| `NPC_LLM_RETRY_DELAYS` | 每次补试前等待秒数 | `2,6` | 逗号分隔秒数 |
| `NPC_LLM_EXTRA_BODY` | 透传进请求体的 JSON 片段（各家方言自填） | 空 | JSON 对象文本 |
| `NPC_PROMPT_CACHE` | Prompt 缓存开关 | 开 | 布尔 |
| `NPC_PROMPT_CACHE_TTL` | Claude 缓存 TTL | 5 分钟 | `1h` 或其它值（按 5 分钟处理） |
| `NPC_MOD_HEARTBEAT_TIMEOUT` | mod 心跳超时 | 60 | 秒 |
| `NPC_EXECUTE_TIMEOUT` | 动作执行同步等待上限 | 30 | 秒 |
| `NPC_PENDING_TTL` | 待定动作存活上限 | 120 | 秒 |
| `NPC_CONTEXT_WINDOW` | 当前模型的上下文窗口 | 300000 | 整数 ≥ 8000 |
| `NPC_SUMMARY_RATIO` | 提示用到窗口的这个比例就触发滚动压缩 | 0.4 | 0–1（超界钳到边界并告警） |
| `NPC_SUMMARY_KEEP_RECENT` | 压缩后仍逐字保留的最近轮数 | 3 | 整数 ≥ 0 |
| `NPC_MEM_RECALL_MIN_REL` | recall 相关度门槛（低于门槛不返回） | 0.2 | 数值 |
| `NPC_RECENT_RESULTS` / `NPC_RECENT_MINUTES` | 近况层「最近动作结果」条数 / 时间窗 | 5 / 30 | 条 / 分钟 |
| `NPC_BUDGET_STATE` / `NPC_BUDGET_HISTORY` | 上下文 state 层 token 预算 / 历史硬上限 | 800 / 窗口 × 0.7 | token |
| `NPC_PLAYER_LOG` | 玩家行为库总开关 | 开 | 布尔 |
| `NPC_BUDGET_EVENTS` | 【玩家对你做了什么】块 token 预算（不占 state） | 600 | token |
| `NPC_EVENT_PUSH_MAX` / `NPC_EVENT_RECENT_MAX` | 事件推送「新事」/「近事」条数上限 | 8 / 5 | 条 |
| `NPC_EVENT_RECENT_MINUTES` | 「近事」时间窗 | 30 | 分钟 |
| `NPC_PLAYER_LOG_DIGEST_MINUTES` | 【玩家行为记录】目录行统计窗 | 120 | 分钟 |
| `NPC_EVENT_MERGE_SECONDS` | 事件合并窗口（同键事件在窗口内合并计数） | 60 | 秒 |
| `NPC_EVENTS_MAX` / `NPC_EVENTS_KEEP_DAYS` | 事件每表条数上限（severity≥8 豁免）/ 保留天数 | 5000 / 30 | 条 / 天 |
| `NPC_SILENT_REMEMBER` | remember 静默收尾 | 关 | 布尔 |
| `NPC_VALIDATE_ACTION_ARGS` | 动作参数执行前校验 | 关 | 布尔 |
| `NPC_FAST_ACK` | 快回复段 | 关 | 布尔 |
| `NPC_TRACE_FILE` | 回合 trace 落盘（JSONL，只记长度不记原文） | 不落盘 | 文件路径 |

布尔词表：`1` / `true` / `yes` / `on` 为开（大小写、首尾空白不敏感），其余一律关。数值项未设置/空 → 默认值；**非法 → 回落默认值并告警一次**（同一取值只告警一次；`NPC_SUMMARY_RATIO` 超出 [0,1] 钳到边界，同样告警）。除 `api_key.txt` 权限检测外，全部**每次现读环境变量**，改完不用重启（可热切）。功能开关默认关；默认开的白名单只有 `NPC_PROMPT_CACHE` 与 `NPC_PLAYER_LOG`。

### 关键开关行为

- **`NPC_CONTEXT_WINDOW`**：换模型要同步改（滚动压缩阈值按它算）。三层合并：控制台「模型」页（存 `store/llm_config.json`）> 本变量；下限 8000，写坏 / 低于下限回落默认 300000 并告警一次。
- **`NPC_PROMPT_CACHE`**：Claude 原生在 system / tools 末尾各打一个断点并开顶层自动缓存；OpenAI 官方只发 `prompt_cache_key`；不认这些字段的端点会自动去掉标记重发一次。详见 [Prompt 缓存](#prompt-缓存npc_prompt_cache默认开)。
- **`NPC_VALIDATE_ACTION_ARGS`**：开 = 缺必填 / 类型不符 / 不在枚举内的调用**不下发给 mod**，回灌「参数不合法：…，请重发」让模型自己改（trace 记 `invalid_args`，计入工具轮数预算）；`integer / number / boolean` 接受可无损转换的字符串并转型，未声明的多余参数丢弃并记告警（不拒绝）。关 = 声明只当说明，拿到什么发什么。**行为变化提示**：老 mod 缺必填参数时以前会直接下发，开启开关后会被拦下。
- **`NPC_SILENT_REMEMBER`**：开 = 一轮里只有 `remember` 且台词已出 → 当场收尾（trace 记 `ended_early`），不再多跑一轮；只有 remember、一句台词没有 → 之后各轮只给动作工具（防连环 remember，又不丢动作）。关 = 工具轮后照常再跑一轮拿台词。
- **`NPC_FAST_ACK`**：开 = 回合里先跑一段「思考显式关、不带动作工具」的快回复，台词立刻流给 mod，之后才进入主工具循环（按设定的思考档位 + 动作工具）决定动作。仅在 mod 在线且声明了动作时生效；快回复失败自动退回原行为；不占工具轮预算；trace 多一个 `fast_ack` 字段。
- **`NPC_PLAYER_LOG`**：关 = 不注入事件块 / 目录行、不给 `check_player_log` 工具，`/api/events` 照收。
- **`NPC_BUDGET_STATE` / `NPC_BUDGET_HISTORY`**：`NPC_BUDGET_STATE` 是观测 + 近况共享预算；`NPC_BUDGET_HISTORY` 是历史硬上限，未设 = 窗口 × 0.7（只防摘要失败时撑爆上下文）。
- **`NPC_LLM_RETRY_DELAYS`**：非法 / 解析不出任何数值 → 回落默认 `2,6` 并告警一次；无条数上限。
- **`NPC_TRACE_FILE`**：设置后每条 `turn_trace` 追加写入该 JSONL 文件；写失败只告警，不影响回合。

思考档位按端点方言**自动转换**（`NPC_REASONING_EFFORT` 与控制台「模型」页同口径）：

| 设定值 | DeepSeek / 兼容网关 | OpenAI 官方 | OpenRouter | GLM（< 5.2 / ≥ 5.2） | Qwen / DashScope | Gemini 兼容层 | Claude 原生 |
|---|---|---|---|---|---|---|---|
| `off` / `disabled` / `none` | `thinking: disabled` | 不发 | 不发 | `thinking: disabled` | `enable_thinking: false` | 不发 | 不发 |
| `minimal` | `low` | `minimal` | `high` | 仅开 / `low` | budget 1024 | `low` | budget 1024 |
| `low` | `low` | `low` | `low` | 仅开 / `low` | budget 2048 | `low` | budget 2048 |
| `medium` | `high` | `medium` | `medium` | 仅开 / `high` | budget 4096 | `medium` | budget 4096 |
| `high` | `high` | `high` | `high` | 仅开 / `high` | budget 8192 | `high` | budget 8192 |
| `xhigh` | `high` | `high` | `high` | 仅开 / `high` | budget 16384 | `high` | budget 16384 |
| `max` | `max` | `high` | `high` | 仅开 / `high` | budget 32768 | `high` | budget 32768 |

- DeepSeek / 兼容网关（OpenAI 兼容默认）：`reasoning_effort` 与 `thinking` 都在请求体**顶层**（互不嵌套），开启时 = `thinking:{type:enabled}` + 映射后的 `reasoning_effort`。
- OpenAI 官方只认顶层 `reasoning_effort`（没有 thinking 开关，也没有显式关闭参数）；OpenRouter 走 `reasoning:{effort}`，只支持 `low`/`medium`/`high`，高档位归一到 `high`。
- GLM 5.2 以下只支持思考开/关（「仅开」= 只发 `thinking:{type:enabled}`）；5.2 起支持分级，按 DeepSeek 列映射。
- Qwen / DashScope 兼容模式**不认** `reasoning_effort`，只认 `enable_thinking`（布尔）+ `thinking_budget`（token 数），所以档位被换算成预算；发 `reasoning_effort` 不会报错但也不生效，属于"看起来设了其实没设"，故单独列一列。预算上限 32768（超范围 DashScope 会直接报错）。
- Gemini 的 OpenAI 兼容层只认顶层 `reasoning_effort`，行为同 OpenAI 官方；原生 `thinkingConfig` 走的是另一套协议，不在本服务这条路径上。
- Claude 原生（`thinking:{type:enabled, budget_tokens}`）：Anthropic 只有"思考预算"这一个旋钮，没有档位名，所以档位换算成预算。预算会被 `max_tokens` 压顶（必须留 1024 给正文，`max_tokens` 太小就干脆不开思考）；开思考时**不发 `temperature`**（Anthropic 要求为 1）。
- 控制台勾了「该模型不认思考参数」→ 一个思考参数都不发（连关闭开关也不发）。
- 档位玩家自选，不做自动切换；对话场景推荐 `off` 或 `low`（控制台「模型」页有同样提示）。

### Prompt 缓存（`NPC_PROMPT_CACHE`，默认开）

NPC 陪伴场景的 system（角色卡 + 规矩）与工具定义逐回合完全不变，历史消息逐回合追加 —— 正是缓存的理想形状。命中部分按缓存价计费（Anthropic 缓存读约为正价的 0.1 倍），用量与费用在控制台「模型」页与 `/api/state` 的 `usage` 里可见。

| 端点 | 做法 |
|---|---|
| Claude 原生 | `system` 变 block 数组并在**末尾挂断点**；`tools` 末尾挂断点；再开**顶层 `cache_control`**（自动缓存，断点随对话自己前移）。共 3 个断点（上限 4） |
| OpenAI 官方 | 本来就**自动缓存**，无需标记；只加 `prompt_cache_key`（= 模型 + 端点 + system 的哈希）提高路由粘性 |
| 其它（DeepSeek / OpenRouter / 自建代理） | 一律不发缓存字段（不认的字段可能 400） |

两个容易踩的点：

- **思考模式切换会让消息缓存失效**。本服务是三段式（快回复段关思考、主循环开思考），每次切换都会打掉消息缓存 —— 所以显式断点必须打在 `system` 与 `tools` 上（**这两处不受思考参数影响**），不能只靠顶层自动缓存。
- **前缀太短不会缓存也不报错**。Anthropic 最小约 1024 token（Haiku 2048）、OpenAI 1024 起。按项目自带的 `estimate_tokens` 口径（CJK 1 token/字、ASCII 4 字符/token，与 trace 里 `system` / `tools` 同源；2026-12-19 按现行 6 条规矩复测，脚本 = `build_system_prompt` + `build_tool_definitions` 的 JSON 文本）估算，`cang` 卡 system **约 605**、`remember` + `recall` + 3 个动作工具 **约 566**（`remember` 一个就占约 297），合计 **约 1171** —— 刚过门槛：只有记忆工具、没有动作时 system + tools 约 **1006**（离 1024 只差 18 token，已不能算"明确够不到"），带上 `check_player_log` 且无动作时约 **1231**、带 3 个动作时约 **1396**（明确过线）。所以别指望单靠 system + tools 稳定命中，且本地估算比真实分词器偏大（JSON schema 通常更省），实际要靠自动缓存把历史也纳入前缀才有收益；数字随规矩段 / 工具定义变化，改完规矩请按同口径重测。

端点不认缓存标记（自建 Anthropic 兼容代理、部分云厂商代理）时，400 会被识别并**自动去掉标记重发一次**（日志 `anthropic_cache_rejected`）；要彻底关掉设 `NPC_PROMPT_CACHE=0`。TTL 默认 5 分钟（每次命中续上，陪伴场景够用），`NPC_PROMPT_CACHE_TTL=1h` 改一小时（写入贵一倍）。

> 思考模式：请求带 `tools` 时，DeepSeek 官方要求把历史 assistant 的 `reasoning_content` 原样回传（缺了直接 400）。所以回合内的工具轮与历史消息都会带上思考内容，并计入 `NPC_BUDGET_HISTORY` 预算；非 DeepSeek 端点不回传这个字段。Claude 则是另一套要求：开思考又给工具时，tool_use 必须连着它自己的 thinking 块（含 signature）回传；块只在本进程内存着，取不到（进程重启/换实例）时该次请求就不开思考，避免 400。

## 游戏面 API（mod 契约）

| 端点 | 用途 |
|---|---|
| `POST /api/capabilities` | mod 报到：声明动作白名单 + 执行接口（后续请求带 `mod` 即刷新心跳） |
| `POST /api/talk` | 对话，SSE 流式输出（帧类型见 [SSE 帧类型](#sse-帧类型)） |
| `POST /api/action_result` | 长动作结果回报（只销账，规则见[契约节](#执行结果与不确定契约)，可选通道） |
| `POST /api/events` | 玩家行为库写入（Sims 4 mod 用） |
| `GET /api/events` | 玩家行为库调试查询 |
| `POST /api/tts` | 语音合成（独立输出通道） |
| `GET /api/state`、`GET /api/npcs` | 状态查询（调试） |
| `POST /api/usage/reset` | 清空花费统计（只删 `store/usage_ledger.jsonl`，控制台「重置统计」用，幂等） |

### `POST /api/capabilities`

```json
{
  "mod": "sims4",
  "execute_url": "http://127.0.0.1:8766/execute",
  "actions": [
    {"name": "cook", "desc": "做一道菜", "params": {
      "dish": {"type": "string", "description": "菜名"}
    }},
    {"name": "give_money", "desc": "给钱", "params": {
      "amount": {"type": "integer", "description": "金额"},
      "reason": {"type": "string", "description": "缘由", "optional": true}
    }}
  ]
}
```

`mod`、`actions[].name`、`actions[].desc` 必填；`execute_url` 可选（**没给 = 该 mod 没有可执行动作**，不贡献动作工具）。成功返回 `{ok, mod, actions:[动作名], protocol_version, legacy, warnings}`。`actions[].name` 按 mod 自己的原始动作名声明（不用带命名空间）：单 mod 回合工具名就是它，多 mod 回合由大脑自动加 `mod__` 前缀（见「架构一览」）。

`actions[].params` 的每个值必须是**对象**（形态非法、或写成字符串 → 报到即 400）：

- 对象 `{type, description, enum, minimum, maximum, optional}` —— `type` 取 `string / integer / number / boolean`，`enum` 可选（取值白名单），`minimum` / `maximum` 可选（数值边界），`optional: true` 的不进 `required`；`description` 也可写成旧别名 `desc`（同时给时 `description` 优先）。

参数执行前校验由 `NPC_VALIDATE_ACTION_ARGS` 控制（默认关，行为见[关键开关行为](#关键开关行为)）。

### `POST /api/talk`

```json
{"npc_id": "cang", "message": "在吗", "observation": {"time": "傍晚"}, "mod": "sims4", "save_id": "slot1", "channel": "main", "voice": false}
```

- `npc_id`、`message` 必填且非空；`observation` 任意 JSON/字符串（进【当前情况】块）；`mod` 可选（带上即刷新心跳，并决定事件按 `game = mod` 过滤；**不限定动作范围** —— 本回合的动作工具始终合并全部在线且给了执行接口的 mod）；`save_id` 可选（缺省 `default`，非法值 400，长度/字符限制同现有 NPC id 校验）；`channel` 可选（缺省 `main`，聊天记录按通道分文件；`play` 是控制台试对话的独立窗口，不混进主对话）；`voice` 可选（`true` 才尝试合成语音）。
- 玩家行为库按 `save_id` 过滤；请求带 `mod` 时再按 `game = mod` 过滤（同时包含 `game='default'` 的旧数据），不带 `mod` 则不按游戏过滤。推送、【玩家行为记录】目录行与 `check_player_log` 查询用同一口径。
- 成功返回 SSE（帧类型见 [SSE 帧类型](#sse-帧类型)）；响应头含 `X-Mod-Heartbeat-Timeout`（当前心跳阈值秒数）。
- 同一 NPC 的回合串行（进程内 `asyncio.Lock`），并发请求会排队。

### `POST /api/action_result`

```json
{"npc_id": "cang", "action": "cook", "ok": true, "call_id": "…", "mod": "sims4"}
```

`npc_id`、`action`、`ok`（布尔）必填；`call_id`、`mod` 可选（`mod` 用于顺手续心跳；不带 `call_id` 的旧式回报若带 `mod`，只销该 mod 的待定登记，多 mod 同名动作不串账）；`note` 仍可传（旧 mod 兼容）但不参与销账。返回 `{ok, npc_id, entry, matched}`：`entry` 恒为 `null`（保留字段兼容），`matched` 表示是否命中待定动作；销账规则见[契约节](#执行结果与不确定契约)。

### `POST /api/events`

玩家行为库写入（统一写 `world_events` 一张表，按 `game` / `save_id` 隔离；Sims 4 mod 用 `"mod": "sims4"`）：

```json
{
  "mod": "sims4",
  "save_id": "slot1",
  "events": [
    {
      "kind": "to_npc",
      "npc_id": "cang",
      "type": "hug_started",
      "label": "发起拥抱",
      "summary": "玩家对你发起了拥抱互动",
      "severity": 2,
      "merge_key": "sim_Hug:<玩家sim_id>:<目标sim_id>",
      "game_time": "16:25:11.040 day:0 week:1",
      "detail": {"affordance": "sim_Hug", "phase": "started", "detection": "si_poll",
                 "source": "<实测确认的玩家操作来源>", "actor_sim_id": "…", "target_sim_id": "…"}
    },
    {
      "kind": "by_player",
      "type": "cook_started",
      "label": "开始做饭",
      "summary": "玩家开始做饭",
      "severity": 1,
      "merge_key": "cook:<玩家sim_id>:<目标物体id>",
      "witnesses": ["cang"],
      "visibility": "witnessed",
      "location": "当前地段名",
      "game_time": "16:25:11.040 day:0 week:1",
      "detail": {"affordance": "…", "phase": "started"}
    }
  ]
}
```

- `events` 为 1–50 条的数组；`kind ∈ {to_npc, by_player}`（对这个 NPC 的互动 / 一般行为）：`to_npc` 写入 `target_npc = npc_id`，`by_player` 写入 `target_npc = NULL`。
- `type` 匹配 `^[\w.-]{1,40}$`；`label` ≤ 8 字符（缺省用 type）；`summary` 非空 ≤ 200 字符；`severity` 整数 0–9（缺省 3）；`visibility ∈ {witnessed, public}`（缺省 `witnessed`，Sims 4 初版只生成 `witnessed`）。
- `to_npc` 必须有合法 `npc_id`；`by_player.witnesses` 缺省空数组、逐个过 NPC id 校验并去重；`detail` 必须是对象、UTF-8 JSON 序列化后 ≤ 4KB。
- `mod` 可选：决定事件的 `game`（缺省 `default`），带上即刷新心跳。顶层 `save_id` 可选，缺省 `default`，非法值回 400（类型/长度/字符限制参照现有 id 校验）。`actor` 目前恒写 `player`（预留字段）。
- **整批原子**：任何一条非法 → 400（detail 指明 `events[i].字段`）、整批不落库；数据库异常 → 整批回滚并回明确 5xx。
- 成功返回 `{ok: true, accepted: <输入条数>, merged: <发生合并的条数>}`。合并规则见[玩家行为库](#玩家行为库sims-4)的「合并」条目。
- **当前接口不承诺幂等**：mod 不得对结果不确定的请求自动重发。
- 只有实际捕获到对应白名单交互后才允许发送，不能定时伪造。

`GET /api/events?kind=to_npc|by_player&npc_id=…&game=…&save_id=…&limit=…`（调试）：参数保持原样；`kind` 必填避免混合两类事件（`to_npc` 取 `target_npc` 非空、`by_player` 取 `target_npc IS NULL`）；`npc_id` 可选；`game` / `save_id` 可选（不给则不做该维度过滤；`game` 过滤同时包含 `game='default'` 的旧数据）；`limit` 默认 50、上限 200；按 `last_ts` 倒序返回 `world_events` 原始行（含 `game` / `save_id` / `actor` / `target_npc` / `visibility` 字段）。`by_player` 带 `npc_id` 时只返回该 NPC **可见**的行为（public 或自己是目击者），便于调试可见性。

### `POST /api/tts`

`{"text": "…", "voice": "zh-CN-XiaoxiaoNeural", "npc_id": "cang"}` → `{audio: "<base64 或空串>", voice}`；未装 `edge-tts` → 503。

### 状态查询

`GET /api/state` 返回模型名、LLM 三件套状态（key 只给掩码）、思考档位、上下文窗口（`context_window`，页面 > `store/llm_config.json` > `NPC_CONTEXT_WINDOW` 的三层合并值）、TTS 是否可用、各 mod 在线状态与心跳阈值、摘要阈值（`summary_ratio` / `summary_keep_recent`）、运行时长等。`GET /api/npcs` 返回每个 NPC 的记忆条数、聊天消息数、最近活动时间。

控制台端点（角色卡 / 记忆 / 聊天记录 / 关系网 / 模型设置，以及清空花费统计的 `POST /api/usage/reset`）是独立的调试面，不属于 mod 契约。

## 上下文分层与预算

`context.py` 按层装配（纯函数，可单测）：

1. **system 固定层**：人设 + 规矩（`build_system_prompt`），整场不变，利于前缀缓存
2. **历史**：已有摘要（一条 assistant 消息）+ 未被摘要覆盖的全部聊天记录
3. **最后一条 user 消息**：资料块 + `玩家说：{原话}`，资料块顺序为
   - 【当前情况】：游戏观测（受 `NPC_BUDGET_STATE` 约束）
   - 【玩家对你做了什么】：玩家对该 NPC 的互动事件（独享 `NPC_BUDGET_EVENTS`，见[玩家行为库](#玩家行为库sims-4)）
   - 【最近发生】：近况层 —— 历史动作结果卡（旧版遗留，`category=action`）/ 进行中 / 待确认（与观测**共享** `NPC_BUDGET_STATE`，拿观测剩下的）
   - 【玩家行为记录】：玩家一般行为的目录行（一行，不设独立预算，token 计入 `events` 键）

**滚动压缩**：整个提示（system + 历史 + 资料块 + 玩家这句）用到 `NPC_CONTEXT_WINDOW` 的 `NPC_SUMMARY_RATIO`（默认 40%）时，回合结束后台把旧轮次压成滚动摘要（不挡首字），只留最近 `NPC_SUMMARY_KEEP_RECENT`（默认 3）轮逐字；摘要只保脉络，重要事实走记忆卡。`NPC_BUDGET_HISTORY` 是历史硬上限（默认窗口 × 0.7），只防摘要失败时撑爆上下文。

**截断规则**：没有内容的块整块省略；超预算按文本截断并留 `…（已截断）` 标记，同时给每层记一条 `context_section_truncated` 日志，绝不静默丢弃。【最近发生】的砍序是「最近结果 → 进行中 → 待确认」（组内从较旧的砍起），待确认最后才砍——没收到回应的最容易被重复下令。【玩家对你做了什么】的砍序是「近事（旧先砍）→ 低 severity 新事 → 高 severity 新事」，折叠行（超出条数上限的较轻事件）被砍掉时其包含的事件全部保持未读。

## 记忆

- **一个文件**：`store/{id}_memory.json` —— 一 NPC 一张卡，JSON 条目列表，可直接手改、存盘即生效。
- **字段**：条目 `{id, content, importance, category, created_at}` —— `content` 记的事；`importance` 0-9；`category` 分类（如 preference / event / promise）。**`category=action` 是旧版遗留特例**：动作结果卡（`完成: …` / `没做成: …`），新版本动作结果不再写卡（见[契约节](#执行结果与不确定契约)），这类历史条目仍不进 `recall` 结果，由【最近发生】近况层负责。
- **读写入口**：写有三条 —— `remember` 工具（`replaces` 填 `recall` 返回的 6 位短编号即原地更新）、控制台增删改、手改 JSON；读有一条 —— `recall` 工具（相关度 ≥ `NPC_MEM_RECALL_MIN_REL`，按相关度为主、重要度为辅排序，默认返回 5 条）。**记忆不自动注入上下文**：NPC 要提往事时自己查，查不到就说不知道。

## 玩家行为库（Sims 4）

给 NPC 的玩家行为统一存 `world_events` 一张表（`events.py`，SQLite 落 `store/events.db`，标准库不加依赖），按 `(game, save_id)` 隔离；两类事件按 `target_npc` 区分、投递方式不同：

| 事件 | 识别 | 投递方式 |
|---|---|---|
| 玩家**对这个 NPC** 发起的互动（拥抱、争执等） | `target_npc = 该 NPC` | **推送**：每回合自动进提示词【玩家对你做了什么】块 |
| 玩家**做了什么**（做饭、修理等一般行为） | `target_npc IS NULL` | **拉取**：AI 自己决定查不查，用 `check_player_log` 工具 |

表字段：原有 `id, ts, last_ts, game_time, type, label, summary, severity, count, merge_key, location, detail, delivered_at`，加 `game` / `save_id`（缺省 `default`）、`actor`（预留，目前只写 `player`）、`target_npc`、`visibility`（缺省 `witnessed`）；索引至少覆盖 `(game, save_id, target_npc, last_ts)`。目击者存 `event_witnesses(event_id, npc_id)`（主键 `(event_id, npc_id)`，随事件级联删除）。

这套机制只提供事实资料，**不自动替代长期记忆**：事件是否值得记入记忆卡，仍由模型通过 `remember` 判断。

- **隔离（game / save_id）**：写入时 `game` 取顶层 `mod`（缺省 `default`）、`save_id` 缺省 `default`。对话按 `save_id` 过滤推送、目录行与查询工具；请求带 `mod` 时再按 `game` 过滤，并同时包含 `game='default'` 的旧数据，不带 `mod` 则不按游戏过滤。合并键也带 `game` / `save_id`，不同存档/游戏互不合并、互不可见。
- **推送语义**：新事（未送达）按 severity 降序最多 `NPC_EVENT_PUSH_MAX` 条逐条展示、行首标 `[新]`，超出的折叠成一行「另有 N 条较轻的：…」；已送达且在 `NPC_EVENT_RECENT_MINUTES` 窗口内的近事标 `[之前]` 最多 `NPC_EVENT_RECENT_MAX` 条（资料块不进聊天记录，已读的也要继续显示一阵子，否则下一回合就失去这段上下文）。推送只取 `target_npc = 当前 NPC` 的事件。
- **已读标记**：只有完整走完 LLM/工具循环（无降级、无异常、无取消、无断连）的回合，才把实际送进提示词的新事标记已读——按装配时保存的 `(id, last_ts)` **版本化条件更新**，回合进行中同一事件又发生合并（`last_ts` 已变）不会被旧回合误标。被预算砍掉、折叠行未保留、异常/降级回合中的新事全部保持未读，下回合重推。
- **合并**：时间窗内同键（`to_npc` 按 `(game, save_id, target_npc, type, merge_key)`、`by_player` 按 `(game, save_id, type, merge_key, location)`）合并——`count+1`、字段取最新；`to_npc` 合并后 `delivered_at` 复位；`by_player` 目击者并集、公开性只升不降。
- **可见性（AI 不能全知）**：NPC 只能查到 `target_npc IS NULL` 且 `visibility='public'` 或自己在 `event_witnesses` 里的行为，**过滤在 SQL 层完成**。Sims 4 初版只生成 `witnessed`（需明确目击判定），空目击者不误标 `public`。
- **`check_player_log` 工具**：参数 `keyword`（匹配 type/label/summary 子串）/ `minutes`（时间窗）/ `limit`（默认 8、上限 20）；工具定义不变，`game` 与 `save_id` 由服务端传入、不让模型填；只读、不改任何状态；不是静默工具、占用工具轮数；它是服务端保留工具，mod 声明同名动作不能遮蔽。该 NPC 在 `NPC_PLAYER_LOG_DIGEST_MINUTES` 窗口内有可见行为时才进工具定义，同时提示词资料块最后加一行【玩家行为记录】目录（记录行数 + 次数最多的前 3 个 label）。工具未提供或总开关关闭时，模型硬调用只记账忽略 / 返回明确错误，**绝不绕过开关查库**。
- **清理**：写入时顺手清理（每库每分钟最多一次，限流按库文件绝对路径隔离）——删超过 `NPC_EVENTS_KEEP_DAYS` 的记录（级联删目击者）；条数上限按两类（`target_npc` 非空 / 为空）分别计算，超过 `NPC_EVENTS_MAX` 时从最旧的 `severity<8` 记录开始删，`severity>=8` 豁免条数上限。
- **旧数据迁移**：检测到旧表（`npc_interactions` / `player_acts` / `act_witnesses`）时，先用 SQLite backup API 备份为 `events.db.bak`（WAL 下不裸复制文件；已有备份不覆盖），再在单个事务里搬数据与目击者、核对行数后删旧表，失败整体回滚；重复启动、并发连接不会重复迁移。旧数据的 `game` / `save_id` 一律填 `default`。
- **故障降级**：事件读取失败只告警并省略事件资料（不把对话拖入 LLM 降级）；已读标记失败只告警；查询工具失败返回明确错误且不改数据；写入失败整批回滚。

**Sims 4 侧约定（先事件、后 talk）**：当一批事件必须影响紧接着的对话时，顺序必须是「游戏主线程捕获交互 → 提取纯数据 → 后台 worker 先 `POST /api/events`、等成功响应后再 `POST /api/talk`」，两者在同一个后台串行链路内完成；对话前置事件 POST 失败则本次不继续 talk（保证本回合语义）。与对话无关的独立事件超过 10 秒未随 talk 发出时后台单独发送（不重试、不排队）。事件语义只到「交互开始」为止：类型统一 `*_started`、文案用「发起/开始」，不写成「完成/成功」，不伪造送礼成功、物品转移或攻击命中。白名单 affordance 名与玩家操作来源必须以当前游戏版本**运行时实测**为准，未经实测不得上报；一秒轮询可能漏掉极短交互，这是已知限制，不得用推测补齐。

MOD 侧配置（`NPCSidekickSims4.json`，默认关闭事件上报，完成游戏内实测后再开启）：

| 键 | 说明 | 默认 |
|---|---|---|
| `player_events` | 事件采集总开关 | `false` |
| `player_event_affordances` | to_npc 白名单（阶段3）：玩家对映射 NPC 的社交 → 事件映射：`{"sim_Hug": {"type": "hug_started", "label": "发起拥抱", "summary": "玩家对你发起了拥抱互动", "severity": 2}}` | `{}` |
| `player_event_act_affordances` | by_player 白名单（阶段4）：玩家对物体/其他市民的行为 → 事件映射：`{"Object_Stove_Cook": {"type": "cook_started", "label": "开始做饭", "summary": "玩家开始做饭", "severity": 1}}` | `{}` |
| `player_event_witness_distance` | by_player 目击者距离阈值（米） | `10.0` |

来源过滤：只认 `SOURCE_PLAYER` / `SOURCE_PIE_MENU` 等已知玩家来源；自主、`SOURCE_SCRIPT`（本 MOD 创建）和未识别来源均不上报（未识别来源会采样记入日志）。目标 NPC 由 SI 的 actor/target 局部计算（sim_map 最长名包含匹配），不明确时放弃、不用 `default_npc` 兜底。

**by_player（玩家做了什么，阶段4）**：未命中 to_npc（或目标不是映射 NPC）但命中 `player_event_act_affordances` 的物体/社交 SI 开始 → 生成 `by_player` 事件；同一 affordance 两表都收时，目标是映射 NPC 的优先走 to_npc（阶段3 语义不变）。`merge_key` = affordance + 玩家 sim_id + 目标稳定标识（Sim 取 sim_id，物体取游戏对象 id，**绝不用内存地址**；取不到稳定标识就不生成事件，避免误并）；`location` 用当前 zone 字符串（读不到就缺省，不发伪地点），坐标/楼层放 `detail`。目击者按**保守规则**：明确参与者，或满足「同 zone + 在场实例存在 + 距离 `player_event_witness_distance` 内 + 楼层不冲突」的映射 NPC。这只是「附近可能目击」、不是视线证明：验证不了的条件（如距离读不到）一律不记目击者，不拿 observation 的「在场」名单凑数；没有可靠目击者时 `witnesses=[]` 是合法结果，该记录查不到就是查不到，初版绝不为演示改标 `public`。

## 回合 trace

每回合结束输出一条 `turn_trace` 结构化日志（降级回合、断连兜底也发，只发一条）：

| 字段 | 含义 |
|---|---|
| `npc_id` | NPC id |
| `rounds` | 本回合实际发起的 LLM 轮数 |
| `llm_fallback` | 是否走了角色卡 `rules` 兜底 |
| `summarized` | 本回合是否启动了后台摘要（不代表已跑完） |
| `ended_early` | 是否提前收尾（一轮里只有 `remember` 且台词已出 → 当场收尾） |
| `fast_ack` | 是否先跑了快回复段（仅 `NPC_FAST_ACK` 开启且 mod 在线并声明了动作时可能为 true） |
| `no_dialogue` | 是否一句台词都没产出 |
| `tools` | 每次工具调用 `{name, kind, ok, status, ms}`；`kind` 取 `action` / `memory` / `log`（check_player_log） |
| `tokens` | `{system, history, state, user, tools, total}` + 实际注入事件块时的 `events`（本地估算口径；`tools` = 工具定义，已计入压缩触发估算） |
| `summary_trigger` | `{prompt_tokens, limit}`：本回合提示 token 估算 vs 压缩阈值（窗口 × 比例），方便对照真实对话判断阈值是否合适 |
| `first_token_ms` / `total_ms` | 首帧耗时 / 整回合耗时 |
| `message_len` / `reply_len` | 玩家输入与台词长度（**不记原文**） |

设置 `NPC_TRACE_FILE` 时同一条记录再以 JSONL 追加写入该文件；写失败只告警，不影响回合。

## 角色卡

一张角色卡 = 一个 NPC = `personas/{id}.json` 一个文件，加文件即加角色，改完存盘即生效，不用重启。文件名即游戏侧认的 `npc_id`；以 `_` 开头的文件是示例/说明/备份（如 `_模板.json`、`_角色卡说明.md`），不算 NPC、不会被加载——角色列表/关系网会跳过它们，`/api/talk` 与控制台的角色卡接口也一律拒绝 `_` 开头的 id。

**除 `id` 外所有字段都是可选的**，人设有两条路线二选一：

- **自由人设**（`profile`）：一段自由文本，原样进系统提示词 —— 想怎么写就怎么写；写了它，`identity` / `personality` / `speech_style` / `voice_samples` / `taboos` 全部忽略。
- **结构化**（老字段）：不写 `profile` 就按老字段拼，老卡不用迁移。

其余字段（兜底台词 `rules`、同义词族 `entity_synonyms`、音色 `voice`、关系网 `relations`）两条路线通用。逐字段说明见 [personas/_角色卡说明.md](personas/_角色卡说明.md)，填好的示例在 `personas/_模板.json`。

## 测试

```bash
pytest
```

覆盖回合循环、上下文分层与预算、记忆检索与 replaces 更新、滚动摘要、近况层、动作去重、pending / call_id 对账、玩家行为库（world_events 存储/合并/清理/推送/可见性/game 与 save_id 隔离/旧库迁移/API/check_player_log 工具，含 FakeProvider 端到端）、回合 trace、控制台 API、Claude 原生协议转换（消息/工具/思考块/流式事件，全零网络）等。

MOD 侧离线测试（不依赖游戏运行时，位于**外部仓库** `D:\模拟人生4——MOD`，不随本库提供）：`python test_player_events_offline.py` ——覆盖事件开关、白名单映射、来源过滤、一次 SI 只报一次、纯 JSON 数据、events → talk 串行，以及阶段4 的 by_player 事件与保守目击者。

手测脚本（真实 HTTP、可打印可直接贴回来的 JSON 汇总）：

```bash
python scripts/manual_checks.py llm-down --runs 10    # 不配 LLM 的首帧延迟
python scripts/manual_checks.py disconnect            # 中途断开 SSE 后的服务端状态
python scripts/manual_checks.py uncertain --runs 3    # mock Mod 超时 → 不确定（需要真实 key）
```

## 目录结构

```
server.py       HTTP 服务：mod 契约端点 + 应用装配
turn.py         回合主体：LLM ↔ 工具多轮循环（产出 SSE 帧 + 回合 trace）
context.py      上下文分层装配（纯函数，可单测）
memory.py       记忆卡：条目 + 相关度检索
events.py       玩家行为库：world_events 存储 / 合并 / 清理 / 推送选取 / 可见查询 / 旧库迁移
chatlog.py      持久聊天记录 + 滚动摘要
tools.py        remember / recall / check_player_log + 动作工具定义（白名单闸门）
pending.py      待定动作登记（长动作回报对账）
tts.py          语音合成
http_util.py    HTTP 层共享小工具（请求体解析，游戏面与控制台共用）
console_api.py  控制台端点（调试面）
core/           LLM 接入（OpenAI 兼容 + Claude 原生）、配置、角色卡编译、日志
  anthropic_provider.py  Claude 原生 Messages API（system/工具/思考块协议转换）
  model_catalog.py  模型档案卡目录（窗口/价格/能力，本地快照 + 联网刷新）
personas/       角色卡（每 NPC 一个 JSON；`_` 开头的是模板/说明，不算 NPC）
web/console/    本地控制台（零构建，普通 <script> 按顺序加载）：
  index.html / styles.css
  base.js         小工具、API 封装、全局状态、通用组件、成本面板
  graph.js        关系网（布局 / 交互 / 渲染）
  pages/*.js      各页面：overview / mods / memory / chat / play / personas
  model_page.js   模型页（配置向导 + 模型档案卡 + 成本面板）
  app.js          入口：PAGES 注册、导航与路由
scripts/        手测与验证脚本（均不参与运行时）：
  manual_checks.py            手测：llm-down / disconnect / uncertain（真实 HTTP）
  prompt_compare.py           提示词前后对比：v4 初版 4 条规矩 vs 现行 6 条
  baseline_trace.py           基线采集：真实 key 跑受控会话，统计 trace 的 p50/p95
  fold_dryrun.py              老存档折叠干跑（复制 store 到临时目录，不联网、不动原档）
  verify_fast_ack_replay.py   快回复段（NPC_FAST_ACK）真实端点请求形状验证
  verify_reasoning_replay.py  DeepSeek 历史思考回传真实端点验证
tests/          pytest 测试
store/          运行时数据（聊天记录、记忆卡、摘要、events.db、llm_config.json、model_catalog.json、usage_ledger.jsonl、archive/）—— 不进仓库
avatars/        关系网节点头像（运行时生成）—— 不进仓库
start_brain.bat Windows 启动脚本（用项目 venv 起 uvicorn）
```

## License

[MIT](LICENSE)
