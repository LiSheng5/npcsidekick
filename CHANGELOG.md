# 变更记录

本文件记录用户可感知的行为、协议、配置与文档变更。协议版本策略见 [docs/spec/protocol.md](docs/spec/protocol.md)，
兼容与弃用规则见 [docs/compat-policy.md](docs/compat-policy.md)。

## [1.0-draft] — 2026-12-25

### Added

- **角色卡一键导入 / 导出**：控制台「角色卡」页新增「导入」（「新建」旁）与「导出」（仅已保存的卡显示）按钮。
  角色卡 JSON 原样作为分享文件（不套外壳、不加 `format_version`、不改名 `schema_version`，不带记忆/头像/聊天记录），
  复用现有 `GET` / `PUT /api/personas/{id}` 接口，无新增后端接口与前端依赖。
  - 导出重新 `GET` 上次保存内容，按 UTF-8、2 空格缩进下载 `{id}.json`，强制卡内 `id` 等于当前文件名并保留未知字段；
    页面有未保存修改时提示「导出的是上次保存的版本」。
  - 导入校验 JSON 顶层对象与 `id`（`npcIdProblem`），写入前预览完整 JSON 并提示内容会进系统提示词；沿用 `confirmLeaveGuard`
    保护未保存修改；重名时可选「改名」（默认建议 `{id}-2` 起递增且 ≤ 64 字符、再校验查重）、「覆盖」或「取消」，Esc 视为取消；
    导入成功后直接打开该卡。外来内容仅以 `textContent` 展示；同一文件可连续选两次导入。
- **`summary` 可选元字段**：角色卡新增可选字符串 `summary`（一句话简介，不进系统提示词），加入控制台元数据只读面板
  `PERSONA_META_KEYS`，同步 `spec/schemas/persona-card.json`、`docs/spec/cards.md` 与 `docs/creator-guide.md`。

### Changed

- **角色卡许可说明细化**：公开投稿的原创角色卡默认 CC-BY-4.0 并填写 `author`；同人内容注明原作并遵守原作方规定；
  本地自用的卡不要求填写；代码仍为 MIT，`LICENSE` 未改动（`docs/spec/cards.md`、`docs/creator-guide.md`）。

## [1.0-draft] — 2026-12-20

第一步：协议收敛与文档拆分（v1 草案基线）。

### Added

- **协议版本与能力协商**：新增 `core/protocol.py`（`PROTOCOL_VERSION = "1.0-draft"`、`parse_major()`）；
  `POST /api/capabilities` 要求 `protocol_version` 必填（缺省 / 解析不出 / 主版本不兼容 → 400），
  响应新增 `protocol_version`、`warnings`（当时恒为空数组；第二轮起承载实际告警，见下）；`POST /api/talk` 响应头新增 `X-Protocol-Version`。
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
  参数级未知键与动作级未知字段先按原状放行/丢弃，随后第一批收紧改为直接 400（见 Removed）。
- **`NPC_VALIDATE_ACTION_ARGS` 默认改为开**：缺必填 / 类型不符 / 不在枚举内 / 越出 `minimum` / `maximum` 的调用
  不再下发给 mod，回灌错误让模型重发；设为 `0` 可退回宽松转发（排障出口）。数值边界校验此前仅开关开启时生效。
- **协议全面收紧（第一批）**：`/api/capabilities` 要求 `protocol_version` 必填且主版本兼容
  （缺省 / `null` / 解析不出 / 不兼容 → 400）；`execute_url` 只接受不写或合法 `http(s)` URL；
  动作级只允许 `name` / `description` / `params`、参数级只允许 `type` / `description` / `enum` /
  `minimum` / `maximum` / `optional`（未知键 400）；`params` 及参数键的 `null`、`type` 大写/空白宽容写法改为 400；
  响应移除 `legacy`（`warnings` 保留，第二轮起承载实际告警，见下）。`/api/action_result` 要求 `call_id` 必填，
  响应改为 `{ok, npc_id, call_id, matched}`；`/api/talk` 的 `save_id` / `channel` / `voice` / `mod` 不写仍用缺省，
  写了必须是标准类型（`null` / 错类型 400，`voice` 不再按真值强转）。`mock_brain.py` / `mod_selftest.py` / 控制台「模拟报到」同步。

