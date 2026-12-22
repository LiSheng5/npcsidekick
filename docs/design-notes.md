# 设计说明、已知差异与后续

> 记录**为什么这样设计**、**文档与代码曾有的差异**（已按「代码是真相」对齐并在正文标注）、以及**留给后续步骤的事项**。
> 规范条文见 [协议规范](spec/protocol.md)、[卡片规范](spec/cards.md)、[词表规范](spec/vocab.md)。

## 1. 设计决策

### 1.1 动作结果不写记忆卡

动作执行结果（`done` / `failed` / `running` / `unknown`）**不写入记忆卡**，只作为工具消息回到本轮上下文；
`/api/action_result` 只销账，不写卡。理由：

- `done` / `failed` 的结果已经作为工具消息进入本轮上下文，写卡是重复；
- 适配器常只回「已入队 / 已安排」，若写卡会留下「完成: 已让 NPC 去做 X」这类误导文案，模型会把「已安排」读成「已经做完」；
- 结果未定的 `running` / `unknown` 更不该落成「已完成」；它们进近况层的「进行中 / 待确认」，等适配器回报或 TTL 到期只告警。

### 1.2 白名单即唯一闸门

- 适配器必须在 `/api/capabilities` 声明动作，且提供 `execute_url` 并在心跳超时内在线，动作才可能进 LLM 工具定义；
- 只有声明过的动作才会被大脑同步转发执行；保留字 `remember` / `recall` / `check_player_log` 永远被过滤，适配器不能用同名动作遮蔽；
- 运行时参数校验开关 `NPC_VALIDATE_ACTION_ARGS` 默认开：不合法调用在执行前被拦下、回灌错误让模型重发；设为 `0` 是回到宽松转发的排障出口。

### 1.3 两条通道严格分离

- 台词只在 SSE `delta` 帧，逐字增量流给适配器；
- `action` 帧只是「本回合已执行的动作」的记录（带 `ok` / `status` / `call_id` / 原始 `action` 名 / `adapter`），适配器不需要照它做任何事；
- `audio` 帧是可选语音通道（`voice=true` 且装了 `edge-tts`），失败/超时不发帧、纯文本保底；
- 请求级错误（字段非法、角色卡缺失等）返回 400 JSON，不是 SSE —— 别把错误当流解析。

### 1.4 多适配器命名兼容与路由

- 单适配器回合用裸动作名（兼容老适配器）；多适配器用 `adapter__action` 命名空间，同名动作可共存；
- 发给适配器的 `action` 始终是原始声明名，适配器无需理解命名空间；路由信息（`adapter` / `execute_url`）随动作条目携带；
- `/api/talk` 的 `adapter` 只用于心跳与事件按 `game` 过滤，不限定动作范围；事件查询同理。

### 1.5 玩家行为库是事实资料，不替代长期记忆

