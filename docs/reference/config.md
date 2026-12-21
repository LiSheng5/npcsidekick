# 配置参考（环境变量与关键开关）

> `NPC_*` / LLM 相关环境变量**每次现读**（除 `api_key.txt` 权限检测与项目根定位外），改完不用重启。
> 布尔词表：`1` / `true` / `yes` / `on`（大小写、首尾空白不敏感）为开，其余一律关。
> 数值项：未设置 / 空 → 默认值；**非法 → 回落默认并告警一次**（同一取值只告警一次）。
> 功能开关多数**默认关**；默认开的只有 `NPC_PROMPT_CACHE`、`NPC_PLAYER_LOG` 与 `NPC_VALIDATE_ACTION_ARGS`。
> 模型参数的 `temperature` / `max_tokens` 是固定默认值（0.2 / 8192，在 `core/settings.py`），没有对应环境变量。

## 1. 环境变量全表

| 变量 | 作用 | 默认 | 取值 / 备注 |
|---|---|---|---|
| `AGENT_MODEL` / `NPC_MODEL` | 模型名（`NPC_MODEL` 为兼容旧名） | — | 模型名；`AGENT_MODEL` 优先 |
| `NPC_API_KEY` / `DEEPSEEK_API_KEY` / `OPENAI_API_KEY` / `ZHIPU_API_KEY` | API key（旧名兼容保留；也可放 `api_key.txt` 或控制台「模型」页） | — | 按列出的顺序取第一个非空；页面保存的 key 优先级更高 |
| `NPC_BASE_URL` / `DEEPSEEK_BASE_URL` / `OPENAI_BASE_URL` | 端点；空 = 按模型名猜厂商 | — | URL。Claude 原生端点填 `https://api.anthropic.com`（URL 含 `anthropic` 走原生协议；配了 OpenRouter 等网关仍走 OpenAI 兼容） |
| `NPC_REASONING_EFFORT` | 思考档位（按端点方言自动换算，见 §4） | 不指定 | `off` / `disabled` / `none` / `minimal` / `low` / `medium` / `high` / `xhigh` / `max` |
| `NPC_LLM_RETRY` | LLM 瞬时故障重试 | 关 | 布尔 |
| `NPC_LLM_RETRY_DELAYS` | 每次补试前等待秒数 | `2,6` | 逗号分隔秒数；无条数上限；非法/解析不出任何数值 → 回落 `2,6` 并告警一次 |
| `NPC_LLM_EXTRA_BODY` | 透传进请求体的 JSON 片段（各家方言自填） | 空 | JSON 对象文本；解析失败/非对象 → 告警并忽略；最后合并，可覆盖上面拼好的思考参数 |
| `NPC_PROMPT_CACHE` | Prompt 缓存开关 | 开 | 布尔；开启时对不认缓存字段的端点会自动去掉标记重发一次（详见 §5） |
| `NPC_PROMPT_CACHE_TTL` | Claude 缓存 TTL | 5 分钟 | `1h` / `1hour` / `3600`（大小写不敏感）→ 1 小时；其它值按 5 分钟处理（见已知差异 K2） |
| `NPC_MOD_HEARTBEAT_TIMEOUT` | mod 心跳超时 | `60` | 秒 |
| `NPC_EXECUTE_TIMEOUT` | 动作执行同步等待上限；动作级 `timeout_seconds` 超过它时按它钳制（并记日志） | `30` | 秒 |
| `NPC_PENDING_TTL` | 待定动作存活上限 | `120` | 秒 |
| `NPC_CONTEXT_WINDOW` | 当前模型上下文窗口（环境变量层） | `300000` | 整数 ≥ 8000；非法/低于下限回落默认并告警一次；三层合并见 §2 |
| `NPC_SUMMARY_RATIO` | 提示用到窗口的这个比例就触发滚动压缩 | `0.4` | 0–1；超界钳到边界并告警一次 |
| `NPC_SUMMARY_KEEP_RECENT` | 压缩后仍逐字保留的最近轮数 | `3` | 整数 ≥ 0 |
| `NPC_MEM_RECALL_MIN_REL` | recall 相关度门槛（低于门槛不返回） | `0.2` | 数值 |
| `NPC_RECENT_RESULTS` / `NPC_RECENT_MINUTES` | 近况层「最近动作结果」条数 / 时间窗 | `5` / `30` | 条 / 分钟 |
| `NPC_BUDGET_STATE` / `NPC_BUDGET_HISTORY` | 上下文 state 层 token 预算 / 历史硬上限 | `800` / 窗口 × 0.7 | token；`NPC_BUDGET_HISTORY` 未设 = `context_window × 0.7` |
| `NPC_PLAYER_LOG` | 玩家行为库总开关 | 开 | 布尔 |
| `NPC_BUDGET_EVENTS` | 【玩家对你做了什么】块 token 预算（不占 state） | `600` | token |
| `NPC_EVENT_PUSH_MAX` / `NPC_EVENT_RECENT_MAX` | 事件推送「新事」/「近事」条数上限 | `8` / `5` | 条 |
| `NPC_EVENT_RECENT_MINUTES` | 「近事」时间窗 | `30` | 分钟 |
| `NPC_PLAYER_LOG_DIGEST_MINUTES` | 【玩家行为记录】目录行统计窗 | `120` | 分钟 |
| `NPC_EVENT_MERGE_SECONDS` | 事件合并窗口（同键事件在窗口内合并计数） | `60` | 秒 |
| `NPC_EVENTS_MAX` / `NPC_EVENTS_KEEP_DAYS` | 事件每表条数上限（`severity ≥ 8` 豁免）/ 保留天数 | `5000` / `30` | 条 / 天 |
| `NPC_SILENT_REMEMBER` | remember 静默收尾 | 关 | 布尔 |
| `NPC_VALIDATE_ACTION_ARGS` | 动作参数执行前校验 | 开 | 布尔 |
| `NPC_FAST_ACK` | 快回复段 | 关 | 布尔 |
| `NPC_TRACE_FILE` | 回合 trace 落盘（JSONL，只记长度不记原文） | 不落盘 | 文件路径 |

