# 协议规范：适配器 ↔ 大脑（v1.0-draft）

> 状态：**v1 草案**。当前大脑协议版本为 `PROTOCOL_VERSION = "1.0-draft"`（单一来源 `core/protocol.py`）。
> 机器可读契约：`spec/schemas/*.json`（索引见 [`spec/README.md`](../../spec/README.md)），示例见 `spec/examples/`，端点快照见 `spec/openapi.json`。
> 规范性关键词（MUST / MUST NOT / SHOULD / SHOULD NOT / MAY）按 RFC 2119 的含义解释，中文分别对应「必须 / 禁止 / 应当 / 不应 / 可以」。
> 本文是**规范性文档**；面向操作的上手步骤见 [适配器作者指南](../adapter-guide.md)。设计取舍见 [设计说明](../design-notes.md)。

## 0. 术语与数据流

**核心术语（写代码、写文档、写界面文案都按这张表）**：

| 术语 | 代码标识 | 含义 |
|---|---|---|
| 游戏 | `game` | 游戏本体加官方 DLC；需要区分时写「本体 / DLC」 |
| 游戏 mod | — | 第三方内容 mod，**不属于本协议** |
| 适配器 | `adapter` | 把某个游戏接入大脑的程序，可以是游戏 mod、脚本插件、外部进程或它们的组合。负责报到和转发对话，按需声明动作执行、事件上报等能力 |
| 大脑 | 本服务（`server.py`） | 本地服务：FastAPI 进程，负责角色扮演、记忆、动作决策与协议对端 |

> 术语统一说明：本协议把「接入大脑的程序」统一叫**适配器**（`adapter`）。旧字段名 `mod` 已移除——
> 请求里出现 `mod` 一律 400（提示改用 `adapter`），不留别名、不设弃用期、不静默忽略。
> 指**游戏社区的第三方内容 mod** 时仍然写「游戏 mod」；指接入大脑的程序（含「游戏侧 mod」「游戏侧插件」）一律写「适配器」。

**其余术语**：

| 中文名 | 代码标识 | 含义 |
|---|---|---|
| 角色卡 | `personas/{id}.json` | 一个 NPC 一张卡；文件名即 `npc_id`，见 [卡片规范](cards.md) |
| 记忆卡 | `store/{id}_memory.json` | 一个 NPC 一张记忆条目数组，可由 `remember` 工具 / 控制台 / 手改写入 |
| 能力清单 | `/api/capabilities` 的 `actions` | 适配器声明白名单；**白名单即唯一闸门**，未声明的动作不可能进 LLM 工具定义 |
| 动作工具 | 单适配器裸动作名；多适配器 `adapter__action` | 由适配器声明的动作生成的 LLM 函数工具 |
| 执行接口 | `execute_url` | 适配器提供的 `http(s)` 地址，大脑同步 POST 动作请求 |
| 待定动作 | `pending` / `call_id` | 结果尚未确定的动作登记，等适配器回报销账 |
| 玩家行为库 | `world_events` / `event_witnesses` | 玩家行为事件存储（SQLite `store/events.db`） |
| SSE 通道 | `POST /api/talk` 的流 | 一条帧一行 `data: <json>`，无 `event:` 名 |

数据流（两条通道严格分离）：

```
适配器 ──POST /api/capabilities──▶ 报到：能力白名单 + 可选执行接口 + 必填协议版本
         ──POST /api/talk────────▶ 对话：SSE（delta / action / audio / done）
         ◀──POST execute_url─────  动作执行请求（大脑同步调适配器，结果作为工具消息回上下文）
         ──POST /api/action_result▶ 长动作结果回报（可选通道，只销账，按 call_id 对账）
         ──POST /api/events──────▶ 玩家行为库写入（to_npc 推送 / by_player 拉取）
本地浏览器 ──/console──────────▶ 调试面：角色卡 / 记忆 / 聊天记录 / 关系网 / 模型设置（见 [使用指南](../user-guide.md)）
```

- 台词通道（`delta` 帧）与结构化通道（`action` 帧）**严格分离**：流末尾的 `action` 帧只是「已执行动作」的记录，适配器 **不需要**照它做任何事。
- 动作执行由**大脑**发起：`turn.py` 用 `httpx` POST 到该动作所属适配器报到时给的 `execute_url`（只收 `http(s)` URL）。
- 动作结果**不写记忆卡**：只作为工具消息回到本轮上下文；`/api/action_result` 只销账。理由见 [设计说明](../design-notes.md)。

### 0.1 关键约束速查

- 工具轮上限 **3 轮**（记忆与动作共用）；用满后追加 1 轮**不带工具**的收尾轮，避免「动作做了、台词一句没有」。
- 同 NPC 的回合串行（进程内 `asyncio.Lock`），并发请求排队。
- 单次 LLM 请求超时 60s（OpenAI / Anthropic provider 各自常量）；重试等待会叠加。
- 参数非法、角色卡不存在等**请求级**错误返回 **400 JSON**（`{"detail": "..."}`），不是 SSE。
- 动作结果状态：`done` / `failed` / `running` / `unknown` / `deduped`（§3.3）。
- SSE 帧：`delta` / `action` / `audio` / `done`（§3.5）。
- 配置开关**每次现读环境变量**，改完不用重启；布尔词表见 [配置参考](../reference/config.md)。

## 1. 版本策略与兼容性

### 1.1 版本号

- 协议版本采用**语义化版本** `MAJOR.MINOR.PATCH`；冻结前允许带草案后缀（当前为 `"1.0-draft"`）。
- **主版本（MAJOR）** 决定兼容性：`parse_major()` 取版本号字符串第一个 `.` 之前的整数（`"1.0-draft"` → `1`、`"1.7"` → `1`、`"2.3.4"` → `2`）。非字符串、空串、带前缀（如 `v1.0`）、负数等解析不出 → 视为无法判定。
- 大脑在 `POST /api/capabilities` 的响应里 MUST 返回自己的 `protocol_version`；在 `POST /api/talk` 的响应头里 MUST 返回 `X-Protocol-Version`（值为当前 `PROTOCOL_VERSION`）。
- 适配器 MUST 在 `POST /api/capabilities` 请求中带 `protocol_version`（字符串，例如当前版本 `"1.0-draft"`）。