### Removed

- **动作参数的老字符串写法已移除**：`POST /api/capabilities` 的 `params` 值必须是对象，字符串直接 400
  （移除口径见 [docs/compat-policy.md](docs/compat-policy.md)）。
- **`desc` 别名已移除**（T2 修订，v1 冻结前允许的破坏性变更）：动作级与参数级都只认标准写法 `description`，
  任意位置出现 `desc` 一律 400（即使同时给了 `description`）；参数值也必须是对象（老字符串一并 400）。
  400 报错会点名 `actions[i]`、动作名、参数名（如 `params.dish`），并给出应改成的正确示例。
- **旧 mod 兼容路径移除（第一批收紧）**：`/api/action_result` 不带 `call_id` 的 FIFO 兜底、`note` 字段与响应
  `entry: null`；`/api/capabilities` 的 `legacy` 字段与版本告警放行（`protocol_version_unparseable` /
  `protocol_version_incompatible`）；动作级/参数级未知键的静默忽略与丢弃。
  见 [docs/compat-policy.md](docs/compat-policy.md)。

### Documentation

- **角色卡许可明确为 CC-BY-4.0**：`docs/creator-guide.md` 与 `docs/spec/cards.md` 写明角色卡统一以 CC-BY-4.0 发布
  （`license` 写 `"CC-BY-4.0"`）；仓库代码仍为 MIT。
- **兼容策略取消固定保留期**：不再承诺「至少保留一个 MINOR」；明确旧写法留到维护者主动移除、移除即记入
  [docs/compat-policy.md](docs/compat-policy.md)（该文件后来精简为几行口径，历史记录以本文件为准）。
- README 缩短为一屏半（它是什么 / 快速开始 / 文档索引）；全部原内部锚点链接已修复；
  不一致处按「代码是真相」更新文档。

### 第二轮协议调整（2026-12-21）：运行时宽容、开发期严格

版本仍为 `1.0-draft`，不冻结 v1。

#### Added

- **统一 warnings**：新增 `core/warnings.py`，warning 形如 `{code, path, message}`；`/api/capabilities`、
  `/api/events`、`/api/action_result` 响应统一带 `warnings`（无告警为 `[]`）；新增
  `spec/schemas/capabilities.response.json`、`events.response.json`、`action_result.response.json` 与对应 examples。
- **事件 `phase`**：`to_npc` 与 `by_player` 新增可选 `phase`（`started` 缺省 / `finished` / `interrupted` / `failed`）；
  合并键纳入 `phase`，不同 `phase` 互不合并；旧库自动补列（旧行默认 `started`）；展示层仅在非 `started` 行的
  `summary` 后、`×n` 前加 `〔已结束〕` / `〔被打断〕` / `〔失败〕` 标记（`started` 行文本逐字不变）。
- **参数关键字**：参数级新增 `default`、`examples`、`minLength`、`maxLength`、`pattern`、`exclusiveMinimum`、
  `exclusiveMaximum`；`default` / `examples` 只进 LLM 工具定义供模型参考（大脑不替 mod 补默认值）；
  其余在 `NPC_VALIDATE_ACTION_ARGS` 开启时参与调用校验；`pattern` 防 ReDoS（≤200 字符、`re.compile` 预编译、
  静态拒绝反向引用与嵌套量词、被匹配值 ≤256 字符、`re.fullmatch` 整串匹配）；不含新关键字的旧输入工具定义快照逐字节不变。
- **动作级 `timeout_seconds`**：正数秒；运行时取 `min(timeout_seconds, NPC_EXECUTE_TIMEOUT)`，超过全局值按全局钳制
  并记日志；不进 LLM 工具定义。
- **自测工具**：`scripts/mod_selftest.py` 的 b1 / b2 对 `ok:false` 判失败并输出 `note`；`status` 非规范小写
  （如 `"DONE"` / `" done "`）判 warning；任何响应里的非空 `warnings` 默认视为失败（`--allow-warnings` 放行）；
  a2 校验 `{code, path, message}`；汇总区分通过 / 警告 / 失败；退出码只有全部通过为 0，警告或失败均为 1。
