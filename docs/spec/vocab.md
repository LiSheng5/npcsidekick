# 词表与命名约定

> 状态：v1 草案。本文把**代码现状（强制或实际行为）**与**建议（草案，未强制）**分开写；
> 标注「现状」的条目与实现一致，标注「建议 / 草案」的条目只是约定（**校准参考**），服务端不校验。
> 规范性关键词（MUST / SHOULD / MAY）按 RFC 2119 解释。

## 1. 事件 `type` 命名规则

### 1.1 硬约束（现状）

- 格式：匹配 `^[\w.-]{1,40}$`（Python Unicode `\w`，所以中文、字母、数字、下划线，加点与连字符均放行），长度 1–40。
- 不合格式 → `POST /api/events` 整批 400。
- 阶段 `phase`（可选）：取值 `started`（缺省）/ `finished` / `interrupted` / `failed`，其它取值 → 400；
  适用于 `to_npc` 与 `by_player` 两类事件；合并键纳入 `phase`（不同 phase 的事件互不合并）。
- 语义不变量：**事件必须是游戏侧实际观察到的事实，不得伪造结果**（不得编造送礼成功、物品转移或攻击命中；
  没观察到就不报）。`type` + `phase` 共同描述「发生了什么、到哪一步」。

### 1.2 命名建议（草案，校准参考）

- 推荐格式：动词级 `type`（snake_case，如 `hug`、`cook`、`repair`）加可选 `phase`（`started` / `finished` /
  `interrupted` / `failed`，缺省 `started`）。例如 `{"type": "cook", "phase": "finished"}`。
- `_started` 后缀降级为**交互类事件的可选写法**：`hug_started`、`cook_started`、`repair_started` 仍有效
  （等价于 `hug` / `cook` / `repair` + `phase: "started"`），但新推荐写法是动词级 `type` 加 `phase`。
- 阶段一律用 `phase` 字段表达，不要用 `done` / `success` 等后缀或其它字段代替。
- 全小写 ASCII 字母、数字、下划线最省事；中文 `type` 虽被放行，但不利于跨游戏共享词表。
- 避免把具体对象名写进 `type`（如 `stove_cook_started`），对象/原因放 `detail` 或 `merge_key`，`type` 保持动词级可复用。
- `label`：中文短名建议 ≤ 8 字符，如「发起拥抱」「开始做饭」；超过 8 字符会被截断到 8 字符并告警
  `label_truncated`；缺省时展示回落 `type`。
- `summary`：一句话 ≤ 200 字符，写清楚谁对谁做了什么。

### 1.3 与 `severity` 的关系

`type` 决定「是什么」，`severity` 决定「多重」。同一 `type` 的严重度可由 mod 按 affordance 映射配置，但应保持同类事件口径一致。

## 2. `severity` 0–9

### 2.1 现状（硬约束）

- 取值：整数 0–9，缺省 `3`；**拒收布尔值**（`true` / `false` → 400），字符串/浮点 → 400。
- 使用位置：
  - 推送排序：新事按 `severity` 降序展示，`NPC_EVENT_PUSH_MAX` 之外折叠；
  - 预算裁剪：【玩家对你做了什么】块超预算时低 `severity` 的先砍，高 `severity` 后砍；
  - 清理豁免：条数上限清理时从最旧的 `severity < 8` 记录删起，`severity >= 8` 豁免条数上限
    （保留天数仍会删）；条数上限按两类分别计算。

### 2.2 分档建议（草案，未强制）

| 档位 | 语义方向 | 典型例子 | 备注 |
|---|---|---|---|
| 0 | 无感 / 噪声 | 路过的无关小动作 | 尽量不发，避免污染上下文 |
| 1 | 轻微日常 | 开始做饭、看书、看电视 | 一般行为默认档 |
| 2 | 轻度互动 | 打招呼、闲聊、发起拥抱 | 对该 NPC 的普通社交 |
| 3 | 普通事件（缺省） | 一般社交互动、一般请求 | 未特别标注时的默认 |
| 4 | 稍重要 | 送礼、邀请、一起活动 | 值得 NPC 知晓 |
| 5 | 明显事件 | 争执、拒绝、被冷落 | 可能影响关系 |
| 6 | 重要事件 | 承诺、告白、和好 | 建议 NPC 记住并回应 |
| 7 | 较重事件 | 公开冲突、爽约 | 容易影响后续对话 |
| 8 | 重大事件 | 严重冲突、重大承诺 | 进入「≥8」：条数清理豁免、高优先保留 |
| 9 | 极重大 | 生死、永久关系变化 | 慎用，避免长期占满上下文 |

- 本表是**校准参考**（草案，未强制）：服务端不校验档位语义，各 mod 可自行校准；规范性只有两点——
  缺省 `3`，以及 `severity >= 8` 的条数清理豁免（见 §2.1）。
- 建议档位是线性的语义刻度，不是游戏数值；各 mod 可自行校准，但应保持同一 mod 内一致。
- 若某游戏需要不同分档，先在本表写清口径再实现，不要在一个 mod 里悄悄用另一套含义。

## 3. `game_time` 推荐格式