### 1.2 协商规则（必填，不兼容直接 400）

| 适配器的 `protocol_version` | 服务端行为 |
|---|---|
| 缺省 / `null` | **400**：字段必填；提示当前大脑协议版本 |
| 非字符串 / 解析不出主版本（空串 / `abc` / `v1.0` 等） | **400**：无法解析出主版本号 |
| 主版本 != 大脑主版本（如 `2.0`） | **400**：主版本不兼容 |
| 主版本 == 大脑主版本（如 `1.7`、`1.0-draft`） | 200：协商成功，正常登记能力清单 |

- 报到校验失败时必须返回 **400 JSON**（`{"detail": "..."}`），且 MUST NOT 登记该适配器的能力清单与心跳。
- 响应里的 `warnings` 为告警数组（无告警时为空数组 `[]`；元素形如 `{"code": "...", "path": "...", "message": "..."}`，见 §2.1 与 §6.1）；不再有 `legacy` 字段。
- 本草案阶段已经收紧为「不兼容即拒绝」；未来主版本策略变化属于破坏性变更，按 §1.3 与 §1.4 处理。

### 1.3 什么算破坏性变更

以下任一变更 MUST 提升主版本（MAJOR）：

- 删除、重命名 endpoint，或改变其请求/响应的必填字段、字段类型、字段语义；
- 把原先接受（或静默忽略）的请求形态改为拒绝（400）；
- 删除或改变既有字段的默认值，导致依赖缺省行为的老适配器行为变化；
- 改变动作结果契约（§3.3）的 `status` 取值集合、语义，或 `call_id` 对账规则；
- 改变 SSE 帧类型、必需字段、保证顺序（`delta`… → `action`… → `audio`? → `done`）或「错误不是 SSE」的约定；
- 改变多适配器工具命名规则（§2.3）导致适配器侧观察到的 `action` 帧或执行请求语义变化；
- 改变 `events` 校验口径，使原先合法的请求被整批拒绝（含收紧字符集、长度上限、数量上限）。

以下变更**不**提升主版本（属于向后兼容扩展）：

- 响应中**新增**可选字段（老适配器忽略即可），或在 `warnings` 中新增告警 code；
- 请求中**新增**可选字段（缺省保持原行为）；
- 文档澄清、新增测试、放宽服务端校验（原先 400 现在接受，但不再静默丢弃行为需在 changelog 说明）；
- 新增端点（不影响既有端点）；
- 性能、日志、内部实现调整。

> 收紧服务端校验（原先合法 → 400）属于破坏性变更，即使只是「协议误用修正」。

### 1.4 移除与弃用

移除与弃用规则见 [兼容策略](../compat-policy.md)。摘要：**无固定保留期**——旧写法留到维护者主动移除为止，移除即记入兼容策略 §4，并同步规范、测试、schema 与 `CHANGELOG.md`；适配器旧写法可随适配器重写随时清理，用户本地数据保留兼容读取。

## 2. 报到与能力清单

### 2.1 能力协商

`POST /api/capabilities`：适配器报到，声明能力白名单（唯一闸门）与执行接口。成功返回 200。

**请求体**（schema：`spec/schemas/capabilities.request.json`）：

| 字段 | 必填 | 类型 | 说明 |
|---|---|---|---|
| `adapter` | 是 | string（非空白） | 适配器标识（哪个接入实现）；首尾空白会去掉 |
| `game` | 否 | string | 哪个游戏，与 `adapter`（哪个接入实现）分开。不写或 `null` = 未提供；空白串视为未提供；非 `null` 非字符串 → 400。**本次只接收、记录并在响应中回显，不参与任何路由或隔离逻辑** |
| `protocol_version` | 是 | string | 协议版本协商，见 §1.2；缺省 / `null` / 非字符串 / 解析不出 / 主版本不兼容 → 400 |
| `actions` | 是 | array（至少 1 项） | 动作声明列表；空数组或非数组 → 400 |
| `execute_url` | 否 | string | 动作执行接口。不写或 `null` = 该适配器 **没有可执行动作**（不贡献动作工具）；非 `null` 时 MUST 是 `http(s)` URL 字符串（空串 / 空白串 / 其它 scheme 一律 400）。只校验格式，可达性由 `adapter_selftest` 检查 |

- **旧字段 `mod` 已移除**：请求体里出现 `mod` 一律返回 **400**，报错提示改用 `adapter`；**不留别名、不设弃用期、不能静默忽略**（旧字段不会落入「未知键忽略 + 告警」的宽容口径）。
- 报到示例：`{"game": "sims4", "adapter": "sims4", ...}`。

**`actions[]` 条目**：

| 字段 | 必填 | 说明 |
|---|---|---|
| `name` | 是 | 动作的**原始动作名**（非空白字符串）。按适配器自己命名，不要带命名空间；保留字 `remember` / `recall` / `check_player_log` 可以声明，但永远会被过滤掉、不会成为工具 |
| `description` | 是 | 动作描述（JSON Schema 标准字段）：MUST 是非空白字符串，否则 400。归一结果填入响应的 `actions[]` 与 LLM 工具描述。`desc` 别名已移除（出现即 400，即使同时给了 `description`） |
| `params` | 否 | 参数声明对象（不写或 `null` 视为 `{}`）；非 `null` 且不是对象（如数组）→ 400。每个键是参数名，每个值 MUST 是**对象**（见下） |
| `timeout_seconds` | 否 | 该动作的执行超时（秒，正数；不写或 `null` 用全局 `NPC_EXECUTE_TIMEOUT`）。运行时取 `min(timeout_seconds, NPC_EXECUTE_TIMEOUT)`，超过全局值时按全局钳制并记日志；非正数 / 非数值 / 布尔 → 400。**不进 LLM 工具定义** |

