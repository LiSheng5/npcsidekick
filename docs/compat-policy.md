# 兼容策略

> 本文件回答两个问题：**什么时候可以删旧写法**、**移除时要做什么**。
> 版本语义与「什么算破坏性变更」见 [协议规范 §1](spec/protocol.md#1-版本策略与兼容性)。

## 1. 总原则

- 本项目为自用项目（维护者本人是唯一使用者、也是唯一适配器作者），不面向外部用户承诺固定兼容期，**不设「至少保留一个次版本（MINOR）」或任何固定保留期**。
- **无固定保留期**：旧写法留到维护者主动移除为止；移除即记入 [§4 已发生的移除记录](#4-已发生的移除记录)，并同步改代码、测试、schema 与文档。
- **v1 冻结前允许破坏性变更**：经维护者拍板可直接删除旧写法，不设弃用期、不留兼容别名（本次 T2 修订已移除老字符串参数写法与 `desc` 别名，见 §4）。
- 两类对象分开对待：
  - **适配器旧写法**（报到 / 对话 / 执行结果 / events 的请求与响应形态）：可随适配器重写随时清理，不受等待期约束；改了适配器就一起改大脑侧。
  - **用户本地数据**（角色卡、记忆卡、事件库等磁盘数据）：**保留兼容读取**，旧数据不迁移也能继续读；确需改格式时先提供迁移或保留旧格式读取路径。
- 真正移除时仍按 [协议规范 §1.3](spec/protocol.md#13-什么算破坏性变更) 判断是否属于破坏性变更，并在 `CHANGELOG.md` 记 `Removed` / `Changed`；这里的「提升 MAJOR」只是版本标注规则，不附带等待期。
- 文档写错但代码正确时，按「代码是真相」修正文档，不因文档错误改代码（误差条目见 [设计说明 · 已知差异](design-notes.md#6-已知差异)）。

## 2. 移除流程

不设阶段等待期；决定移除某个旧写法时，一次做完以下几步：

| 步骤 | 做什么 |
|---|---|
| 1. 改实现与校验 | 移除旧写法分支（或收紧为 400），同步测试、`spec/schemas/*.json` 与 `spec/examples/` |
| 2. 记入 §4 | 在「已发生的移除记录」追加一条：写法、提交号、替代写法与取舍理由 |
| 3. 同步文档 | 更新协议规范 / 卡片规范 / 指南对应描述，并在 `CHANGELOG.md` 的 `Removed` / `Changed` 注明 |
| 4. 本地数据兜底 | 若波及角色卡、记忆卡或事件库等磁盘格式：保留旧数据可读，或先写迁移；不得让已有存档读不出来 |

- 不需要先「宣布弃用」并等待若干版本；提前在 `warnings` / 日志 / `CHANGELOG.md` 给提示可以，但不是必须流程。
- 能一次性改完适配器与大脑时，直接同步改完即可。

## 3. 当前既有写法与兼容状态

按对象分两组：**适配器旧写法**可随适配器重写随时清理；**用户本地数据**保留兼容读取。

### 3.1 适配器旧写法（可随适配器重写随时清理）

| 写法 / 行为 | 状态 | 说明 |
|---|---|---|
| 请求里用旧字段名 `mod`（报到 / talk / action_result / events） | **已移除** | 见 §4.2：改用 `adapter`；请求体里出现 `mod` 一律 400（提示改用 `adapter`），不留别名、不设弃用期、不静默忽略 |
| `/api/capabilities` 不带 `protocol_version` | **已移除** | 见 §4：`protocol_version` 必填；缺省 / `null` → 400 |
| `protocol_version` 解析不出 / 主版本不兼容 | **已移除** | 见 §4：不再只告警放行，直接 400 |
| `/api/capabilities` 响应的 `legacy` 字段 | **已移除** | 见 §4：响应不再含 `legacy`；`warnings` 保留为告警数组（无告警 `[]`，第二轮起承载真实告警，见 §4.1） |
| 动作级用 `desc` 代替 `description` | **已移除** | 见 §4：只认 `description`，出现 `desc` 直接 400 |
| 参数声明用 `desc` 代替 `description` | **已移除** | 见 §4：只认 `description`，出现 `desc` 直接 400 |
| 参数声明值用**老字符串写法**（如 `"dish": "菜名"`） | **已移除** | 见 §4：报到直接 400；必须写对象 `{"type": "string", "description": "菜名"}` |
| 参数级未知键 | **已放宽（忽略 + 告警）** | 见 §4.1：忽略并在响应 `warnings` 告警 `unknown_key`（`x-` 开头静默）；不再 400 |
| 动作级未知字段 | **已放宽（忽略 + 告警）** | 见 §4.1：同上（含 `cooldown` / `tags` 等；`x-` 开头静默） |
| `/api/capabilities` 顶层、`/api/events` 顶层未知键 | **已放宽（忽略 + 告警）** | 见 §4.1：同上；`/api/talk` 顶层未知键只记结构化日志（SSE 无 JSON 响应体） |
| `params` / `type` / 边界 / `optional` / 新关键字等可选字段写 `null`、大小写与空白宽容写法 | **部分放宽** | 见 §4.1：可选字段写 `null` 视为未提供（`type: null` → 默认 `string`）；`type` 仍必须精确小写、非 `null` 的错误类型仍 400；`protocol_version: null` 仍 400 |
| `execute_url` 传 `null` / 空串 / 空白串视为没给 | **部分放宽** | 见 §4.1：`null` 按不写处理；空串 / 空白串 / 非 `http(s)` URL 仍 400 |
| `/api/talk` 不带 `channel` / `save_id` / `voice` | 兼容保留 | 缺省 `main` / `default` / 不合成语音（属于默认语义，不是旧写法）；写了（非 `null`）必须写对，见下一行 |
| `/api/talk` 的 `adapter` / `save_id` / `channel` / `voice` / `observation` 传 `null` 或错误类型 | **部分放宽** | 见 §4.1：`null` 视为未提供（走缺省）；非 `null` 的错误类型仍 400（`voice` 不再按真值强转） |
| `/api/action_result` 不带 `call_id` | **已移除** | 见 §4：`call_id` 必填；FIFO 兜底已删除 |
| `/api/action_result` 的 `note` 字段与响应里的 `entry: null` | **已移除** | 见 §4：`note` 不再定义（服务端忽略未知字段）；响应为 `{ok, npc_id, call_id, matched, warnings}`；`call_id` 忽略首尾空白后精确匹配，`npc_id` / `action` 不一致仍销账但告警 `action_result_mismatch` |
| `events` 的 `label` 超过 8 字符 | **已放宽（截断 + 告警）** | 见 §4.1：截断到 8 字符并告警 `label_truncated`，不再整批 400 |
| `minimum` / `maximum` 写在 `string` / `boolean` 参数上 | **已放宽（忽略 + 告警）** | 见 §4.1：忽略并告警 `bound_ignored`，不进工具定义；`minLength` / `maxLength` / `pattern` / 开区间同口径 |

### 3.2 用户本地数据（保留兼容读取）

| 写法 / 行为 | 状态 | 说明 |
|---|---|---|
| `/api/events` 的 `game` / `save_id` 缺省 | 兼容保留 | 均为 `default`；旧库自动迁移到 `world_events` 时也填 `default`，旧数据继续可查 |
| 角色卡只写结构化老字段（无 `profile`） | 兼容保留 | 老卡不用迁移；`identity` / `personality` / `speech_style` / `voice_samples` / `taboos` 照旧生效 |
| 角色卡未知字段 / 元字段 | 兼容保留 | 原样保留、不进提示词、不改运行时 id 规则 |
| 角色卡元字段 `requires.mod` | **已移除** | 见 §4.2：只认 `requires.adapter`。磁盘上已有的旧卡**不受影响** —— 角色卡读取对未知字段一律原样保留、不进提示词、不改写，不需要迁移 |
| 记忆条目无 `origin` | 兼容保留 | 缺省不写该键；读取容忍任何取值 |
| 记忆条目无 `importance` / `category` / `created_at` / `id` | 兼容保留 | 读卡时按默认值归一化（5 / `general` / 当前时间 / uuid） |
| 记忆条目 `category: "action"`（旧动作结果卡） | 兼容保留 | 可读、不进 `recall`；新版动作结果不再写卡 |
| `personas/_` 开头的模板 / 说明文件 | 兼容保留 | 不算 NPC、不枚举、不可删 |

## 4. 已发生的移除记录

> 本节记录当时发生的移除；第二轮协议调整（§4.1）放宽了其中一部分（未知键、可选字段 `null`、`label` 超长等），
> 当前有效口径以 §3.1 与 §4.1 为准。

- **动作参数的老字符串写法与 `desc` 别名**：按 T2 修订由维护者主动移除（不设弃用期；
  `docs/compat-policy.md` 本节即记录，提交见 `git log` 中「移除 desc 别名」相关提交）；`POST /api/capabilities`
  的动作级与参数级描述只认标准写法 `description`，参数值必须是对象；写成字符串/数字/数组，或在任意位置使用
  `desc`，一律 400（即使同时给了 `description`）。400 报错会点名 `actions[i]`、动作名、参数名并给出正确示例。
  **取舍理由**：维护者会直接重写 mod，不需要为旧写法背兼容包袱；角色卡、记忆卡等本地数据以及 §3.2 表中的兼容读取不受影响。
  `spec/schemas/capabilities.request.json` 与 `tests/` 已按标准写法对齐。
- **对话端点可选字段严格化**：`/api/talk` 的 `save_id` / `channel` / `voice` / `mod` 不写仍按缺省
  （`default` / `main` / `false` / 不带），写了必须是标准类型：`save_id` 为合法字符串、`channel` 为 `main` / `play`、
  `voice` 为布尔值、`mod` 为字符串；`null`、数字、`"true"` / `"false"` 字符串等一律 400。
  **取舍理由**：可选字段有默认值不是旧写法，但宽容强转（尤其 `voice` 按真值判断会把 `"false"` 当成开）容易埋错，
  统一为「不写或写对」。`scripts/mock_brain.py` 同口径。
- **能力协商与动作回报收紧（第一批）**：同样由维护者主动移除、不设弃用期，与 mod 重写同步修改。
  - `/api/capabilities`：`protocol_version` 改为**必填**且主版本须兼容（缺省 / `null` / 解析不出 / 主版本不兼容 → 400）；
    `execute_url` 只接受不写或合法 `http(s)` URL（`null` / 空串 / 空白串 → 400）；动作级只允许
    `name` / `description` / `params`（未知字段 → 400，已知差异 K5 随之关闭）；参数级只允许
    `type` / `description` / `enum` / `minimum` / `maximum` / `optional`（未知键 → 400）；`params: null`、
    `type` 大小写/空白宽容、`type: null`、`description`/`enum`/`minimum`/`maximum`/`optional` 为 `null`
    全部改为 400；响应移除 `legacy` 字段（`warnings` 保留，当前恒为 `[]`）。
  - `/api/action_result`：`call_id` 改为**必填**非空字符串（删除按 `(npc_id, action)` 的 FIFO 兜底）；
    移除 `note` 字段与响应里的 `entry: null`，响应固定为 `{ok, npc_id, call_id, matched}`。
  - **取舍理由**：唯一调用方是维护者自己的 mod，收紧后拼错的键名、不兼容版本与缺失的 `call_id` 会在第一时间 400，
    而不是被静默忽略或按旧行为兜底；本地数据（§3.2）不受影响。
  - `spec/schemas/capabilities.request.json`、`scripts/mock_brain.py`、`scripts/mod_selftest.py`、`tests/` 与协议规范已同步。

### 4.1 第二轮协议调整：被放宽的行为（运行时宽容、开发期严格）

本轮不冻结 v1、版本仍为 `1.0-draft`。方向是**运行时宽容、开发期严格**：大脑对 mod 的小偏差尽量放行并写进
响应 `warnings`（`{code, path, message}`）；`scripts/mod_selftest.py` 默认把非空 `warnings` 当失败，开发期照样抓得到。
以下旧「一律 400」的行为被放宽（原先合法的请求行为不变，只是更宽容）：

- **未知键 → 忽略 + 告警 `unknown_key`**：`/api/capabilities` 顶层 / `actions[]` / 参数级、`/api/events` 顶层；
  以 `x-` 开头的键约定为 mod 私有元数据，静默忽略、不告警；`/api/talk` 顶层未知键只记结构化日志
  （SSE 没有 JSON 响应体）。`desc` 别名与老字符串参数写法仍 400。
- **可选字段写 `null` → 视为未提供**：`capabilities` 的 `execute_url` / `params` / `type` / `description` / `enum` /
  `minimum` / `maximum` / `optional` / 新增关键字、`events` 各可选字段、`/api/talk` 的 `mod` / `save_id` / `channel` /
  `voice` / `observation`。必填字段为 `null`（含 `protocol_version: null`）与非 `null` 的错误类型仍 400。
- **`events` 的 `label` 超过 8 字符 → 截断到 8 字符 + 告警 `label_truncated`**，不再整批 400；非字符串仍按缺省。
- **`minimum` / `maximum` 写在 `string` / `boolean` 上 → 忽略 + 告警 `bound_ignored`**，且不进工具定义；
  C1 新增的 `minLength` / `maxLength` / `pattern` / `exclusiveMinimum` / `exclusiveMaximum` 写在不适用的类型上同口径。
- **`/api/action_result` 的 `npc_id` / `action` 与登记条目不一致 → 仍按 `call_id` 销账**（不丢真实执行结果），
  响应告警 `action_result_mismatch` 并写日志；`call_id` 首尾空白会被归一，销账口径为「忽略首尾空白后精确匹配」。
- **`severity` 写布尔**：仍 400，但报错文案明确提示「不能是 true/false，必须是 0–9 的整数」。
- **`status` 非规范小写**（如 `"DONE"` / `" done "`）：大脑仍容忍（按小写处理）；`execute.response.json` 的 enum
  保持小写，`mod_selftest` 判 warning。
- **取舍理由**：唯一调用方是维护者自己的 mod，运行时宽容可避免小偏差打断联调，而 `warnings` + `mod_selftest`
  默认失败把问题挡在开发期；`spec/schemas/*.json`、`scripts/mock_brain.py`、`scripts/mod_selftest.py`、
  `tests/` 与协议规范已同步。

### 4.2 术语统一：`mod` → 适配器（`adapter`）

由维护者主动移除、不设弃用期（提交见 `git log` 中「术语统一」相关提交）。

- **写法**：协议里指「接入大脑的程序」的所有字段、命名空间、端点与内部标识符统一改名——
  - 请求 / 响应 / SSE 帧字段：`mod` → `adapter`（`POST /api/capabilities` 请求与响应、`POST /api/talk`、
    `POST /api/action_result`、`POST /api/events` 顶层；大脑发往 `execute_url` 的执行请求体；SSE `action` 帧记录）。
  - 工具命名空间：`mod__action` → `adapter__action`（规则不变：适配器 id + `__` + 动作名）。
  - 响应头：`X-Mod-Heartbeat-Timeout` → `X-Adapter-Heartbeat-Timeout`。
  - 调试面：`/api/state` 与控制台 `GET /api/capabilities` 的 `mods` 键 → `adapters`。
- **旧字段直接移除，不留别名**：请求体里出现旧 `mod` 字段一律返回 **400**，报错提示改用 `adapter`；
  **不能静默忽略**——旧字段在「未知键忽略 + 告警」的宽容口径**之前**就被拒绝（`server.py`
  `_reject_legacy_adapter_key()`；`scripts/mock_brain.py` 同口径）。`capabilities.request` / `events.request`
  的 schema 用 `not: {"required": ["mod"]}` 同步拒绝。
- **新增可选字段 `game`**（报到请求）：哪个游戏，与 `adapter`（哪个接入实现）分开。本次**只接收、记录并在响应中回显**，
  不参与任何路由或隔离逻辑。示例：`{"game": "sims4", "adapter": "sims4", ...}`。
- **文件改名**：`docs/mod-guide.md` → `docs/adapter-guide.md`；`scripts/mod_selftest.py` → `scripts/adapter_selftest.py`；
  `web/console/pages/mods.js` → `adapters.js`；`tests/test_multi_mod.py` → `tests/test_multi_adapter.py`。
- **环境变量一并改名**：`NPC_MOD_HEARTBEAT_TIMEOUT` → `NPC_ADAPTER_HEARTBEAT_TIMEOUT`（不留别名、不设弃用期）。
  **注意**：现有部署若设过旧变量名，改名后会静默回落默认值 60 秒 —— 需要同步改启动脚本 / 环境变量。
- **本地数据兜底**：事件库 `world_events` 只有 `game` 列、没有 `mod` 列，**无需迁移**；
  角色卡元字段 `requires` 只认 `adapter`（旧键 `mod` 已移除）；磁盘上已有的旧卡**不受影响** ——
  `core/personas.read_persona()` 对未知字段一律原样保留、不进提示词、不改写，**不需要迁移**（见 §3.2）。
- **保留不改**：`CHANGELOG.md` 与本文件 §4 / §4.1 的历史记录不回改；
  指**游戏社区第三方内容 mod** 的地方仍写「游戏 mod」。
- **取舍理由**：唯一调用方是维护者自己的适配器，收紧后旧字段会在第一时间 400，而不是被静默忽略导致
  请求语义悄悄改变；协议版本保持 `1.0-draft`。

## 5. 给适配器 / 工具作者的建议

- 报到时 MUST 带当前 `protocol_version`；响应里的 `warnings` MUST 检查（`{code, path, message}`；无告警为 `[]`）。
  开发期请把非空 `warnings` 当失败：`scripts/adapter_selftest.py` 默认如此，`--allow-warnings` 才放行；
- 忽略响应中不认识的字段；按标准形态写请求（`type` 精确小写、不依赖未知键、`execute_url` 不写或写合法 `http(s)` URL）；
  可选字段写 `null` 虽按未提供处理，仍建议不写或写对，别依赖宽容口径；
- 动作与参数一律写 `description`（`desc` 已移除，直接 400）；参数值一律写对象；数值参数写
  `minimum` / `maximum` / `exclusiveMinimum` / `exclusiveMaximum`，字符串参数按需写 `minLength` / `maxLength` / `pattern`；
  `default` / `examples` 只供模型参考，缺省值仍由适配器自己处理；
- 长动作回 `running` 并保存 `call_id`，完成时用 `/api/action_result` 带回同一个 `call_id`（必填，忽略首尾空白后精确匹配）；
- 事件上报遵守「先事件、后 talk」串行约定与「只报实测白名单、只报游戏侧实际观察到的事实（不得伪造结果）」的语义边界；
  `type` + 可选 `phase` 描述发生了什么、到哪一步（见 [适配器作者指南](adapter-guide.md) 与 [词表规范](spec/vocab.md)）。