- 现状：`game_time` 是可选字符串，长度 ≤ 64；服务端不解析、不校验格式，只用于展示与透传；
  相对时间（「3 分钟前」）由服务端按真实时钟 `ts` 计算，不依赖 `game_time`。
- 推荐格式（草案）：沿用游戏原生时间文本，包含时刻与可选的日期/周信息，例如 Sims 4：
  `"16:25:11.040 day:0 week:1"`（游戏内时:分:秒.毫秒 + 游戏日/周）。不同游戏可按自家伙时写法，
  但 SHOULD 让文本自解释、人类可读、不混入无法展示的内部句柄。
- `game_time` MUST NOT 被当作逻辑时间依据（会话顺序以服务端真实时间与到达顺序为准）。

## 4. 动作命名建议

### 4.1 现状（硬约束）

- 声明：`POST /api/capabilities` 的 `actions[].name` 必须非空白；同 mod 内重名时**先声明的生效**；
  `remember` / `recall` / `check_player_log` 是保留字，即使声明也会被过滤。
- 多 mod 时由大脑加命名空间（`mod__action`）；发给 mod 的 `action` 始终是原始动作名，mod 不要自行加前缀。
- 工具名进入 LLM 只认 `[A-Za-z0-9_-]` 且 ≤ 64 字符；服务端会替换非法字符、超长截断加哈希、撞名加哈希后缀。
- 参数声明见 [协议规范 §2.1](protocol.md#21-能力协商)；类型只支持 `string` / `integer` / `number` / `boolean`。
- 参数级可用关键字：`type` / `description` / `enum` / `minimum` / `maximum` / `optional` / `default` /
  `examples` / `minLength` / `maxLength` / `pattern` / `exclusiveMinimum` / `exclusiveMaximum`；
  `default` / `examples` 只供模型参考（大脑不自动补默认值），其余约束在 `NPC_VALIDATE_ACTION_ARGS` 开启时参与调用校验。
- 动作级可选 `timeout_seconds`（正数秒）：运行时取 `min(timeout_seconds, NPC_EXECUTE_TIMEOUT)`，不进工具定义。

### 4.2 命名建议（草案）

- 推荐小写 ASCII `snake_case` 动词短语：`cook`、`give_money`、`hug`、`repair`，长度尽量 ≤ 32。
- 动作用**可复用的通用动词**，具体对象/数量放 `params`（例如 `give` + `{item, count, target}` 好过 `give_apple_to_cang`）。
- 一个动作只做一件事；不要声明 LLM 无法判断何时调用的含糊动作（描述里写清「什么时候用 / 不该用」）。
- 参数名同样用小写 `snake_case`；给每个参数写 `description`（只认标准写法，`desc` 别名已移除），可选参数显式写 `optional: true`；
  数值参数按需给出 `minimum` / `maximum` / `exclusiveMinimum` / `exclusiveMaximum`；
  字符串参数按需给出 `minLength` / `maxLength` / `pattern`（简单、无嵌套量词的正则）；可用 `default` / `examples` 给模型参考
  （缺省值仍由 mod 自己处理）。
- 动作用户描述应短而具体，避免营销话术或隐藏条件。

### 4.3 跨游戏通用动词表（**草案，仅列候选，未冻结**）

> 本表只供新 mod 起名参考（**校准参考**），不强制、不完整、不承诺跨游戏语义完全一致；新增动词前先评估是否能被多个游戏复用。

| 动词 | 语义方向 | 常见参数示例 | 备注 |
|---|---|---|---|
| `greet` | 打招呼 / 开始对话 | `target?` | 低风险，常映射到 2 档事件 |
| `hug` | 拥抱 | `target?` | 社交互动 |
| `talk` | 主动交谈 | `topic?` | 与对话系统区分：动作级发起话题 |
| `give` / `give_money` | 给物 / 给钱 | `item?`, `amount?`, `target?` | 数值参数加 `minimum` |
| `take` | 拿取 | `item`, `target?` | 是否成功由 mod 决定 |
| `cook` | 做饭 | `dish` | 常用示例动词 |
| `eat` | 吃东西 | `food?` | |
| `sit` / `stand` | 坐下 / 站起 | `target?` | |
| `sleep` / `rest` | 睡觉 / 休息 | `minutes?` | |
| `work` | 工作 / 干活 | `job?` | |
| `repair` | 修理 | `target` | |
| `clean` | 打扫 | `target?` | |
| `buy` / `sell` | 买 / 卖 | `item`, `price?` | |
| `move` | 移动到某处 | `place` | 不要用具体坐标当唯一语义 |
| `follow` | 跟随 | `target` | |
| `leave` | 离开 | `target?` | |
| `play` | 玩 / 玩耍 | `with?` | 避免与 `channel=play` 混淆（仅名称层面） |
| `ask` | 询问 / 请求 | `topic`, `target?` | |
| `help` | 帮忙 | `target?`, `task?` | |

- 表中动词与现有示例一致（如 `cook`、`give_money`）。新增动作优先复用表中动词；无法归类的再用游戏特有动词，
  并写明参数说明。