- `actions[]` 条目允许 `name` / `description` / `params` / `timeout_seconds` 四个键；其它键（含 `cooldown`、`tags` 等）**忽略并在响应 `warnings` 里告警 `unknown_key`**，以 `x-` 开头的键视为适配器私有元数据静默忽略、不告警。`desc` 别名仍直接 400。

**`params` 值对象**（JSON Schema 子集，schema：`#/$defs/paramSpec`；允许下列 13 个键，其它未知键忽略 + 告警 `unknown_key`，`x-` 开头静默）：

| 键 | 说明 |
|---|---|
| `type` | 精确小写 `string` / `integer` / `number` / `boolean`；不写或 `null` 默认 `string`；其它取值（含大写、空白）→ 400 |
| `description` | 参数说明（JSON Schema 标准字段）。不写或 `null` = 无说明；非字符串 → 400。`desc` 别名已移除（出现即 400） |
| `enum` | 可选取值白名单，须是数组（不写或 `null` = 不限制；非数组 → 400）；空数组视为未声明 |
| `minimum` / `maximum` | 数值边界，须是有限数值（不写或 `null` = 无边界；布尔 / 字符串 / 非有限数 → 400）。只对 `integer` / `number` 生效；写在其它类型上**忽略 + 告警 `bound_ignored`** |
| `exclusiveMinimum` / `exclusiveMaximum` | 开区间边界（`> x` / `< x`），须是有限数值；只对 `integer` / `number` 生效；写在其它类型上忽略 + 告警 `bound_ignored` |
| `minLength` / `maxLength` | 字符串长度边界，须是非负整数（布尔不算）；只对 `string` 生效；写在其它类型上忽略 + 告警 `bound_ignored`；`minLength > maxLength` 时两者都忽略 + 告警 |
| `pattern` | 字符串正则（`re.fullmatch` 整串匹配）；须是字符串、≤ 200 字符、可编译、不得含反向引用或嵌套量词（ReDoS 防护，见下）；只对 `string` 生效，写在其它类型上忽略 + 告警 `bound_ignored` |
| `default` | 默认值（任意 JSON 值；`null` 视为未提供）。**只写进 LLM 工具定义供模型参考；大脑不替适配器自动补默认值**，也不改变 `required`（缺省值由适配器自己处理） |
| `examples` | 示例值数组（不写或 `null` = 无；非数组 → 400）；只写进 LLM 工具定义供模型参考 |
| `optional` | 布尔值；`true` 表示该参数不进 `required`；缺省 `false`；非布尔 → 400 |

- **运行时宽容、开发期严格**：未知键忽略并写进响应 `warnings`（`x-` 静默）；可选字段写 `null` 视为未提供（`params` / `type` / `description` / `enum` / `minimum` / `maximum` / `optional` / `default` / `examples` / `minLength` / `maxLength` / `pattern` / `exclusiveMinimum` / `exclusiveMaximum` / `execute_url` / `timeout_seconds` 均是）；约束写在不适用的类型上忽略并告警 `bound_ignored`。非 `null` 的错误类型、缺 `description`、`desc` 别名等仍然 400。
- **`default` / `examples` 不补值**：它们只是给模型参考的 JSON Schema 注解；模型没填的可选参数不会出现在下发给适配器的 `params` 里。
- **`pattern` 的 ReDoS 防护**（多层）：声明期限制 pattern ≤ 200 字符、`re.compile` 预编译校验、静态拒绝反向引用（`\1`…`\9`、`(?P=name)`）与嵌套量词（如 `(a+)+`、`(a*)*`、`(a{1,3})+`）；运行期被匹配值超过 256 字符直接判不通过、用 `re.fullmatch` 整串匹配。静态检查无法覆盖所有指数回溯写法，输入长度上限把最坏情况限制在可控范围。
- **`minLength` / `maxLength` / `pattern` / `exclusiveMinimum` / `exclusiveMaximum` 的调用校验**：在 `NPC_VALIDATE_ACTION_ARGS` 开启（默认）时参与调用前校验，不通过则不下发适配器、回灌错误让模型重发；关闭时只写进工具定义、不做校验。
- **老字符串参数写法已移除**：`params` 的每个值都必须是对象；写成字符串/数字/数组等一律 400。
- **`desc` 别名已移除**：动作级与参数级都只认 `description`；任何位置出现 `desc` 一律 400（即使同时给了 `description`）。
- **400 报错口径**：报错信息 MUST 点名 `actions[i]`、动作名与参数名（如 `params.dish`），并给出应改成的正确示例（标准写法对象/字段）。

**成功响应**（200）：

```json
{
  "ok": true,
  "adapter": "sims4",
  "game": "sims4",
  "actions": ["cook", "give_money"],
  "protocol_version": "1.0-draft",
  "warnings": []
}
```

- `ok` MUST 为 `true`；`adapter` MUST 为去空白后的适配器标识；`actions` MUST 是按请求顺序列出的动作名数组（保留字也照列）。
- `game` 原样回显请求里的 `game`（未提供时为 `null`）；**本次不参与任何路由或隔离逻辑**。
- `protocol_version` MUST 为大脑当前协议版本；`warnings` 为告警数组（无告警时为空数组 `[]`；元素形状 `{"code": "...", "path": "...", "message": "..."}`，常见 `code`：`unknown_key` / `bound_ignored`，完整列表见 §6.1）；响应不再包含 `legacy`。
- 响应 MAY 在后续版本新增字段；适配器 SHOULD 忽略不认识的响应字段。

**报到副作用**：服务端登记该适配器的能力清单、`execute_url`、`game` 与心跳时间（每次报到覆盖旧登记）。同一适配器内重名的动作，进工具定义时取**先声明**的那一条。

### 2.2 心跳与在线状态

- 在线判定：`now - last_seen <= NPC_ADAPTER_HEARTBEAT_TIMEOUT`（默认 60 秒）。
- 以下请求带 `adapter` 时 MUST 刷新该适配器心跳（仅对已报到过的适配器生效）：`POST /api/talk`、`POST /api/action_result`、`POST /api/events`。`POST /api/capabilities` 本身也刷新心跳。
- 离线适配器 MUST NOT 贡献任何动作工具，其已声明的动作也不会被下发；`/api/talk` 的 `adapter` 字段**只用于心跳与事件按游戏过滤，不限定动作范围**。
- 没有 `execute_url` 的适配器即使在线也不贡献可执行动作。
- `POST /api/talk` 成功响应的 `X-Adapter-Heartbeat-Timeout` 响应头 MUST 给出当前心跳阈值（秒，十进制字符串）。

