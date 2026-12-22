# 适配器作者指南

> **如果你在写游戏 mod 来接入大脑，看的就是这篇。**
> 面向写适配器（把游戏接入大脑的程序：游戏 mod、脚本插件、外部进程或它们的组合）的作者：
> 怎么跟大脑握手、怎么接动作执行、怎么上报事件、怎么自测。
> 规范条文以 [协议规范](spec/protocol.md) 为准；可运行示例/工具在 `scripts/` 与 `spec/examples/`。

> **术语统一**：本协议把「接入大脑的程序」统一叫**适配器**，字段名是 `adapter`。
> 旧字段名 `mod` 已移除——请求里出现 `mod` 一律 **400**（提示改用 `adapter`），不留别名、不设弃用期、不静默忽略。
> 工具命名空间同步改为 `adapter__action`。指**游戏社区的第三方内容 mod** 时仍然写「游戏 mod」。

## 1. 工作方式（一分钟版）

大脑（本服务）是一个本地 FastAPI 进程；适配器不直接调 LLM，只做四件事：

1. **报到**：`POST /api/capabilities` 告诉大脑「我是谁、我有哪些动作、动作发到哪个 `execute_url`」；
2. **对话**：`POST /api/talk` 发玩家消息，读 SSE 帧拿台词；
3. **执行**：大脑在决定用某个动作时，**同步 POST 你的 `execute_url`**，你执行完回 JSON；
4. **事件（可选）**：`POST /api/events` 上报玩家行为，供 NPC 的「玩家对你做了什么 / 玩家行为记录」使用。

关键语义：

- **白名单即唯一闸门**：只有你在 `/api/capabilities` 声明过、且给了 `execute_url`、且在心跳超时内在线（默认 60s）的动作，
  才会变成 LLM 的工具；没声明过的动作 LLM 不可能调用。
- **动作结果不写记忆卡**：执行结果作为工具消息回到本轮上下文，不会变成「已完成」的文书记忆。
- **两条通道分离**：台词只在 SSE `delta` 帧；`action` 帧只是「本回合执行了哪些动作」的记录，适配器不需要照它做任何事。
- **多适配器自动命名**：单适配器用裸动作名，多适配器由大脑加 `adapter__action` 前缀；发给你的 `execute_url` 与 `action` 帧里的
  `action` 始终是你声明的原始动作名，你不需要理解前缀。

## 2. 最快上手：本地 mock 大脑 + 自测工具

不用配 LLM、不用开游戏就能把协议跑通：

```bash
# 终端 A：起一个最小大脑（固定台词、不调用 LLM）
python scripts/mock_brain.py --port 8765

# 终端 B：对你的适配器跑一致性自测
python scripts/adapter_selftest.py --brain http://127.0.0.1:8765 \
    --adapter sims4 --action cook --execute-url http://127.0.0.1:8766/execute
```

- `scripts/mock_brain.py` 实现了适配器面全部端点（capabilities / talk 的 SSE 四类帧 / action_result / events），
  支持 `--audio`（输出占位 audio 帧）、`--call-execute`（报到时若给了 `execute_url`，对你的执行接口发起一次样例调用并把回应打到 stdout）、
  `--reply`（固定台词）、`--execute-timeout`。它的 `/api/talk` 对任意 `npc_id` 放行（真实大脑缺角色卡会回 400），
  台词固定、不会调用动作逻辑；这些差异在 `--help` 里写明。