- **控制台「模拟报到」**：响应带 `warnings` 时用警告横幅展示数量与明细。

#### Changed

- **运行时宽容（未知键 / null / 超长 / 无效边界）**：`/api/capabilities` 顶层 / 动作级 / 参数级与 `/api/events` 顶层
  未知键忽略 + 告警 `unknown_key`（`x-` 开头静默；`/api/talk` 顶层未知键只记结构化日志）；可选字段写 `null`
  视为未提供（必填字段与错误类型仍 400，`protocol_version: null` 仍 400）；`events` 的 `label` 超过 8 字符截断 +
  告警 `label_truncated`；`minimum` / `maximum` 写在非数值参数上忽略 + 告警 `bound_ignored` 且不进工具定义
  （新关键字同口径）；`/api/action_result` 的 `npc_id` / `action` 与登记不一致仍按 `call_id` 销账并告警
  `action_result_mismatch`；`severity` 写布尔的 400 报错文案明确提示「不能是 true/false，必须是 0–9 的整数」；
  `call_id` 销账口径写明为「忽略首尾空白后精确匹配」。
- **事件语义与可见性**：`docs/spec/vocab.md` 不变量改为「事件必须是游戏侧实际观察到的事实，不得伪造结果」，
  `_started` 降级为交互类事件的可选写法、新推荐动词级 `type` + `phase`；severity 分档表与动词表明确为校准参考；
  「禁止轻易标 `public`」从协议移入 `docs/mod-guide.md` 的「Sims 4 约定：可见性与 `public`」，
  协议只描述 `witnessed` / `public` 的语义。
- **文档与规范同步**：`docs/spec/protocol.md`、`docs/spec/vocab.md`、`docs/mod-guide.md`、`spec/README.md`、
  `spec/schemas/*.json`、`spec/examples/` 与实现同步；`execute_url` 写明只校验格式、可达性由 `mod_selftest` 检查；
  `scripts/mock_brain.py` 与真实大脑保持同口径。
- **后续事项**：`docs/design-notes.md` §6 记入本轮不做项（`array` / `object` 参数类型、NPC 自主事件与世界事件的事件归属
  `kind`、事件 `merge: false`、动作 `long_running` 提示、参数条件依赖），等第二个游戏适配后再评估。

## [1.0-draft] — 2026-12-22

术语统一：把「接入大脑的程序」从 `mod` 统一改名为「适配器（`adapter`）」。协议版本保持 `1.0-draft`。
移除口径见 [docs/compat-policy.md](docs/compat-policy.md)；本次取舍理由见本节。

### Changed

- **协议字段改名**（请求 / 响应 / SSE 帧）：`mod` → `adapter`

  | 位置 | 旧 | 新 |
  |---|---|---|
  | `POST /api/capabilities` 请求与响应 | `mod` | `adapter` |
  | `POST /api/talk` 请求 | `mod` | `adapter` |
  | `POST /api/action_result` 请求 | `mod` | `adapter` |
  | `POST /api/events` 请求 | `mod` | `adapter` |
  | 大脑 → `execute_url` 的执行请求体 | `mod` | `adapter` |
  | SSE `action` 帧记录 | `mod` | `adapter` |
  | 工具命名空间 | `mod__action` | `adapter__action` |
  | `POST /api/talk` 响应头 | `X-Mod-Heartbeat-Timeout` | `X-Adapter-Heartbeat-Timeout` |
  | `GET /api/state` / 控制台 `GET /api/capabilities` | `mods` | `adapters` |
  | 环境变量 | `NPC_MOD_HEARTBEAT_TIMEOUT` | `NPC_ADAPTER_HEARTBEAT_TIMEOUT` |
  | 角色卡元字段 `requires` | `mod` | `adapter` |

- **报到新增可选字段 `game`**（哪个游戏），与 `adapter`（哪个接入实现）分开：本次**只接收、记录并在响应中回显**，
  不参与任何路由或隔离逻辑。示例：`{"game": "sims4", "adapter": "sims4", ...}`。
  不写 / `null` / 空白串 = 未提供（回显 `null`）；非 `null` 非字符串 → 400。