### 2.3 多适配器命名规则

每回合，大脑合并**所有在线、给了 `execute_url` 且声明了非保留字动作的适配器** 的动作。工具名规则（`Registry.tool_capabilities()` + `tools.action_tool_name()`）是规范行为，适配器 MUST 按下列口径理解执行请求与 `action` 帧：

- 本回合**只有一个** 适配器有可执行动作 → 工具名保持**裸动作名**（老行为兼容，例如 `cook`）。
- **多个** 适配器有可执行动作 → 工具名为 `adapter__action`（例如 `sims4__cook`、`weather__cook`），不同适配器的同名动作可共存。
- OpenAI / Anthropic 函数名只认 `[A-Za-z0-9_-]` 且长度 ≤ 64：非法字符压成 `_`；超长截断并加 6 位哈希；与已占用工具名撞名时再加适配器的 4 位哈希后缀。
- 保留字动作 `remember` / `recall` / `check_player_log` 始终被过滤；同适配器内同名动作取先声明的。
- **发给适配器的动作名始终是原始动作名**：`execute_url` 请求体里的 `action`、`action` 帧里的 `action` 字段都是适配器在 `/api/capabilities` 声明的原始名称，不包含 `adapter__` 前缀；`action` 帧里的 `name` 才是 LLM 工具名。适配器不需要理解命名空间。
- `action` 帧带 `adapter` 字段标明实际执行的适配器。

## 3. 对话、动作执行与结果契约

### 3.1 动作执行

大脑在一次工具调用里同步 POST 到该动作所属适配器的 `execute_url`。

**请求体**（schema：`spec/schemas/execute.request.json`）：

```json
{
  "npc_id": "cang",
  "action": "cook",
  "params": {"dish": "面"},
  "adapter": "sims4",
  "call_id": "9f2c5d1e4b8a4f0f9c0d1e2f3a4b5c6d"
}
```

| 字段 | 说明 |
|---|---|
| `npc_id` | 合法 NPC id（口径同 `npc_id` 校验） |
| `action` | 适配器声明的原始动作名 |
| `params` | 参数对象；已按声明校验/转型（`NPC_VALIDATE_ACTION_ARGS` 默认开），未声明参数已丢弃；把开关设为 `0` 时原样转发 |
| `adapter` | 该动作所属适配器；解析不到时为 `null` |
| `call_id` | 大脑生成的动作关联 id（`uuid4().hex`，32 位十六进制），**不复用** LLM 的 tool_call id；适配器回报时可原样带回 |

- 请求方法 MUST 为 `POST`，`Content-Type: application/json`。
- 同步等待上限为 `NPC_EXECUTE_TIMEOUT`（默认 30 秒）；动作声明了 `timeout_seconds` 时取 `min(timeout_seconds, NPC_EXECUTE_TIMEOUT)`（超过全局值按全局钳制并记日志）。适配器 SHOULD 在此时间内回应；预计更久的动作 SHOULD 立即回 `status: "running"`，之后用 `/api/action_result` 回报。
- 动作工具只在适配器在线、给了 `execute_url` 时提供给 LLM。

**响应体**（适配器 → 大脑，schema：`spec/schemas/execute.response.json`）：

```json
{"ok": true, "status": "done", "note": "面煮好了"}
```

| 字段 | 说明 |
|---|---|
| `ok` | 布尔，是否做成（必填；schema 校验层面缺省要求此字段，但大脑实现按 `bool(...)` 读取，缺失按 `false` 处理） |
| `status` | 只认 `done` / `running` / `failed`（缺省 `done`，大脑对大小写/空白宽容）。适配器 SHOULD 写规范小写；`adapter_selftest` 对非规范小写（如 `"DONE"` / `" done "`）判 warning（`execute.response.json` 的 enum 保持小写）。`failed` 时大脑强制 `ok = false`；其它未知取值是协议误用：告警后按 `failed` 处理，**绝不静默报完成** |
| `note` | 给模型看的一句说明（字符串，可空） |

大脑侧判定：

| 情形 | 大脑记的结果 `status` | 是否登记待定 | 是否出 `action` 帧 |
|---|---|---|---|
| 成功回应且 `status` 缺省 / `done` | `done`（`ok` 取回应布尔值） | 否 | 是 |
| 回应 `status: "failed"`，或 HTTP 非 2xx / 连不上 / 非法 JSON / 非对象 | `failed` | 否 | 是（`ok=false`） |
| 回应 `status: "running"` | `running` | 是（`state=running`） | 是 |
| 等待超过执行超时（`min(timeout_seconds, NPC_EXECUTE_TIMEOUT)`） | `unknown` | 是（`state=unknown`） | 是（`ok=false`） |
| 同 NPC 同适配器同名同参的动作仍在途（`running`/`unknown`） | `deduped` | 否（未下发） | **否** |

### 3.2 对话端点 `POST /api/talk`

**请求体**：

```json
{"npc_id": "cang", "message": "在吗", "observation": {"time": "傍晚"}, "adapter": "sims4", "save_id": "slot1", "channel": "main", "voice": false}
```