- `scripts/adapter_selftest.py` 做四步检查并输出通过 / 警告 / 失败清单与对应规范条目（`docs/spec/protocol.md §2.1 / §3.1 / §4.1`）：
  - (a) 向大脑报到并校验响应（含 `protocol_version` / `warnings`；`warnings` 元素须为 `{code, path, message}`）；
  - (b) 向 `execute_url` 发一个样例执行请求（`{npc_id, action, params, adapter, call_id}`），校验回应只含合法
    `status`（`done` / `running` / `failed`），并检查超时行为；`ok:false` 判失败并输出 `note`；
    `status` 不是规范小写（如 `"DONE"`、`" done "`）判**警告**（大脑容忍，但开发期应写规范小写）；
  - (c) 构造一批合法 events 与一批非法 events 调 `POST /api/events`；
  - (d) 输出清单（汇总区分通过 / 警告 / 失败）。
  任何响应里的非空 `warnings` **默认视为失败**（开发期严格），加 `--allow-warnings` 可放行（`warnings` 形态仍校验）；
  退出码只有全部通过才为 0，出现任何**警告或失败**都为 1（`status` 非规范小写这类 warning 也会阻断 CI）。
  不给 `--execute-url` 时它会起一个内置示例执行端（loopback 临时端口）验证流程；测自己的适配器请传 `--execute-url`。
  对**真实大脑**跑时，会写入两条 `save_id=selftest`、`adapter=自测名` 的示例事件。
- 两个工具都只用标准库 + 现有依赖，`--help` 有完整参数说明。

## 3. 报到：`POST /api/capabilities`

请求体示例（`spec/examples/capabilities.request.valid.json`）：

```json
{
  "adapter": "sims4",
  "game": "sims4",
  "execute_url": "http://127.0.0.1:8766/execute",
  "protocol_version": "1.0-draft",
  "actions": [
    {
      "name": "cook",
      "description": "用厨房做饭",
      "params": {
        "dish": {"type": "string", "description": "菜名"}
      }
    },
    {
      "name": "give",
      "description": "给东西",
      "params": {
        "amount": {"type": "integer", "description": "数量", "minimum": 1, "maximum": 99},
        "note": {"type": "string", "description": "备注", "optional": true}
      }
    }
  ]
}
```

