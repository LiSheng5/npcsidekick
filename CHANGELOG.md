# 变更记录

本文件记录用户可感知的行为、协议、配置与文档变更。协议版本策略见 [docs/spec/protocol.md](docs/spec/protocol.md)，
兼容与弃用规则见 [docs/compat-policy.md](docs/compat-policy.md)。

## [1.0-draft] — 2026-12-20

第一步：协议收敛与文档拆分（v1 草案基线）。

### Added

- **协议版本与能力协商**：新增 `core/protocol.py`（`PROTOCOL_VERSION = "1.0-draft"`、`parse_major()`）；
  `POST /api/capabilities` 要求 `protocol_version` 必填（缺省 / 解析不出 / 主版本不兼容 → 400），
  响应新增 `protocol_version`、`warnings`（当前恒为空数组）；`POST /api/talk` 响应头新增 `X-Protocol-Version`。
- **动作参数 JSON Schema 子集**：动作级只认 `description`（标准 JSON Schema 字段）；
  参数支持 `description`、`minimum`、`maximum`；`NPC_VALIDATE_ACTION_ARGS` 默认开启，对 `integer` / `number`
  做 `minimum` / `maximum` 边界校验（越界不下发 mod）；工具定义快照测试锁定等价输入下与改动前逐字节一致。
- **角色卡与记忆卡可选元字段**：角色卡支持 `schema_version` / `author` / `license` / `rating` / `tags` / `requires`
  （原样保存、读取容忍、不进提示词，控制台只读展示）；记忆条目支持只读 `origin`（`seed` / `player` / `imported`，
  `remember` 工具新增条目标 `player`，控制台新增留空，缺省不写键）；新增记忆种子分享包规范（只写规范，不实现导入导出）。
- **机器可读规范**：新增 `spec/`（`openapi.json` 端点快照、`schemas/` 11 个 JSON Schema、`examples/` 合法/非法示例）
  与 `scripts/export_openapi.py`；新增设置类/示例校验与 schema ↔ 服务端判定对齐测试。
- **mod 作者工具**：新增 `scripts/mock_brain.py`（不依赖 LLM 的最小大脑）与 `scripts/mod_selftest.py`
  （能力协商 / 动作执行 / 事件写入一致性自测）。
- **文档拆分**：原 50KB `README.md` 拆为 `docs/spec/protocol.md`、`docs/spec/cards.md`、`docs/spec/vocab.md`、
  `docs/mod-guide.md`、`docs/creator-guide.md`、`docs/user-guide.md`、`docs/reference/config.md`、
  `docs/design-notes.md`、`docs/compat-policy.md` 与本文件；`personas/_角色卡说明.md` 只保留指向 `creator-guide.md` 的指路；
  新增 `scripts/check_doc_links.py` 检查 Markdown 死链与锚点。
- **测试 / 工具依赖**：`requirements.txt` 增加 `jsonschema`（仅测试 / 工具用）。

### Changed

- **能力协商**：`/api/capabilities` 响应在原有 `ok` / `mod` / `actions` 基础上新增 `protocol_version` / `warnings`；
  随后第一批收紧移除 `legacy` 字段并改为严格校验（见下方「协议全面收紧」与 Removed）。
- **动作参数工具定义**：`description` / `minimum` / `maximum` 现在会进入 LLM 工具定义（此前被静默忽略）；
  参数级未知键与动作级未知字段先按原状放行/丢弃，随后第一批收紧改为直接 400（K5 关闭，见 Removed）。
- **`NPC_VALIDATE_ACTION_ARGS` 默认改为开**：缺必填 / 类型不符 / 不在枚举内 / 越出 `minimum` / `maximum` 的调用
  不再下发给 mod，回灌错误让模型重发；设为 `0` 可退回宽松转发（排障出口）。数值边界校验此前仅开关开启时生效。
- **协议全面收紧（第一批）**：`/api/capabilities` 要求 `protocol_version` 必填且主版本兼容
  （缺省 / `null` / 解析不出 / 不兼容 → 400）；`execute_url` 只接受不写或合法 `http(s)` URL；
  动作级只允许 `name` / `description` / `params`、参数级只允许 `type` / `description` / `enum` /
  `minimum` / `maximum` / `optional`（未知键 400）；`params` 及参数键的 `null`、`type` 大写/空白宽容写法改为 400；
  响应移除 `legacy`（`warnings` 保留且当前恒为空数组）。`/api/action_result` 要求 `call_id` 必填，
  响应改为 `{ok, npc_id, call_id, matched}`；`/api/talk` 的 `save_id` / `channel` / `voice` / `mod` 不写仍用缺省，
  写了必须是标准类型（`null` / 错类型 400，`voice` 不再按真值强转）。`mock_brain.py` / `mod_selftest.py` / 控制台「模拟报到」同步。

### Removed

- **动作参数的老字符串写法已移除**：`POST /api/capabilities` 的 `params` 值必须是对象，字符串直接 400
  （见 [docs/compat-policy.md](docs/compat-policy.md) §4）。
- **`desc` 别名已移除**（T2 修订，v1 冻结前允许的破坏性变更）：动作级与参数级都只认标准写法 `description`，
  任意位置出现 `desc` 一律 400（即使同时给了 `description`）；参数值也必须是对象（老字符串一并 400）。
  400 报错会点名 `actions[i]`、动作名、参数名（如 `params.dish`），并给出应改成的正确示例。
- **旧 mod 兼容路径移除（第一批收紧）**：`/api/action_result` 不带 `call_id` 的 FIFO 兜底、`note` 字段与响应
  `entry: null`；`/api/capabilities` 的 `legacy` 字段与版本告警放行（`protocol_version_unparseable` /
  `protocol_version_incompatible`）；动作级/参数级未知键的静默忽略与丢弃（已知差异 K5 关闭）。
  见 [docs/compat-policy.md](docs/compat-policy.md) §4。

### Documentation

- **角色卡许可明确为 CC-BY-4.0**：`docs/creator-guide.md` 与 `docs/spec/cards.md` 写明角色卡统一以 CC-BY-4.0 发布
  （`license` 写 `"CC-BY-4.0"`）；仓库代码仍为 MIT。
- **兼容策略取消固定保留期**：不再承诺「至少保留一个 MINOR」；明确旧写法留到维护者主动移除、移除即记入
  [docs/compat-policy.md](docs/compat-policy.md) §4，同时把兼容状态表按「mod 旧写法（可随 mod 重写随时清理）」与
  「用户本地数据（保留兼容读取）」分组。
- README 缩短为一屏半（它是什么 / 快速开始 / 文档索引）；全部原内部锚点链接已修复；
  不一致处按「代码是真相」更新并在 [docs/design-notes.md](docs/design-notes.md#6-已知差异) 记录 K1–K6。