| 字段 | 必填 | 说明 |
|---|---|---|
| `npc_id` | 是 | 合法 NPC id 且对应角色卡存在（`personas/{npc_id}.json`）；非法 / 缺卡 → 400 JSON |
| `message` | 是 | 玩家这句话（非空白字符串） |
| `observation` | 否 | 任意 JSON；写 `null` 视为未提供（等同不写）。字符串按原文进【当前情况】资料块；其它 JSON 按 `ensure_ascii=False` 序列化进块 |
| `adapter` | 否 | 不写或 `null` = 不带；非 `null` 必须是字符串，空白串视为未带。带非空白值即刷新该适配器心跳，并决定事件按 `game = adapter` 过滤（同时包含 `game='default'` 的旧数据），**不限定动作范围** |
| `save_id` | 否 | 不写或 `null` 缺省 `default`；非 `null` 必须是合法字符串（字符集/长度口径同 NPC id，且不能是 `.` / `..`），非法值 → 400 |
| `channel` | 否 | 不写或 `null` 缺省 `main`；非 `null` 只能是 `main` 或 `play`（控制台试对话独立窗口，聊天记录与摘要独立存放），其它取值 → 400 |
| `voice` | 否 | 不写或 `null` 缺省 `false`；非 `null` 必须是布尔值（`true` 才尝试合成语音，需装 `edge-tts`），数字 / 字符串 → 400 |

- 可选字段是**默认语义**：不写或写 `null` 都按上表缺省值处理（`null` 视为未提供）；非 `null` 的错误类型仍 400（`voice` 不再按真值强转：`"false"` / `1` 都拒绝）。
- 顶层未知键：忽略并记结构化日志（`request_warning`；`x-` 开头静默）；`/api/talk` 是 SSE，没有 JSON 响应体可带 `warnings`，所以告警只写日志、不在流里返回。

**响应**：

- 成功：HTTP 200，`Content-Type: text/event-stream`，SSE 帧见 §3.5。响应头 MUST 含 `X-Adapter-Heartbeat-Timeout` 与 `X-Protocol-Version`。
- 失败：请求字段非法、角色卡不存在或损坏等 → **400 JSON**（`{"detail": "..."}`），不是 SSE，也不建立流。
- 同一 NPC 的回合串行（进程内 `asyncio.Lock`），并发请求排队。
- 玩家行为库过滤口径：按 `save_id` 过滤推送、目录行与查询；请求带 `adapter` 时再按 `game = adapter`（并包含 `game='default'`）过滤，不带 `adapter` 则不按游戏过滤。

### 3.3 执行结果契约

一次动作调用的 `status` 有五种（`deduped` 只出现在对话内工具消息与日志，不登记、不进 `action` 帧）：

| `status` | 含义 | pending 登记 |
|---|---|---|
| `done` | 适配器明确回了结果（成功或失败均算结果；以 `ok` 表达成败） | 不登记 |
| `failed` | 连不上适配器 / 响应非法 / 适配器明确报 `failed` / 未知 status 取值（请求大概率没做成） | 不登记 |
| `running` | 适配器说还在做 | 登记 `state=running` |
| `unknown` | 同步等待超时（`NPC_EXECUTE_TIMEOUT`），**不代表没做成** | 登记 `state=unknown` |
| `deduped` | 同 NPC 同适配器同名同参的动作已在途，本次没下发给适配器 | 不登记、不出帧 |

- **动作结果不写记忆卡**（设计决定）：`done` / `failed` 的结果已作为工具消息回到本轮上下文；写卡只会留下「完成: 已让 NPC 去做 X」这种误导文案（适配器常只报「已入队」，模型会把「已安排」读成「已经做完」）。
- 结果未定的 `running` / `unknown` 登记为待定动作（`pending`），进近况层的「进行中」/「待确认」两组，等 §3.4 回报销账。
- **重复动作保护**：同 NPC、**同适配器**、同名、同参数的动作还有在途登记（`running` 或 `unknown`）→ 不下发，直接按 `deduped` 处理（参数按规范化 JSON 比较：键排序、紧凑分隔）。参数不同 = 新指令，正常放行；不同适配器的同名动作互不误判。
- 重复保护无法靠 `call_id` 拦截（LLM 重发同一动作会生成新 `call_id`），只能按名 + 参识别。
- 工具轮上限 3 轮（记忆与动作共用）；用满后追加 1 轮**不带工具**的收尾轮。`NPC_SILENT_REMEMBER` 开启后的提前收尾与工具收紧规则见 [配置参考](../reference/config.md)。

### 3.4 `call_id` 与待定动作回报

**`call_id` 规则（规范性）**：

- 每个动作调用的 `call_id` 由大脑生成，格式为 `uuid4().hex`（32 位小写十六进制）；它 MUST 同时出现在发给适配器的 `execute_url` 请求体（除非被 `deduped`，此时未下发）与 SSE `action` 帧对应记录里。
- 适配器回报 `POST /api/action_result` 时 MUST 原样带回 `call_id`；大脑 MUST 按 `call_id` **忽略首尾空白后精确匹配**销账（`call_id` 先 `strip()`，再与登记条目精确比对），不得按动作名误销其它调用。
- `call_id` 不复用 LLM 的 `tool_call_id`（那个由模型侧生成，不保证唯一）。
- 不再提供「不带 `call_id` 时按 `(npc_id, action)` 取最早登记（FIFO）」的兜底路径。

**待定动作存活**：

- 存活上限 `NPC_PENDING_TTL`（秒，默认 120，现读可热切）。
- 清理时机：`POST /api/talk` 开始、`POST /api/action_result` 到达时各清理一次；回报处理**先销账、后清理**，TTL 边界秒级迟到的回报仍能命中。
- TTL 到点仍未回报 → 只告警（`pending_action_expired`）并移除登记，**不下「没做成」的结论**；此时再到的回报按未命中处理（仍 200，`matched: false`）。

**`POST /api/action_result`**（可选通道；**只销账、不写记忆卡**）：

```json
{"npc_id": "cang", "action": "cook", "ok": true, "call_id": "9f2c5d1e4b8a4f0f9c0d1e2f3a4b5c6d", "adapter": "sims4"}
```

- `npc_id`、`action` 必填非空（`npc_id` 须合法）；`ok` 必填布尔；`call_id` **必填**非空字符串（缺省 / `null` / 空白串 / 非字符串 → 400），首尾空白会被归一（`strip()` 后销账）；`adapter` 可选字符串，带非空白值即刷新心跳；`note` 不再是协议字段（传了也不参与任何处理，服务端忽略未知字段）。
- 匹配规则：
  1. `call_id`（忽略首尾空白后）命中登记 → 销账，`matched=true`；若 `npc_id` / `action` 与登记条目不一致，**仍按 `call_id` 销账**（不丢真实执行结果），但响应 `warnings` 告警 `action_result_mismatch` 并写日志；
  2. `call_id` 没命中（重复回报 / 未知 / 已被 TTL 清掉）→ **仍返回 200**，`matched=false`。