- `world_events` 只提供「发生了什么」的事实；是否值得记入记忆卡仍由模型通过 `remember` 判断；
- 可见性在 SQL 层过滤（`by_player` 只看 `public` 或自己是目击者），AI 不能全知；`witnesses=[]` 是合法的保守结果；「不轻易标 `public`」是 Sims 4 适配器的约定（见 [适配器作者指南](adapter-guide.md#64-sims-4-约定可见性与-public)）；
- 旧库（`npc_interactions` / `player_acts` / `act_witnesses`）自动迁移前先 SQLite backup 到 `events.db.bak`，失败整体回滚。

### 1.6 其他实现取向

- **同 NPC 回合串行**（进程内 `asyncio.Lock`），避免并发写坏记忆卡 / 摘要 / 上下文；
- **待定动作纯内存 + TTL**：`PendingActions` 只在内存，`NPC_PENDING_TTL` 默认 120 秒；不启动后台任务，仅在 `/api/talk` 开始与 `/api/action_result` 到达时顺手清理；
- **Prompt 缓存的断点打在 system 与 tools**：快回复段关思考、主循环开思考会打掉消息缓存，而 system / tools 不受思考参数影响；
- **回合 trace 只记长度不记原文**（隐私 + 体积），落盘可选（`NPC_TRACE_FILE`）；
- **模型配置每次现读、可热切**：页面 > `store/llm_config.json` > 环境变量；key 在接口/日志/报错中一律脱敏，`api_key.txt` 权限只检测不代改；
- **角色卡元字段 / 记忆 `origin` 只读、不进提示词**：metadata 用于作者与分发信息，不改变运行时行为与 id 规则。

## 2. 上下文分层与预算

`context.py` 按层装配（纯函数，不读环境变量、可单测）：

1. **system 固定层**：人设 + 规矩（`build_system_prompt`），整场不变，利于前缀缓存；
2. **历史**：已有摘要（一条 assistant 消息）+ 未被摘要覆盖的全部聊天记录；
3. **最后一条 user 消息**：资料块 + `玩家说：{原话}`，资料块顺序为：
   - 【当前情况】：游戏观测（受 `NPC_BUDGET_STATE` 约束）；
   - 【玩家对你做了什么】：玩家对该 NPC 的互动事件（独享 `NPC_BUDGET_EVENTS`，不占 state 预算）；
   - 【最近发生】：近况层 —— 历史动作结果卡（旧版遗留，`category=action`）/ 进行中 / 待确认（与观测**共享** `NPC_BUDGET_STATE`，拿观测剩下的）；
   - 【玩家行为记录】：玩家一般行为的目录行（一行，不设独立预算，token 计入 `events` 键）。

**滚动压缩**：整个提示（system + 历史 + 资料块 + 玩家这句）用到 `NPC_CONTEXT_WINDOW` 的 `NPC_SUMMARY_RATIO`（默认 40%）时，
回合结束后台把旧轮次压成滚动摘要（不挡首字），只留最近 `NPC_SUMMARY_KEEP_RECENT`（默认 3）轮逐字；摘要只保脉络，重要事实走记忆卡。
`NPC_BUDGET_HISTORY` 是历史硬上限（默认窗口 × 0.7），只防摘要失败时撑爆上下文。

**截断规则**：
- 没有内容的块整块省略；超预算按文本截断并留 `…（已截断）` 标记，同时给每层记一条 `context_section_truncated` 日志，绝不静默丢弃；
- 【最近发生】的砍序是「最近结果 → 进行中 → 待确认」（组内从较旧的砍起），待确认最后才砍——没收到回应的最容易被重复下令；
- 【玩家对你做了什么】的砍序是「近事（旧先砍）→ 低 severity 新事 → 高 severity 新事」，折叠行（超出条数上限的较轻事件）被砍掉时其包含的事件全部保持未读。

## 3. 回合 trace

每回合结束输出一条 `turn_trace` 结构化日志（降级回合、断连兜底也发，只发一条）：

| 字段 | 含义 |
|---|---|
| `npc_id` | NPC id |
| `rounds` | 本回合实际发起的 LLM 轮数 |
| `llm_fallback` | 是否走了角色卡 `rules` 兜底 |
| `summarized` | 本回合是否启动了后台摘要（不代表已跑完） |
| `ended_early` | 是否提前收尾（一轮里只有 `remember` 且台词已出 → 当场收尾） |
| `fast_ack` | 是否先跑了快回复段（仅 `NPC_FAST_ACK` 开启且适配器在线并声明了动作时可能为 true） |
| `no_dialogue` | 是否一句台词都没产出 |
| `tools` | 每次工具调用 `{name, kind, ok, status, ms}`；`kind` 取 `action` / `memory` / `log`（`check_player_log`） |
| `tokens` | `{system, history, state, user, tools, total}` + 实际注入事件块时的 `events`（本地估算口径；`tools` = 工具定义，已计入压缩触发估算） |
| `summary_trigger` | `{prompt_tokens, limit}`：本回合提示 token 估算 vs 压缩阈值（窗口 × 比例），方便对照真实对话判断阈值是否合适 |
| `first_token_ms` / `total_ms` | 首帧耗时 / 整回合耗时 |
| `message_len` / `reply_len` | 玩家输入与台词长度（**不记原文**） |

设置 `NPC_TRACE_FILE` 时同一条记录再以 JSONL 追加写入该文件；写失败只告警，不影响回合。

## 4. 目录结构

```
server.py       HTTP 服务：适配器契约端点（capabilities / talk / action_result / events）+ 应用装配
turn.py         回合主体：LLM ↔ 工具多轮循环（产出 SSE 帧 + 回合 trace + 动作同步转发）
context.py      上下文分层装配（纯函数，可单测）
memory.py       记忆卡：条目 + 相关度检索 + replaces 更新（支持只读 origin）
events.py       玩家行为库：world_events 存储 / 合并 / 清理 / 推送选取 / 可见查询 / 旧库迁移
chatlog.py      持久聊天记录 + 滚动摘要（main / play 通道隔离）
tools.py        remember / recall / check_player_log + 动作工具定义（白名单闸门、参数归一与校验）
pending.py      待定动作登记（长动作回报对账）
tts.py          语音合成（edge-tts，可选依赖）
http_util.py    HTTP 层共享小工具（请求体解析，游戏面与控制台共用）
console_api.py  控制台端点（调试面，不属于适配器契约）
core/           LLM 接入、配置、角色卡编译、协议常量和日志
  protocol.py            PROTOCOL_VERSION / parse_major（版本协商单一来源）
  anthropic_provider.py  Claude 原生 Messages API（system/工具/思考块协议转换 + prompt 缓存）
  openai_provider.py     OpenAI 兼容 Provider（方言思考参数、prompt_cache_key、extra_body）
  provider/client 基建   base.py / client.py / factory.py / types.py
  config.py / config_flags.py / settings.py / llm_runtime.py  配置读取与三层模型设置
  personas.py            角色卡读取/枚举/编译系统提示词（元字段不进提示词）
  schema.py              ToolSchema / ToolResult 等工具调用格式
  paths.py               Paths 注入 + NPC id 校验（防目录穿越）
  vendor.py              厂商端点 / 关键词 / 下拉清单（单一来源）
  model_catalog.py       模型档案卡目录（本地快照 + 联网刷新）
  tokens.py              token 估算（本地口径）
  usage_ledger.py        用量与估算费用账本
  logging_config.py      结构化日志
personas/        角色卡（每 NPC 一个 JSON；`_` 开头的是模板/说明，不算 NPC）
web/console/     本地控制台（零构建，普通 <script> 按顺序加载）：
  index.html / styles.css
  base.js / graph.js / app.js
  model_page.js   模型页（配置向导 + 模型档案卡 + 成本面板）
  pages/*.js      各页面：overview / adapters / memory / chat / play / personas
scripts/         工具与验证脚本（均不参与运行时）：
  export_openapi.py           从 FastAPI 导出 spec/openapi.json（端点快照）
  mock_brain.py               不依赖 LLM 的最小大脑（适配器作者联调）
  adapter_selftest.py             适配器一致性自测（能力协商 / 动作执行 / 事件写入）
  manual_checks.py            手测：llm-down / disconnect / uncertain（真实 HTTP）
  prompt_compare.py           提示词前后对比：v4 初版 4 条规矩 vs 现行 6 条
  baseline_trace.py           基线采集：真实 key 跑受控会话，统计 trace 的 p50/p95
  fold_dryrun.py              老存档折叠干跑（复制 store 到临时目录，不联网、不动原档）
  verify_fast_ack_replay.py   快回复段（NPC_FAST_ACK）真实端点请求形状验证
  verify_reasoning_replay.py  DeepSeek 历史思考回传真实端点验证
spec/            v1 协议草案机器可读规范：openapi.json（端点快照）、schemas/、examples/、README.md
docs/            文档：spec/（规范）、reference/（配置）、各指南与设计说明（本文件）
tests/           pytest 测试（全零外网，允许回环；FakeProvider 注入 LLM）
store/           运行时数据（聊天记录、记忆卡、摘要、events.db、llm_config.json、model_catalog.json、usage_ledger.jsonl、archive/）—— 不进仓库
avatars/         关系网节点头像（运行时生成）—— 不进仓库
start_brain.bat  Windows 启动脚本（用项目 venv 起 uvicorn）
```

## 5. 测试与手测

```bash
pytest
```

覆盖回合循环、上下文分层与预算、记忆检索与 replaces 更新、滚动摘要、近况层、动作去重、pending / call_id 对账、
玩家行为库（world_events 存储/合并/清理/推送/可见性/game 与 save_id 隔离/旧库迁移/API/check_player_log 工具，含 FakeProvider 端到端）、
回合 trace、控制台 API、Claude 原生协议转换（消息/工具/思考块/流式事件，全零网络）、协议版本协商、参数归一与快照、
角色卡元字段与记忆 origin、spec schema/示例校验、mock 大脑与适配器自测工具等。

ADAPTER 侧离线测试（不依赖游戏运行时，位于**外部仓库** `D:\模拟人生4——ADAPTER`，不随本库提供）：
`python test_player_events_offline.py` —— 覆盖事件开关、白名单映射、来源过滤、一次 SI 只报一次、纯 JSON 数据、
events → talk 串行，以及阶段 4 的 by_player 事件与保守目击者。

手测脚本（真实 HTTP、可打印可直接贴回来的 JSON 汇总）：

```bash
python scripts/manual_checks.py llm-down --runs 10    # 不配 LLM 的首帧延迟
python scripts/manual_checks.py disconnect            # 中途断开 SSE 后的服务端状态
python scripts/manual_checks.py uncertain --runs 3    # mock Adapter 超时 → 不确定（需要真实 key）
python scripts/export_openapi.py                      # 重新生成 spec/openapi.json（重复生成字节一致）
python scripts/mock_brain.py --port 8765              # 最小大脑（联调 / 自测）
python scripts/adapter_selftest.py --help                 # 适配器一致性自测
```

## 6. 已知差异

以下是开工前逐文件核对得出的「旧 README / 旧说明 vs 代码」不一致清单（开工基线 `master @ ec57292`）。
T6 拆分时按「**代码是真相**」把文档改成代码口径并在对应规范里写明；仍保留记录以便追溯。

| # | 差异 | 证据（文件:行） | 现状 / 处置 |
|---|---|---|---|
| K1 | **npc_id 字符集**：旧文档写「字母（含大写）/数字/下划线/点/连字符」，代码 `^[\w.-]{1,64}$` 带 `re.UNICODE`，**中文 id 放行**（注释明写「中文 id 也要放行」）；前端提示也写「字母（含中文）」 | `core/paths.py:19`、`personas/_角色卡说明.md`、`console_api.py:60`、`web/console/pages/personas.js:20` | **已按代码口径写入文档**：[卡片规范 §0](spec/cards.md#0-标识符规则npc_id--save_id)、[创作者指南](creator-guide.md) 已写明中文/Unicode 口径与 `_` 前缀规则 |
| K2 | **`NPC_PROMPT_CACHE_TTL`**：旧 README 只写 `1h`，代码还认 `1hour` / `3600` | `core/anthropic_provider.py:885` | **已补全**于 [配置参考 §1](reference/config.md#1-环境变量全表) |
| K3 | **记忆条目字段**：旧 README 写死 `{id, content, importance, category, created_at}`；实际 `_normalize_entry` **保留一切未知字段**、只丢 `pinned`（这是 T3 能安全加 `origin` 的前提） | `memory.py:182` 起（`_normalize_entry`） | **已写明**于 [卡片规范 §2.1](spec/cards.md#21-条目字段)「未知字段原样保留」 |
| K4 | 旧 README 目录结构里 `core/` 只列 2 个文件，实际 19 个（`vendor.py` / `usage_ledger.py` / `paths.py` / `personas.py` / `tokens.py` 等未提） | 旧 `README.md` 目录结构节 | **已补全**于本文 §4 目录结构 |
| K5 | `/api/capabilities` 会把动作**重建**成 `{name, description, params}`，适配器声明的其它动作级字段**被静默丢弃**（参数级未知键也忽略） | `server.py` capabilities 的 `clean.append(...)`（基线 `server.py:328`） | **已处置（第二轮改为忽略 + 告警）**：第一批收紧曾改为 400；第二轮按「运行时宽容、开发期严格」改为忽略并在响应 `warnings` 告警 `unknown_key`（`x-` 静默），见 [协议规范 §2.1](spec/protocol.md#21-能力协商) 与 [兼容策略 §4.1](compat-policy.md#41-第二轮协议调整被放宽的行为运行时宽容开发期严格) |
| K6 | 「缺角色卡 → 400」只在游戏面成立；控制台对缺卡回 404（坏了回 400），两套口径旧文档未区分 | 游戏面 `server.py` `load_persona`（基线 `:100-112`） vs 控制台 `console_api.py` `read_persona`（基线 `:98`） | **已分别写明**：[协议规范 §3.2](spec/protocol.md#32-对话端点-post-apitalk)（400 JSON）与 [使用指南 §3](user-guide.md#3-控制台端点调试面不属于适配器契约)（404/400） |

> 另注：动作参数的老字符串写法与 `desc` 别名均已由维护者主动移除（T2 修订；无固定保留期）：报到时只认标准写法
> `description` 与对象参数，`desc` 或字符串直接 400。当前文档与 `spec/schemas` 均按此现状描述，兼容状态见 [兼容策略](compat-policy.md)。
> 这是维护者主动移除，不属于「兼容保留」项；取舍理由：后续直接重写适配器，无需为旧写法维持兼容路径。
> 角色卡、记忆卡等用户本地数据仍保留兼容读取，见 [兼容策略](compat-policy.md)。
> 能力协商与动作回报的第一批收紧（`protocol_version` 必填、`execute_url`/参数/动作字段严格校验、
> `call_id` 必填、移除 `note` / `entry` / `legacy` / FIFO 兜底）同属维护者主动移除，清单与取舍理由见
> [兼容策略 §4](compat-policy.md#4-已发生的移除记录)。
> 第二轮协议调整（版本仍 `1.0-draft`）把「未知键 400、可选字段 `null` 400、`label` 超长 400」等改为
> 运行时忽略 / 视为未提供 / 截断并写进响应 `warnings`（`adapter_selftest` 默认把非空 `warnings` 当失败），
> 另新增事件 `phase`、参数关键字与动作 `timeout_seconds`；见 [兼容策略 §4.1](compat-policy.md#41-第二轮协议调整被放宽的行为运行时宽容开发期严格)。

## 7. 后续（本步骤明确不做）

看到以下相关想法只记这里，**不在第一步实现**：

- 注册表 / 索引仓库（包发现、版本索引、评分等）；
- 网站（展示页、文档站、在线安装）；
- 包安装与导入导出（含 `author/id` 包标识真正落地、安装时生成本地 id）；
- Tavern 卡导入（角色卡 JSON 转换）；
- 动作权限模型（哪些动作允许被调用、玩家授权等细粒度控制）；
- 新增扩展点（新的 provider 能力、外部工具协议、插件机制）；
- 适配新游戏（除 Sims 4 外的接入）；
- 规范英文优先版本（当前为中文正文 + 英文标识符，Q5 已定）。

第二轮协议调整（`step1b`）明确记入后续、等第二个游戏适配后再评估的事项：

- `array` / `object` 参数类型（以及联合类型、条件依赖）；
- NPC 自主事件与世界事件的事件归属（`kind` 扩展）；
- 事件 `merge: false`（禁止合并的显式开关）；
- 动作 `long_running` 提示（替代仅靠 `timeout_seconds` 声明）；
- 参数条件依赖（一个参数是否必填 / 可选取决于另一个参数取值）。