> 运行时会用到的本地文件：`api_key.txt`（工程根，可选）、`store/llm_config.json`（页面模型设置与可选的明文 key）、
> `store/model_catalog.json`（模型档案卡目录快照）、`store/usage_ledger.jsonl`（用量与估算费用账本）、
> `store/events.db`（玩家行为库）、`store/{id}_memory.json`、`store/{id}_chat.jsonl`、`store/{id}_summary.json` 等。

## 2. 关键开关行为

- **`NPC_CONTEXT_WINDOW`**：换模型要同步改（滚动压缩阈值按它算）。三层合并：控制台「模型」页（存 `store/llm_config.json`）
  > 本变量；下限 8000，写坏 / 低于下限回落默认 300000 并告警一次。
- **`NPC_PROMPT_CACHE`**：Claude 原生在 system / tools 末尾各打一个断点并开顶层自动缓存；OpenAI 官方只发
  `prompt_cache_key`；不认这些字段的端点会自动去掉标记重发一次。详见 §5。
- **`NPC_VALIDATE_ACTION_ARGS`**：**默认开** = 缺必填 / 类型不符 / 不在枚举内 / 越出 `minimum`/`maximum`/`exclusiveMinimum`/`exclusiveMaximum`
  边界 / 字符串长度越出 `minLength`/`maxLength` / `pattern` 不匹配的调用**不下发给 mod**，
  回灌「参数不合法：…，请重发」让模型自己改（trace 记 `invalid_args`，计入工具轮数预算）；`integer` / `number` / `boolean`
  接受可无损转换的字符串并转型（`string` 接受有限数字转字符串，`bool` 一律拒收）；数值边界与长度在转型后比较，
  约束只对适用的类型生效（`minimum`/`maximum`/`exclusive*` 只对 `integer`/`number`；`minLength`/`maxLength`/`pattern` 只对 `string`；
  写在不适用的类型上声明期忽略 + 告警 `bound_ignored`）；`pattern` 用 `re.fullmatch` 整串匹配，被匹配值超过 256 字符直接判不通过；
  `default`/`examples` 只进工具定义、大脑不补默认值；未声明的多余参数丢弃并记警告（不拒绝）。
  设为 `0`（等假值）= 排障出口：回到宽松行为，声明只当说明，拿到什么发什么。
- **`NPC_SILENT_REMEMBER`**：开 = 一轮里只有 `remember` 且台词已出 → 当场收尾（trace 记 `ended_early`），不再多跑一轮；
  只有 remember、一句台词没有 → 之后各轮只给动作工具（防连环 remember，又不丢动作）。关 = 工具轮后照常再跑一轮拿台词。
- **`NPC_FAST_ACK`**：开 = 回合里先跑一段「思考显式关、不带动作工具」的快回复，台词立刻流给 mod，之后才进入主工具循环
  （按设定的思考档位 + 动作工具）决定动作。仅在 mod 在线且声明了动作时生效；快回复失败自动退回原行为；不占工具轮预算；
  trace 多一个 `fast_ack` 字段。