- 成功响应恒为 `{"ok": true, "npc_id": "...", "call_id": "...", "matched": true|false, "warnings": [...]}`；不再返回 `entry` 字段。`warnings` 元素形状见 §6.1。
- 请求字段非法 → 400 JSON。

### 3.5 SSE 帧

`POST /api/talk` 成功时返回 `text/event-stream`。每一帧是**一行** `data: <JSON>` 后跟空行（`data: {...}\n\n`），**没有 `event:` 名**；JSON 为 UTF-8。帧类型定义见 `spec/schemas/sse.*.json`。

| `type` | 载荷 | 何时出现 |
|---|---|---|
| `delta` | `{"type":"delta","text":"..."}` | 台词增量，可能多帧；LLM 不可用时是角色卡 `rules` 的兜底回复 |
| `action` | `{"type":"action","action":{name, action, params, ok, status, call_id, adapter}}` | 本回合已执行的动作记录，可能多帧；`name` 是工具名（多适配器时为 `adapter__action`），`action` 是发给适配器的原始动作名，`adapter` 是实际执行的适配器；`status ∈ {done, running, unknown, failed}`；`deduped` 不出帧 |
| `audio` | `{"type":"audio","audio":"<base64 mp3>","voice":"..."}` | 仅 `voice=true`、装了 `edge-tts` 且合成成功时；缺依赖 / 超时 / 失败不出帧 |
| `done` | `{"type":"done"}` | 总在最后（`action` 与 `audio` 都在它之前） |

- 帧顺序：`delta`… → `action`… → `audio`? → `done`。
- 适配器 SHOULD 以 `delta` 累加台词、以 `done` 判定流结束；`action` 帧只是记录，**不需要**照它做任何事；未知帧类型 SHOULD 忽略。

## 4. 玩家行为库（events）

### 4.1 玩家行为库写入

`POST /api/events`：适配器写入玩家行为事件（Sims 4 适配器使用 `"adapter": "sims4"`）。**整批原子**：任何一条非法 → 400（`detail` 指明 `events[i].字段`）、整批不落库；数据库异常 → 整批回滚并返回明确 5xx。

**请求体**（schema：`spec/schemas/events.request.json`）：

```json
{
  "adapter": "sims4",
  "save_id": "slot1",
  "events": [
    {
      "kind": "to_npc",
      "npc_id": "cang",
      "type": "hug",
      "phase": "started",
      "label": "发起拥抱",
      "summary": "玩家对你发起了拥抱互动",
      "severity": 2,
      "merge_key": "sim_Hug:<玩家sim_id>:<目标sim_id>",
      "game_time": "16:25:11.040 day:0 week:1",
      "detail": {"affordance": "sim_Hug"}
    },
    {
      "kind": "by_player",
      "type": "cook",
      "phase": "finished",
      "label": "做饭",
      "summary": "玩家做好了饭",
      "severity": 1,
      "merge_key": "cook:<玩家sim_id>:<目标物体id>",
      "witnesses": ["cang"],
      "visibility": "witnessed",
      "location": "当前地段名",
      "game_time": "16:25:11.040 day:0 week:1",
      "detail": {"affordance": "Object_Stove_Cook"}
    }
  ]
}
```

顶层字段：

| 字段 | 说明 |
|---|---|
| `events` | 必填，1–50 条的数组 |
| `adapter` | 可选；非空白字符串决定事件的 `game`（缺省 `default`），带非空白值即刷新心跳；不写或 `null` = `default`；非 `null` 非字符串 → 400 |
| `save_id` | 可选；不写或 `null` 缺省 `default`；非 `null` 非法（类型/长度/字符口径同 NPC id，且不能是 `.` / `..`）→ 400 |

`events[]` 条目字段：

| 字段 | 必填 | 规则 |
|---|---|---|
| `kind` | 是 | `to_npc`（玩家对这个 NPC 的互动）或 `by_player`（玩家做过的一般行为） |
| `type` | 是 | 匹配 `^[\w.-]{1,40}$`（Python Unicode `\w`，中文放行）；命名规则见 [词表规范](vocab.md) |
| `phase` | 否 | `started`（缺省）/ `finished` / `interrupted` / `failed`；适用于 `to_npc` 与 `by_player`；其它取值 → 400；`null` 视为未提供（`started`）。不同 `phase` 的事件互不合并 |
| `summary` | 是 | 非空字符串，≤ 200 字符（首尾空白去掉后判空） |
| `severity` | 否 | 整数 0–9，缺省 3；**拒收布尔值**（`true` / `false` 的报错明确提示「不能是 true/false，必须是 0–9 的整数」）；非整数 / 越界 → 400 |
| `label` | 否 | 中文短名，建议 ≤ 8 字符；超过 8 字符截断到 8 字符并告警 `label_truncated`（不再整批 400）；缺省 / 空白 / 非字符串按缺省处理（展示时回落 `type`） |
| `visibility` | 否 | `witnessed`（缺省）或 `public`；其它 → 400 |
| `game_time` | 否 | 字符串 ≤ 64 字符；空白视为未给 |
| `merge_key` | 否 | 字符串 ≤ 128 字符；空白视为未给 |
| `location` | 否 | 字符串 ≤ 128 字符；空白视为未给 |
| `detail` | 否 | 必须是对象（或 null）；不得含无法 JSON 序列化的值；用 `ensure_ascii=False` 序列化成 UTF-8 后 MUST ≤ 4096 字节，否则 400 |
| `npc_id` | `to_npc` 时必填 | 合法 NPC id；`to_npc` 写入 `target_npc = npc_id` |
| `witnesses` | 否 | 仅 `by_player` 有意义：合法 NPC id 数组（缺省 `[]`）；服务端按首次出现**去重**（保序）；非数组 / 元素非法 → 400。`by_player` 写入 `target_npc = NULL` |