- **文件改名**：`docs/mod-guide.md` → `docs/adapter-guide.md`；`scripts/mod_selftest.py` → `scripts/adapter_selftest.py`
  （CLI 参数 `--mod` → `--adapter`）；`web/console/pages/mods.js` → `adapters.js`（控制台路由 `#/mods` → `#/adapters`）；
  `tests/test_multi_mod.py` → `tests/test_multi_adapter.py`。
- **文档与界面文案**：中文统一用「适配器」；协议标题改为「适配器 ↔ 大脑」；`docs/spec/protocol.md` §0 新增术语表
  （游戏 / 游戏 mod / 适配器 / 大脑）；适配器开发指南开头加「如果你在写游戏 mod 来接入大脑，看的就是这篇。」
- **自测工具新增检查项 a3**：`scripts/adapter_selftest.py` 现在会发一个带旧 `mod` 字段的报到请求，
  断言大脑回 400（通过数由 6 变 7）。
- **机器可读规范同步**：`spec/schemas/*.json`、`spec/examples/` 与 `spec/openapi.json`（`python scripts/export_openapi.py` 重新生成）已对齐。

### Removed

- **旧字段 `mod`**：直接移除，**不留别名、不设弃用期、不能静默忽略**。四个契约端点
  （`/api/capabilities`、`/api/talk`、`/api/action_result`、`/api/events`）的请求体里出现 `mod` 一律返回 **400**，
  报错提示改用 `adapter`。旧字段在「未知键忽略 + 告警」的宽容口径**之前**就被拒绝
  （`server.py` `_reject_legacy_adapter_key()`；`scripts/mock_brain.py` 同口径）。
- **旧工具命名空间** `mod__action`：不再产生。

### 兼容与保留

- **事件库无需迁移**：`world_events` 只有 `game` 列、没有 `mod` 列。
- **角色卡 `requires` 只认 `adapter`**（旧键 `mod` 已移除，不留别名）。磁盘上已有的旧卡**不受影响** ——
  角色卡读取对未知字段一律原样保留、不进提示词、不改写，**不需要迁移**。
- **环境变量改名**：`NPC_MOD_HEARTBEAT_TIMEOUT` → `NPC_ADAPTER_HEARTBEAT_TIMEOUT`（不留别名、不设弃用期）。
  ⚠️ 现有部署若设过旧变量名，改名后会静默回落默认值 60 秒 —— **需要同步改启动脚本 / 环境变量**。
- 指**游戏社区第三方内容 mod** 的地方仍写「游戏 mod」。

## [1.0-draft] — 2026-12-22（清理旧协议与兼容代码）

协议版本保持 `1.0-draft`；口径见 [docs/compat-policy.md](docs/compat-policy.md)。

### Changed

- **兼容政策改写**：`docs/compat-policy.md` 精简为几行 —— 维护者是唯一用户，旧写法和旧数据格式可直接删除；
  删本地数据读取路径前先备份并确认数据已迁移；变更记入本文件。原文件里的兼容状态表与历史移除记录不再保留，
  指向这些旧章节的链接（`README.md`、`docs/spec/protocol.md` 与本文件）已修正。

### Removed

- **旧 `mod` 字段的拒绝逻辑**：`server.py` 的 `LEGACY_ADAPTER_KEYS` / `_reject_legacy_adapter_key()` 及其四个
  调用点、`scripts/mock_brain.py` 的同口径拒绝、`scripts/adapter_selftest.py` 的 a3 检查、
  `capabilities.request` / `events.request` schema 里的 `not: {"required": ["mod"]}` 与 `spec/README.md` 的说明
  全部删除。删后请求里的 `mod` 按普通未知键处理（忽略 + 告警 `unknown_key`；`/api/talk` 只记日志）。
- **`Registry.actions()` / `Registry.execute_url()` 与回合级 `execute_url` 回落**：`tools.action_execute_url()`、
  `turn.py` 各函数与 `stream_turn` 的 `execute_url` 参数一并删除；动作条目自带的 `execute_url` 是执行接口的唯一来源。
  相关测试改为测 `tool_capabilities()`。