要点（详见 [协议规范 §2.1](spec/protocol.md#21-能力协商)）：

- `adapter`、`protocol_version`、`actions`（非空数组）必填；`execute_url` 不填 = 该适配器 **没有可执行动作**（不贡献工具）。
- **旧字段 `mod` 已移除**：请求体里写 `mod` 一律 **400**（提示改用 `adapter`），不留别名、不设弃用期、不静默忽略。
- `game` 可选（哪个游戏），与 `adapter`（哪个接入实现）分开：不写 / `null` = 未提供，空白串视为未提供，非 `null` 非字符串 → 400。
  **本次只接收、记录并在响应中回显，不参与任何路由或隔离逻辑。**
- `protocol_version` 必须带当前版本 `"1.0-draft"`（或同主版本号，如 `"1.7"`）；缺省 / `null` / 解析不出 / 主版本不兼容一律 400。
- `execute_url` 不写或写 `null` = 没有可执行动作；非 `null` 必须是 `http(s)` URL（空串、空白串、`file://` 等其它 scheme 都会 400）。
  服务端只校验 URL 格式，可达性由 `adapter_selftest` 检查。
- 动作名 `actions[].name` 按你自己的原始名声明，**不要**带命名空间。
- 动作描述只认 `description`（必填、非空白字符串）；`desc` 别名已移除，写了直接 400。
- 动作条目允许 `name` / `description` / `params` / `timeout_seconds`；其它字段（如 `cooldown`、`tags`）忽略并在响应
  `warnings` 里告警 `unknown_key`（`x-` 开头的私有元数据静默忽略，可用来携带 `x-category` / `x-cooldown` 等）。
- 动作级可选 `timeout_seconds`（正数秒）：覆盖该动作的执行超时，但运行时取 `min(timeout_seconds, NPC_EXECUTE_TIMEOUT)`
  （超过全局值按全局钳制并记日志）；不写或 `null` 用全局值；不进 LLM 工具定义。
- `params` 的每个值必须是**对象**；老字符串写法与 `desc` 别名均已移除（直接 400）。
  对象允许 13 个键：`type`、`description`、`enum`、`minimum` / `maximum`、`optional`、`default`、`examples`、
  `minLength` / `maxLength`、`pattern`、`exclusiveMinimum` / `exclusiveMaximum`；其它未知键忽略 + 告警（`x-` 静默）。
  `type` 必须精确小写（`string` / `integer` / `number` / `boolean`，不写或 `null` 默认 `string`）；
  可选字段写 `null` 视为未提供；约束写在不适用的类型上忽略 + 告警 `bound_ignored`；非 `null` 的错误类型仍然 400。
  `optional: true` 的参数不进 `required`。
- `default` / `examples` 只写进 LLM 工具定义供模型参考：**大脑不替适配器自动补默认值**（缺省值由适配器自己处理），
  也不改变 `required`。`minLength` / `maxLength` / `pattern`（整串匹配，防 ReDoS：≤200 字符、拒绝反向引用与嵌套量词）
  与 `exclusiveMinimum` / `exclusiveMaximum` 在 `NPC_VALIDATE_ACTION_ARGS` 开启（默认）时参与调用校验。
- 响应里的 `warnings` 是 `{code, path, message}` 数组；开发期请把它当失败处理（`adapter_selftest` 默认如此，`--allow-warnings` 可放行）。
- 400 报错会点名 `actions[i]` / 动作名 / 参数名（如 `params.dish`）与未知键名，并给出应改成的正确示例，照着改即可。
- 保留字 `remember` / `recall` / `check_player_log` 即使声明也会被过滤。

响应示例：

```json
{"ok": true, "adapter": "sims4", "game": "sims4", "actions": ["cook", "give"],
 "protocol_version": "1.0-draft", "warnings": []}
```

- 响应不再含 `legacy` 字段；`warnings` 为告警数组（无告警时为空数组 `[]`；元素形如 `{code, path, message}`）。
  常见 `code`：`unknown_key`、`bound_ignored`；完整列表见 [协议规范 §6.1](spec/protocol.md#61-告警-code-一览)。
  开发期请把非空 `warnings` 当失败处理（`adapter_selftest` 默认如此，`--allow-warnings` 可放行）。
- `game` 原样回显请求里的 `game`（未提供时为 `null`）；本次不参与任何路由或隔离逻辑。

**心跳**：报到、`/api/talk`、`/api/action_result`、`/api/events` 带 `adapter` 都会刷新心跳；超过 `NPC_ADAPTER_HEARTBEAT_TIMEOUT`
（默认 60 秒）没刷新即视为离线，离线适配器的动作不会进 LLM 工具。`/api/talk` 响应头 `X-Adapter-Heartbeat-Timeout`
给出当前阈值（秒）；`X-Protocol-Version` 给出大脑协议版本。

## 4. 对话：`POST /api/talk` 与 SSE

请求（最小）：

```json
{"npc_id": "cang", "message": "你能帮我做顿饭吗", "adapter": "sims4"}
```

可选字段（**不写或写 `null` 都用缺省；非 `null` 写错类型仍 400**）：`observation`（游戏观测，任意 JSON，
进【当前情况】资料块）、`save_id`（存档隔离，缺省 `default`，非 `null` 必须是合法字符串）、`channel`（缺省 `main`，
只能是 `main` / `play`，`play` 仅控制台试对话用）、`voice`（缺省 `false`，必须是布尔值，`true` 才尝试合成语音，
需装 `edge-tts`）、`adapter`（不写 / `null` / 空白表示不带，非 `null` 必须是字符串）。
非 `null` 的错误类型（例如 `voice: "true"`、`voice: 1`）仍 400；`null` 视为未提供。`adapter` **不限定动作范围**
（动作工具始终合并所有在线且给了执行接口的适配器），只用于心跳与事件按游戏过滤。
顶层未知键忽略并记结构化日志（`x-` 开头静默）；`/api/talk` 是 SSE，没有 JSON 响应体可带 `warnings`。

成功返回 `text/event-stream`。每帧一行 `data: <JSON>` 加空行，**没有 `event:` 名**：

```
data: {"type": "delta", "text": "行啊，"}
data: {"type": "delta", "text": "我这就去。"}
data: {"type": "action", "action": {"name": "cook", "action": "cook", "params": {"dish": "面"}, "ok": true, "status": "done", "call_id": "9f2c…", "adapter": "sims4"}}
data: {"type": "done"}
```

- 帧顺序：`delta`… → `action`… → `audio`? → `done`；`done` 恒为最后一条。
- `action` 帧是**记录**（`name` 工具名 / `action` 原始动作名 / `params` / `ok` / `status` / `call_id` / `adapter`）；
  `deduped` 不出帧；适配器不需要照它做任何事。
- `audio` 帧仅在 `voice=true`、装了 `edge-tts` 且合成成功时出现，载荷 `{"type":"audio","audio":"<base64>","voice":"..."}`。
- 请求非法、角色卡不存在等 → **400 JSON**（不是 SSE），别按流解析。
- 同 NPC 回合串行；并发请求会排队。

## 5. 执行动作：实现 `execute_url`

大脑会用 `POST http://你的地址` 同步调用 `execute_url`，请求体（`spec/schemas/execute.request.json`）：

```json
{
  "npc_id": "cang",
  "action": "cook",
  "params": {"dish": "面"},
  "adapter": "sims4",
  "call_id": "9f2c5d1e4b8a4f0f9c0d1e2f3a4b5c6d"
}
```

你应立即回 JSON（`spec/schemas/execute.response.json`）：

```json
{"ok": true, "status": "done", "note": "面煮好了"}
```

规则：

- `action` 始终是你在报到时声明的**原始动作名**；`params` 默认已由大脑按声明校验/转型（`NPC_VALIDATE_ACTION_ARGS` 默认开，
  含类型 / 枚举 / 数值边界 / 开区间 / 字符串长度 / `pattern`，未声明参数已丢弃；设为 `0` 时原样转发）。`default` 不会被大脑补进 `params`。
- `status` 只认 `done` / `running` / `failed`（`done` 是缺省；`failed` 强制按 `ok=false` 处理；未知取值会被告警并当 `failed`）。
- **超时 = `unknown`，不是失败**：大脑等待 `NPC_EXECUTE_TIMEOUT`（默认 30 秒）仍没收到回应会记为 `unknown` 并登记待定，
  它**不推断没做成**。预计耗时超过上限的动作，请先立刻回 `{"ok": true, "status": "running", "note": "已经开工"}`，
  做完后再调 `POST /api/action_result`（带回同一个 `call_id`）销账。
- 重复动作保护：同 NPC、同适配器、同名、同参数的动作还在 `running` / `unknown` 时，大脑不会再次调用你（内部记 `deduped`）。
- 模块侧不要改 `call_id`；回报时必须原样带回（`call_id` 必填，缺省 / 空白 / 非字符串 → 400；不再有按动作名 FIFO 兜底的兼容路径）。

## 6. 玩家行为事件（Sims 4 约定）

`POST /api/events` 写玩家行为库（`store/events.db`，按 `game` / `save_id` 隔离）。完整校验表与合并/清理/可见性规则见
[协议规范 §4](spec/protocol.md#4-玩家行为库events)；示例见 `spec/examples/events.request.valid.json`。

- 顶层 `"adapter": "sims4"` → 事件 `game="sims4"`（不传/空白 → `game="default"`）；`save_id` 缺省 `default`。
- 每批 `events` 1–50 条，**整批原子**：任何一条非法 → 400（`detail` 指明 `events[i].字段`），整批不落库；
  数据库异常 → 整批回滚并回明确 5xx。
- 两类事件：
  - `kind: "to_npc"`：玩家**对这个 NPC** 的互动（如拥抱、争执）→ 推送到【玩家对你做了什么】块（每回合自动带进提示词）。
  - `kind: "by_player"`：玩家**做了什么**（如做饭、修理等一般行为）→ 不自动推送；AI 通过 `check_player_log` 工具按可见性拉取。
- **当前接口不承诺幂等**：结果不确定时适配器不得对同一批请求自动重发；同键事件去重靠 `merge_key` + 合并窗口（`NPC_EVENT_MERGE_SECONDS`，默认 60 秒）。
- **只能报真实发生的事**：只有实际捕获到白名单交互后才允许发送，不能定时伪造。

### 6.1 事件先于对话（串行约定）

当一批事件必须影响紧接着的对话时，顺序必须是：

```
游戏主线程捕获交互 → 提取纯数据 → 后台 worker 先 POST /api/events，等成功响应后再 POST /api/talk
```

两者在同一个后台串行链路内完成；若对话前置 events POST 失败，本次不继续 talk（保证本回合语义）。
与对话无关的独立事件超过 10 秒未随 talk 发出时，后台单独发送（不重试、不排队）。

### 6.2 事件语义边界与白名单

- **事件必须是游戏侧实际观察到的事实，不得伪造结果**：不伪造送礼成功、物品转移或攻击命中；没观察到就不报。
- 用 `type` + 可选 `phase` 描述「发生了什么、到哪一步」：`phase` 取值 `started`（缺省）/ `finished` /
  `interrupted` / `failed`。推荐动词级 `type`（如 `hug` + `phase: "finished"`）；`*_started` 是交互类事件的
  可选旧写法（仍有效，等价于动词级 `type` + `phase: "started"`）。不同 `phase` 的事件互不合并。
- 白名单 affordance 名与玩家操作来源 MUST 以当前游戏版本**运行时实测**为准，未经实测不得上报；
  一秒轮询可能漏掉极短交互，这是已知限制，不得用推测补齐。
- 来源过滤：只认 `SOURCE_PLAYER` / `SOURCE_PIE_MENU` 等已知玩家来源；自主行为、`SOURCE_SCRIPT`（本 ADAPTER 创建）和未识别来源均不上报
  （未识别来源会采样记入日志）。
- 目标 NPC 由 SI 的 actor/target 局部计算（`sim_map` 最长名包含匹配），不明确时放弃、不用 `default_npc` 兜底。

### 6.3 by_player（阶段 4）：保守目击者

- 未命中 `to_npc`（或目标不是映射 NPC）但命中 `player_event_act_affordances` 的物体/社交 SI 开始 → 生成 `by_player` 事件；
  同一 affordance 两表都收时，目标是映射 NPC 的优先走 `to_npc`。
- `merge_key` = affordance + 玩家 sim_id + 目标稳定标识（Sim 取 `sim_id`，物体取游戏对象 id，**绝不用内存地址**；
  取不到稳定标识就不生成事件，避免误并）；`location` 用当前 zone 字符串（读不到就缺省，不发伪地点），坐标/楼层放 `detail`。
- 目击者按**保守规则**：明确参与者，或满足「同 zone + 在场实例存在 + 距离 `player_event_witness_distance` 内 + 楼层不冲突」
  的映射 NPC。这只是「附近可能目击」、不是视线证明；验证不了的条件一律不记目击者，不拿 `observation` 的「在场」名单凑数。
  没有可靠目击者时 `witnesses=[]` 是合法结果。

### 6.4 Sims 4 约定：可见性与 `public`

「**禁止轻易标 `public`**」是 **Sims 4 适配器的约定，不是协议要求**。协议只描述 `witnessed` / `public` 的语义
（见 [协议规范 §4.2](spec/protocol.md#42-查询合并可见性与清理)）：`witnessed` 只对 `witnesses` 名单里的 NPC 可见，
`public` 对所有 NPC 可见。Sims 4 适配器侧遵守的约定是：

- 初版只生成 `witnessed`（需要明确的目击判定），空目击者不误标 `public`；
- 没有可靠目击者时 `witnesses=[]` 是合法结果；
- **绝不为演示改标 `public`**。

### 6.5 ADAPTER 侧配置（`NPCSidekickSims4.json`）

默认关闭事件上报，完成游戏内实测后再开启：

| 键 | 说明 | 默认 |
|---|---|---|
| `player_events` | 事件采集总开关 | `false` |
| `player_event_affordances` | `to_npc` 白名单：玩家对映射 NPC 的社交 → 事件映射：`{"sim_Hug": {"type": "hug", "phase": "started", "label": "发起拥抱", "summary": "玩家对你发起了拥抱互动", "severity": 2}}`（旧写法 `type: "hug_started"` 仍有效） | `{}` |
| `player_event_act_affordances` | `by_player` 白名单：玩家对物体/其他市民的行为 → 事件映射：`{"Object_Stove_Cook": {"type": "cook", "phase": "started", "label": "开始做饭", "summary": "玩家开始做饭", "severity": 1}}`（旧写法 `type: "cook_started"` 仍有效） | `{}` |
| `player_event_witness_distance` | `by_player` 目击者距离阈值（米） | `10.0` |

## 7. 校验口径与调试清单

- **运行时宽容、开发期严格**：大脑对适配器的小偏差尽量放行，并把偏差写进响应 `warnings`（`{code, path, message}`）；
  `adapter_selftest` 默认把非空 `warnings` 当失败（`--allow-warnings` 可放行），开发期照样抓得到。
  - 未知键（`/api/capabilities` 顶层 / `actions[]` / 参数级、`/api/events` 顶层）：忽略 + 告警 `unknown_key`；
    `x-` 开头的键是适配器私有元数据，静默忽略、不告警；`/api/talk` 顶层未知键只记结构化日志。
  - 可选字段写 `null`：视为未提供（`params`、`type`、`description`、`enum`、`minimum`、`maximum`、`optional`、
    `default`、`examples`、`minLength`、`maxLength`、`pattern`、`exclusiveMinimum`、`exclusiveMaximum`、`execute_url`、
    `timeout_seconds`、`events` 各可选字段、`/api/talk` 各可选字段）；必填字段为 `null` 与非 `null` 的错误类型仍 400。
  - 约束写在不适用的类型上（如 `minimum` 写在 `string` 上、`minLength` 写在 `integer` 上）：忽略 + 告警 `bound_ignored`，
    且不进工具定义；`minLength > maxLength` 时两者都忽略 + 告警。
  - `events` 的 `label` 超过 8 字符：截断到 8 字符并告警 `label_truncated`（不再整批 400）。
  - `/api/action_result` 的 `npc_id` / `action` 与登记条目不一致：仍按 `call_id` 销账，响应告警 `action_result_mismatch` 并写日志；
    `call_id` 忽略首尾空白后精确匹配。
- **仍然 400（响亮失败）**：缺或无法解析 / 不兼容的 `protocol_version`（`null` 仍 400）、缺 `description` 或用 `desc` 别名、
  `actions` 为空、`params` 值写成字符串或 `null`、`execute_url` 为空串 / 空白串 / 非 `http(s)` URL、`type` 大写或写了未知值、
  数值边界 / 长度 / 开区间关键字写了错误类型、`pattern` 不可编译或含反向引用 / 嵌套量词、`timeout_seconds` 非正数、
  `action_result` 缺 `call_id`、`summary` 超长、`detail` 序列化后超过 4096 字节、`severity` 是布尔或越界、缺角色卡（真实大脑）。
- `/api/capabilities` 的 `execute_url` 只校验格式，可达性由 `adapter_selftest` 检查。
- 遇到协议字段不确定时，先看 `spec/schemas/*.json` 和对应 `spec/examples/*.valid.json` / `*.invalid.json`，
  再跑 `python scripts/adapter_selftest.py --help` 看参数；规范条文见 [协议规范](spec/protocol.md)。