- 可选字段写 `null` 视为未提供（按缺省处理）：`phase` / `severity` / `label` / `visibility` / `game_time` / `merge_key` / `location` / `detail` / `witnesses` 以及顶层 `adapter` / `save_id`；必填字段（`events` / `kind` / `type` / `summary` / `to_npc` 的 `npc_id`）为 `null` 仍 400。
- 顶层未知键：忽略 + 告警 `unknown_key`（`x-` 开头的键静默忽略）；事件级未知字段：服务端忽略（不入库，也不告警）；不要依赖它们。
- `actor` 目前恒写入 `player`（预留字段）。
- **当前接口不承诺幂等**：结果不确定时（超时、断连）适配器 MUST NOT 自动重发；同一事件靠 `merge_key` + 合并窗口去重计数，不靠请求重试。
- 只有实际捕获到白名单交互后才允许发送，MUST NOT 定时伪造事件。
- 成功返回 `{"ok": true, "accepted": <输入条数>, "merged": <发生合并的条数>, "warnings": [...]}`（无告警时 `warnings` 为空数组；元素形状见 §6.1）。

### 4.2 查询、合并、可见性与清理

**调试查询** `GET /api/events`：

- `kind` 必填：`to_npc`（`target_npc` 非空）或 `by_player`（`target_npc IS NULL`），避免混合两类行结构。
- `npc_id` 可选（须合法）：`to_npc` 过滤目标 NPC；`by_player` 只返回该 NPC **可见**的行为（`public` 或自己是目击者）。
- `game` / `save_id` 可选（不给则该维度不过滤；`game` 过滤同时包含 `game='default'` 的旧数据）；`save_id` 非法 → 400。
- `limit` 默认 50、上限 200（超过上限按 200 处理）；按 `last_ts` 倒序返回 `world_events` 原始行。

**存储与隔离**：

- 统一存 `store/events.db` 的 `world_events` 一张表，目击者存 `event_witnesses(event_id, npc_id)`（随事件级联删除）；按 `(game, save_id)` 隔离，不同游戏/存档互不可见、互不合并。
- 写入时 `game` 取顶层 `adapter`（缺省 `default`），`save_id` 缺省 `default`。

**推送 vs 拉取**：

| 事件 | 识别 | 投递方式 |
|---|---|---|
| 玩家**对这个 NPC** 发起的互动 | `target_npc = 该 NPC` | **推送**：每回合进提示词【玩家对你做了什么】块 |
| 玩家**做了什么**（做饭、修理等） | `target_npc IS NULL` | **拉取**：AI 自己决定是否用 `check_player_log` 工具查询 |

- 推送语义：未送达的新事按 `severity` 降序最多 `NPC_EVENT_PUSH_MAX` 条逐条展示、行首标 `[新]`，超出折叠成一行；已送达且在 `NPC_EVENT_RECENT_MINUTES` 窗口内的近事标 `[之前]` 最多 `NPC_EVENT_RECENT_MAX` 条。推送只取 `target_npc = 当前 NPC` 的事件；按 `save_id` 过滤，请求带 `adapter` 时再按 `game` 过滤（含 `default`）。
- 阶段标记（展示层最小方案）：`phase` 不是 `started` 时，在事件行的 `summary` 之后、`×n` 之前加阶段标记——`finished` → `〔已结束〕`、`interrupted` → `〔被打断〕`、`failed` → `〔失败〕`；`started` 行文本与旧写法逐字一致。推送行与 `check_player_log` 查询行同口径，上下文渲染代码不变。
- 已读标记：只有完整走完 LLM/工具循环的回合才把实际送进提示词的新事标已读（按装配时保存的 `(id, last_ts)` 版本化条件更新）；被预算砍掉、折叠行未保留、异常/降级回合中的新事保持未读，下回合重推。
- `check_player_log` 工具：参数 `keyword`（匹配 type/label/summary 子串）/ `minutes`（时间窗）/ `limit`（默认 8、上限 20）；`game` / `save_id` 由服务端传入、不让模型填；只读、不改状态；占用工具轮数；服务端保留工具，适配器声明同名动作不能遮蔽。该 NPC 在 `NPC_PLAYER_LOG_DIGEST_MINUTES` 窗口内有可见行为时才进工具定义，同时提示词资料块加一行【玩家行为记录】目录；总开关关闭或工具未提供时，模型硬调用只记账忽略 / 返回明确错误，绝不绕过开关查库。

**合并**（写入时，时间窗 `NPC_EVENT_MERGE_SECONDS` 默认 60 秒）：

- `to_npc` 合并键 `(game, save_id, target_npc, type, phase, merge_key)`；`by_player` 合并键 `(game, save_id, type, phase, merge_key, location)`。**不同 `phase` 的事件互不合并。**
- 窗口内同键：`count + 1`、字段取最新；`to_npc` 合并后 `delivered_at` 复位（重新变新事）；`by_player` 目击者并集、公开性只升不降。

**可见性（AI 不能全知）**：

- `by_player` 只能查到 `target_npc IS NULL` 且（`visibility='public'` 或自己在 `event_witnesses` 中）的行为；过滤在 SQL 层完成。
- `witnessed`（缺省）：只对 `witnesses` 名单里的 NPC 可见；`public`：对所有 NPC 可见。`witnesses=[]` 是合法结果（`witnessed` 时即无人可见，`public` 时所有 NPC 可见）。
- `to_npc` 事件按目标 NPC 推送，不走可见性过滤。
- 协议只定义上述两种可见性语义；某游戏应默认上报哪种、目击者怎么判定，属于各适配器自己的约定（Sims 4 的约定见 [适配器作者指南](../adapter-guide.md)）。

**清理**（写入时顺手执行，每库每分钟最多一次）：

- 删除超过 `NPC_EVENTS_KEEP_DAYS`（默认 30 天）的记录（级联删目击者）。
- 条数上限 `NPC_EVENTS_MAX`（默认 5000）按两类（`target_npc` 非空 / 为空）分别计算；超过上限时从最旧的 `severity < 8` 记录开始删，`severity >= 8` 豁免条数上限。

