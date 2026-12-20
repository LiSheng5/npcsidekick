# 兼容策略

> 本文件回答两个问题：**什么时候可以删旧写法**、**弃用要走什么流程**。
> 版本语义与「什么算破坏性变更」见 [协议规范 §1](spec/protocol.md#1-版本策略与兼容性)。

## 1. 总原则

- **v1 冻结前**：保持现有 mod、角色卡、记忆卡不改一个字也能继续工作；除已记录的移除（见 §4）外，
  **不删除任何旧写法**，新字段一律可选、缺省行为与现在完全一致。
- **v1 冻结后**：任何旧写法在正式移除前，**至少保留一个次版本（MINOR）**（本口径为占位约定，
  真正删除的时点由维护者在 v1 冻结时拍板）。
- 线上不接受静默行为变化：凡是会让老输入从「接受」变成「拒绝」或让输出语义变化的改动，都按破坏性变更处理
  （升 MAJOR 或在弃用周期结束后再升）。

## 2. 弃用流程（占位口径）

| 阶段 | 做什么 | 至少持续 |
|---|---|---|
| 1. 宣布弃用 | 在 `CHANGELOG.md` 标 `Deprecated`、在规范文档对应字段写明替代写法；能告警的（如版本协商）在响应 `warnings` / 日志里给 code | 一个 MINOR（冻结后） |
| 2. 兼容保留 | 旧写法继续接受，行为与弃用前一致；新代码优先用新写法 | 至少一个 MINOR（Q7 占位） |
| 3. 移除 | 仅在 **MAJOR** 升级时移除；移除前一个 MINOR 的最后一次发布里再次标注 | 移除属于破坏性变更 |

- **冻结前**：只允许「宣布弃用 + 告警 + 文档提示」，不允许进入阶段 3（除非维护者明确拍板）。
- 文档写错但代码正确时，按「代码是真相」修正文档，不因文档错误改代码（误差条目见 [设计说明 · 已知差异](design-notes.md#6-已知差异)）。

## 3. 当前既有写法与兼容状态

| 写法 / 行为 | 状态 | 说明 |
|---|---|---|
| `/api/capabilities` 不带 `protocol_version` | 兼容保留 | `legacy: true`，按老行为处理，无 warning |
| `protocol_version` 解析不出 / 主版本不兼容 | 兼容保留（只警告） | 返回 `warnings`（`protocol_version_unparseable` / `protocol_version_incompatible`）+ 告警日志，**仍 200 放行**；未来 MAJOR 可收紧 |
| 动作级用 `desc` 代替 `description` | 兼容保留 | 互为别名；同时给时 `description` 优先；新代码建议写 `description` |
| 参数声明用 `desc` 代替 `description` | 兼容保留 | 同上 |
| 参数声明值用**老字符串写法**（如 `"dish": "菜名"`） | **已移除** | 见 §4：报到直接 400；必须写对象 `{"type": "string", "description": "菜名"}` |
| 参数级未知键 | 放行并忽略 | 不引入新的 400，但不保留进工具定义；不要依赖 |
| 动作级未知字段 | 放行但丢弃 | 已知差异 K5；保留它们列入「后续」，本步不做 |
| `/api/talk` 不带 `channel` / `save_id` / `voice` | 兼容保留 | 缺省 `main` / `default` / 不合成语音 |
| `/api/action_result` 不带 `call_id` | 兼容保留 | 按 `(npc_id, action)` 取最早登记（FIFO）；带 `mod` 时只销该 mod 的登记 |
| `/api/action_result` 带 `note` | 兼容保留 | 仍接受（字符串），但不参与销账匹配 |
| `/api/events` 的 `game` / `save_id` 缺省 | 兼容保留 | 均为 `default`；旧表自动迁移到 `world_events` 时也填 `default` |
| 角色卡只写结构化老字段（无 `profile`） | 兼容保留 | 老卡不用迁移；`identity` / `personality` / `speech_style` / `voice_samples` / `taboos` 照旧生效 |
| 角色卡未知字段 / 元字段 | 兼容保留 | 原样保留、不进提示词、不改运行时 id 规则 |
| 记忆条目无 `origin` | 兼容保留 | 缺省不写该键；读取容忍任何取值 |
| 记忆条目无 `importance` / `category` / `created_at` / `id` | 兼容保留 | 读卡时按默认值归一化（5 / `general` / 当前时间 / uuid） |
| 记忆条目 `category: "action"`（旧动作结果卡） | 兼容保留 | 可读、不进 `recall`；新版动作结果不再写卡 |
| `personas/_` 开头的模板 / 说明文件 | 兼容保留 | 不算 NPC、不枚举、不可删 |

## 4. 已发生的移除记录

- **动作参数的老字符串写法**：已由维护者明确移除（提交 `67f9afa`，T5 之后）；`POST /api/capabilities` 的 `params` 值必须是对象，
  字符串 / 数字 / 数组等直接 400。这是冻结前的有意决定，不属于待定事项；记录在此以免与 §1 的「冻结前不删旧写法」混淆。
  **取舍理由**：后续会直接重写 mod，旧 mod 不需要为这一写法背兼容包袱；角色卡、记忆卡以及 §3 表中的其余旧写法仍按兼容保留处理。
  `spec/schemas/capabilities.request.json` 与 `tests/` 已按对象写法对齐。

## 5. 给 mod / 工具作者的建议

- 报到时带上 `protocol_version`，并检查响应里的 `legacy` 与 `warnings`；
- 忽略响应中不认识的字段；不要依赖「动作级未知字段会被保留」（K5）；
- 动作参数一律写对象与 `description`（`desc` 仍可用但建议迁移）；数值参数写 `minimum` / `maximum`；
- 长动作回 `running` 并保存 `call_id`，完成时用 `/api/action_result` 带回；
- 事件上报遵守「先事件、后 talk」串行约定与「只报实测白名单、只到开始为止」的语义边界（见 [mod 作者指南](mod-guide.md)）。