- **`NPC_PLAYER_LOG`**：关 = 不注入事件块 / 目录行、不给 `check_player_log` 工具，`/api/events` 照收。
- **`NPC_BUDGET_STATE` / `NPC_BUDGET_HISTORY`**：`NPC_BUDGET_STATE` 是观测 + 近况共享预算；`NPC_BUDGET_HISTORY` 是历史硬上限，
  未设 = 窗口 × 0.7（只防摘要失败时撑爆上下文）。
- **`NPC_LLM_RETRY_DELAYS`**：非法 / 解析不出任何数值 → 回落默认 `2,6` 并告警一次；无条数上限。
- **`NPC_TRACE_FILE`**：设置后每条 `turn_trace` 追加写入该 JSONL 文件；写失败只告警，不影响回合。

## 3. 上下文压缩与摘要相关

- 滚动压缩阈值 = `context_window × NPC_SUMMARY_RATIO`（默认窗口 300000 × 0.4 = 120000 token）。
- 提示（system + 历史 + 资料块 + 玩家这句）达到阈值时，回合结束后台把旧轮次压成滚动摘要（不挡首字），
  只留最近 `NPC_SUMMARY_KEEP_RECENT`（默认 3）轮逐字；摘要存 `store/{id}_summary.json`，下次拼在历史最前面。