**旧数据迁移**：检测到旧表（`npc_interactions` / `player_acts` / `act_witnesses`）时，先用 SQLite backup API 备份为 `events.db.bak`（已有备份不覆盖），再在单事务里搬数据与目击者、核对行数后删旧表，失败整体回滚；旧数据的 `game` / `save_id` 一律填 `default`。

**故障降级**：事件读取失败只告警并省略事件资料（不把对话拖入 LLM 降级）；已读标记失败只告警；查询工具失败返回明确错误且不改数据；写入失败整批回滚。

### 4.3 适配器侧义务（规范性摘要）

- 必须遵守「先事件、后 talk」串行约定（需要影响紧接对话时），详见 [适配器作者指南](../adapter-guide.md)。
- 事件必须是游戏侧实际观察到的事实，不得伪造结果；`type` + `phase` 描述事实与阶段（见 [词表规范](vocab.md)）。
- 白名单 affordance 名与玩家操作来源 MUST 以当前游戏版本运行时实测为准；未经实测不得上报。
- 目击者按各游戏侧规则保守上报（Sims 4 的具体约定见 [适配器作者指南](../adapter-guide.md)）。

## 5. 其他端点

以下端点不属于适配器必须实现的契约；`/api/state`、`/api/npcs` 为调试查询，`/api/tts` 为独立输出通道，控制台端点见 [使用指南](../user-guide.md)。

| 端点 | 用途 | 状态 |
|---|---|---|
| `POST /api/tts` | 文本转语音：`{"text": "...", "voice": "zh-CN-XiaoxiaoNeural", "npc_id": "cang"}` → `{"audio": "<base64 或空串>", "voice": "..."}`；未装 `edge-tts` → 503；`voice` 缺省时按 `npc_id` 的角色卡取音色，再缺省用全局默认 | 辅助通道 |
| `GET /api/state` | 服务器概况：模型名、LLM 三件套状态（key 只给掩码）、思考档位、`context_window`、TTS 是否可用、各适配器在线状态与心跳阈值、摘要阈值、`persona_field_help`、成本统计 `usage`、运行时长等 | 调试面 |
| `GET /api/npcs` | 每个 NPC 的记忆条数、聊天消息数、最近活动时间 | 调试面 |
| `POST /api/usage/reset` | 清空花费统计（只删 `store/usage_ledger.jsonl`，幂等） | 控制台 |

## 6. 机器可读规范与校验口径

- `spec/openapi.json`：由 `python scripts/export_openapi.py` 从 FastAPI 导出，只作为**端点清单 / 版本快照**，不手改。由于端点全部是手工校验、没有 Pydantic 请求模型，FastAPI 导出的 `openapi.json` 不含任何 `requestBody`；请求/响应契约以手写 schema 为准。
- `spec/schemas/*.json`：`capabilities.request`、`capabilities.response`、`execute.request`、`execute.response`、`events.request`、`events.response`、`action_result.response`、`sse.delta`、`sse.action`、`sse.audio`、`sse.done`、`persona-card`、`memory-entry`、`memory-seed`。
- `spec/examples/`：每个 schema 至少一个 `*.valid.json` 与一个 `*.invalid.json`。
- 校验口径（`tests/test_spec_schemas.py`）：在**精选用例矩阵**上要求 schema 判定与服务端 HTTP 判定一致，**不宣称语义等价**。以下规则 JSON Schema 表达不了或有方言差异，已在 `spec/README.md` 写明：
  - `detail` 的 4096 字节上限是服务端附加约束；
  - `type` / `npc_id` / `save_id` 的 `\w` 在服务端为 Python Unicode 口径（中文放行），JSON Schema 规范文本的 ECMA-262 `\w` 只认 ASCII；以项目使用的 Python `jsonschema` 校验器结果为准；
  - `severity` 拒收布尔、`witnesses` 去重、`label` 超过 8 字符截断并告警（非字符串 / 空白按缺省）由服务端行为（及测试断言）保证；
  - 运行时宽容：未知键忽略 + `warnings` 告警（`x-` 静默）、可选字段 `null` 视为未提供由 schema 与服务端同步放行（schema 不用 `additionalProperties: false`，仍以 `not required desc` 拒绝 `desc` 别名）；`pattern` 可编译与 ReDoS 静态检查、`minLength > maxLength` 忽略 + 告警是服务端附加约束（schema 只约束类型与长度上限）；
  - `protocol_version` 的主版本兼容：schema 用 `pattern` 限定当前只接受主版本 `1`；解析细节（如首尾空白）由服务端处理，精选用例矩阵已对齐。

### 6.1 告警 code 一览

`warnings` 元素统一为 `{"code": "...", "path": "...", "message": "..."}`（`path` 是请求体里的位置，顶层键就是键名）。

| `code` | 出现端点 | 触发条件 | `path` 示例 |
|---|---|---|---|
| `unknown_key` | `/api/capabilities`、`/api/events`（`/api/talk` 仅记结构化日志） | 出现未定义的键；以 `x-` 开头的私有键静默忽略、不告警 | `extra`、`actions[0].cooldown`、`actions[0].params.amount.unit` |
| `bound_ignored` | `/api/capabilities` | 约束关键字写在不适用的类型上（如 `minimum` 写在 `string` / `boolean` 上），或 `minLength > maxLength` 时两者都忽略 | `actions[0].params.dish.minimum` |
| `label_truncated` | `/api/events` | `label` 超过 8 字符，已截断到 8 字符 | `events[0].label` |
| `action_result_mismatch` | `/api/action_result` | `npc_id` / `action` 与 `call_id` 对应的登记条目不一致（仍按 `call_id` 销账） | `npc_id`、`action` |

- 开发期约定：`scripts/adapter_selftest.py` 默认把响应里的非空 `warnings` 视为失败（`--allow-warnings` 可放行）；`mock_brain.py` 与真实大脑同口径返回 `warnings`。