- **控制台「可能是旧版后端」提示分支**：`console_api.py` 三个 404 分支与 `web/console/base.js`、
  `web/console/model_page.js` 的对应提示删除，保留正常的错误处理。

### Changed（行为变更）

- **动作工具名统一为 `adapter__action`**：只有一个适配器时也带前缀（`tools.action_tool_name()` 不再有
  `namespaced` 参数，`Registry.tool_capabilities()` 不再按适配器数量切换命名）；超长截断与撞名处理不变。
  发给适配器的 `action` 仍是原始动作名，适配器协议不变。协议文档、适配器指南、README、design-notes、词表、
  `tests/test_multi_adapter.py` 等测试与工具快照已同步（快照差异经逐项核对只来自改名）。
  角色卡、提示词与控制台里没有写死裸动作名。

### Removed（本地数据兼容）

- **`events.py` 的旧表迁移与补列**：`_LEGACY_TABLES` / `_legacy_tables()` / `_backup_legacy_db()` /
  `_migrate_legacy()` / `_ensure_columns()` 全部删除，`tests/test_events_migration.py` 与
  `tests/test_events.py` 里的旧库补列用例删除。删前已把 `store/events.db` 备份为
  `store/events.db.bak-20261222`（未覆盖既有 `events.db.bak`），并触发一次补列核对：现役库
  `world_events` 已有 `phase` 列，行数不变（2 / 1），无旧表。
- **`memory.py` / `turn.py` 的 `pinned` 处理与旧动作结果卡读取**：`memory._normalize_entry` 不再丢 `pinned`
  （未知字段原样保留）；`resolve_id` / `retrieve` 不再按 `category == "action"` 过滤；`turn.py` 的
  `_recent_result_lines()`、`recent_results_limit()` / `recent_results_minutes()`
  （`NPC_RECENT_RESULTS` / `NPC_RECENT_MINUTES`）与近况层「最近动作结果」一组一并删除，回合不再预读记忆卡。
  缺字段的默认值归一化保留（手改记忆卡仍会用到）。`context.assemble()` 的 `recent_results` 形参与
  近况层「最近动作结果」分组（`_GROUP_RESULTS` / `_PRIO_RESULTS`）一并删除，近况层只剩
  进行中 / 待确认两组；`docs/design-notes.md` 的砍序说明与 `tests/test_context.py` 同步。
- **`events.py` 的 `game='default'` 查询兜底**：`_scope_sql()` 与 `list_events()` 给了 `game` 时只按该游戏过滤
  （`game=?`），不再把 `game='default'` 的旧数据一并算进来；不给 `game` 仍不按游戏过滤。
  ⚠️ 行为变更：以前不带 `adapter` 写入（`game='default'`）的事件，带 `adapter` 的对话也能看到；现在看不到。
  现役 `store/events.db` 只有 `game='sims4'` 的行，没有 `default` 行，删除后无数据被隐藏。
  `docs/spec/protocol.md` §3.2 / §4.2 与 `tests/test_events_scope.py`、`tests/test_events_api.py` 同步。
- **`core/settings.py` 的旧 key 变量名别名**：`DEEPSEEK_API_KEY` / `OPENAI_API_KEY` / `ZHIPU_API_KEY`
  不再被读取，只认 `NPC_API_KEY`；`core/factory.py` 的报错文案、`docs/reference/config.md` 与测试同步。
- **`core/settings.py` 的 `base_url` 旧变量名别名**：`DEEPSEEK_BASE_URL` / `OPENAI_BASE_URL` 不再被读取，
  只认 `NPC_BASE_URL`；`docs/reference/config.md` 与 `core/config.py` 的注释同步。厂商相关配置不动。
  ⚠️ 现有部署若设过旧变量名，删后会回落「按模型名猜厂商」——**需要改用 `NPC_BASE_URL`**。

### Added（硬闸）

- **`category == "action"` 写入口硬闸**：`memory.add_entry` / `update_entry` / `remember_entry`
  与 `remember` 工具一律拒绝（旧版动作结果卡不再写入）：控制台 add/update 返回 400，工具返回错误结果。
  动作结果不写记忆卡。