- `NPC_BUDGET_HISTORY` 是历史硬上限（默认窗口 × 0.7），只防摘要失败时撑爆上下文。
- 摘要只保脉络，重要事实靠 `remember` 落记忆卡；记忆不自动注入上下文。分层与截断细节见 [设计说明](../design-notes.md#2-上下文分层与预算)。

## 4. 思考档位（按端点方言自动转换）

`NPC_REASONING_EFFORT`（或控制台「模型」页，优先级：页面 > 落盘 `store/llm_config.json` > 环境变量）按端点方言自动转换：

| 设定值 | DeepSeek / 兼容网关 | OpenAI 官方 | OpenRouter | GLM（< 5.2 / ≥ 5.2） | Qwen / DashScope | Gemini 兼容层 | Claude 原生 |
|---|---|---|---|---|---|---|---|
| `off` / `disabled` / `none` | `thinking: disabled` | 不发 | 不发 | `thinking: disabled` | `enable_thinking: false` | 不发 | 不发 |
| `minimal` | `low` | `minimal` | `high` | 仅开 / `low` | budget 1024 | `low` | budget 1024 |
| `low` | `low` | `low` | `low` | 仅开 / `low` | budget 2048 | `low` | budget 2048 |
| `medium` | `high` | `medium` | `medium` | 仅开 / `high` | budget 4096 | `medium` | budget 4096 |
| `high` | `high` | `high` | `high` | 仅开 / `high` | budget 8192 | `high` | budget 8192 |
| `xhigh` | `high` | `high` | `high` | 仅开 / `high` | budget 16384 | `high` | budget 16384 |
| `max` | `max` | `high` | `high` | 仅开 / `high` | budget 32768 | `high` | budget 32768 |

- DeepSeek / 兼容网关（OpenAI 兼容默认）：`reasoning_effort` 与 `thinking` 都在请求体**顶层**（互不嵌套），
  开启时 = `thinking:{type:enabled}` + 映射后的 `reasoning_effort`。
- OpenAI 官方只认顶层 `reasoning_effort`（没有 thinking 开关，也没有显式关闭参数）；OpenRouter 走 `reasoning:{effort}`，
  只支持 `low`/`medium`/`high`，高档位归一到 `high`。
- GLM 5.2 以下只支持思考开/关（「仅开」= 只发 `thinking:{type:enabled}`）；5.2 起支持分级，按 DeepSeek 列映射。
- Qwen / DashScope 兼容模式**不认** `reasoning_effort`，只认 `enable_thinking`（布尔）+ `thinking_budget`（token 数），
  所以档位被换算成预算；预算上限 32768（超范围 DashScope 会直接报错）。
- Gemini 的 OpenAI 兼容层只认顶层 `reasoning_effort`，行为同 OpenAI 官方；原生 `thinkingConfig` 走另一套协议，不在本服务路径上。
- Claude 原生（`thinking:{type:enabled, budget_tokens}`）：Anthropic 只有「思考预算」一个旋钮，档位换算成预算。
  预算会被 `max_tokens` 压顶（必须留 1024 给正文，`max_tokens` 太小就干脆不开思考）；开思考时**不发 `temperature`**（Anthropic 要求为 1）。
- 控制台勾了「该模型不认思考参数」→ 一个思考参数都不发（连关闭开关也不发）。
- 档位玩家自选，不做自动切换；对话场景推荐 `off` 或 `low`（控制台「模型」页有同样提示）。
- 单次 LLM 请求超时 60s（OpenAI / Anthropic provider 各自常量，流式按块间隔计时）；重试等待会在此之上叠加，没有全局回合预算兜底。

## 5. Prompt 缓存（`NPC_PROMPT_CACHE`，默认开）

NPC 陪伴场景的 system（角色卡 + 规矩）与工具定义逐回合完全不变，历史消息逐回合追加 —— 正是缓存的理想形状。
命中部分按缓存价计费（Anthropic 缓存读约为正价的 0.1 倍），用量与费用在控制台「模型」页与 `/api/state` 的 `usage` 里可见。

| 端点 | 做法 |
|---|---|
| Claude 原生 | `system` 变 block 数组并在**末尾挂断点**；`tools` 末尾挂断点；再开**顶层 `cache_control`**（自动缓存，断点随对话自己前移）。共 3 个断点（上限 4） |
| OpenAI 官方 | 本来就**自动缓存**，无需标记；只加 `prompt_cache_key`（= 模型 + 端点 + system 的哈希）提高路由粘性 |
| 其它（DeepSeek / OpenRouter / 自建代理） | 一律不发缓存字段（不认的字段可能 400） |

两个容易踩的点：

- **思考模式切换会让消息缓存失效**。本服务是三段式（快回复段关思考、主循环开思考），每次切换都会打掉消息缓存 ——
  所以显式断点必须打在 `system` 与 `tools` 上（**这两处不受思考参数影响**），不能只靠顶层自动缓存。
- **前缀太短不会缓存也不报错**。Anthropic 最小约 1024 token（Haiku 2048）、OpenAI 1024 起。按项目自带的 `estimate_tokens`
  口径（CJK 1 token/字、ASCII 4 字符/token，与 trace 里 `system` / `tools` 同源；2026-12-19 按现行 6 条规矩复测，
  脚本 = `build_system_prompt` + `build_tool_definitions` 的 JSON 文本）估算，`cang` 卡 system **约 605**、
  `remember` + `recall` + 3 个动作工具 **约 566**（`remember` 一个就占约 297），合计 **约 1171** —— 刚过门槛；
  只有记忆工具、没有动作时 system + tools 约 **1006**（离 1024 只差 18 token，已不能算「明确够不到」），
  带上 `check_player_log` 且无动作时约 **1231**、带 3 个动作时约 **1396**（明确过线）。所以别指望单靠 system + tools 稳定命中，
  且本地估算比真实分词器偏大（JSON schema 通常更省），实际要靠自动缓存把历史也纳入前缀才有收益；数字随规矩段 / 工具定义变化，
  改完规矩请按同口径重测。

端点不认缓存标记（自建 Anthropic 兼容代理、部分云厂商代理）时，400 会被识别并**自动去掉标记重发一次**
（日志 `anthropic_cache_rejected`）；要彻底关掉设 `NPC_PROMPT_CACHE=0`。TTL 默认 5 分钟（每次命中续上，陪伴场景够用），
`NPC_PROMPT_CACHE_TTL=1h` / `1hour` / `3600` 改一小时（写入贵一倍）。

> **思考模式回传**：请求带 `tools` 时，DeepSeek 官方要求把历史 assistant 的 `reasoning_content` 原样回传（缺了直接 400）。
> 所以回合内的工具轮与历史消息都会带上思考内容，并计入 `NPC_BUDGET_HISTORY` 预算；非 DeepSeek 端点不回传这个字段。
> Claude 则是另一套要求：开思考又给工具时，tool_use 必须连着它自己的 thinking 块（含 signature）回传；
> 块只在本进程内存着，取不到（进程重启/换实例）时该次请求就不开思考，避免 400。

## 6. 已知配置差异（文档历史漂移记录）

- **K2**：旧 README 把 `NPC_PROMPT_CACHE_TTL` 写成只认 `1h`；代码实际认 `1h` / `1hour` / `3600`（`core/anthropic_provider.py`），
  已在本文 §1 补全。记录见 [设计说明 · 已知差异](../design-notes.md#6-已知差异)。
- `NPC_CONTEXT_WINDOW` 的页面/文件覆盖行为、`NPC_SUMMARY_RATIO` 的钳制告警属于运行时行为，不在环境变量表面文档中体现；本文已写明。
