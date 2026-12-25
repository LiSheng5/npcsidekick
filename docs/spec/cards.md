# 卡片规范：角色卡、记忆卡与（预留）包标识

> 状态：v1 草案。本文定义 `personas/{id}.json`（角色卡）、`store/{id}_memory.json`（记忆卡）与只写规范的
> 记忆种子分享包、未来注册表的包标识约定。机器 schema 见 `spec/schemas/persona-card.json`、
> `spec/schemas/memory-entry.json`、`spec/schemas/memory-seed.json`；写法教程见 [创作者指南](../creator-guide.md)。
> 规范性关键词（MUST / SHOULD / MAY）按 RFC 2119 解释。

## 0. 标识符规则（`npc_id` / `save_id`）

这是**防目录穿越**的硬约束，所有把 id 拼进文件名的路径（`personas/`、`store/`）共用这一口径：

- 字符集（代码真相）：`^[\w.-]{1,64}$`，服务端使用 Python `re` 的 Unicode `\w`（`re.UNICODE`），因此：
  - 允许：字母（含中文与大小写）、数字、下划线 `_`、点 `.`、连字符 `-`；
  - 长度 1–64；
  - 禁止作为完整 id 的 `.` 与 `..`。
- **角色卡 / NPC id 额外限制**：MUST NOT 以 `_` 开头。`_` 开头的文件（如 `_模板.json`、`_角色卡说明.md`、
  `_备份.json`）是模板 / 说明 / 备份的保留前缀，不算 NPC：角色枚举跳过，`/api/talk` 与控制台角色卡接口一律拒绝。
- **文件名即 `npc_id`**：一张角色卡 MUST 是 `personas/{id}.json`，文件名词干就是游戏侧认识的 `npc_id`。
  没有额外映射表在角色卡里。
- `save_id` 与 `npc_id` 同口径（`^[\w.-]{1,64}$`，且不是 `.` / `..`）；`save_id` 不要求非 `_` 开头。
- **不要改运行时 id 规则**：`core/paths.py` 的 `NPC_ID_RE` 是唯一定义；元字段里的 `author/id` 命名空间（§4）
  只是未来注册表的包标识，不参与本地文件名与运行时 id 校验。

## 1. 角色卡（`personas/{id}.json`）

一张卡 = 一个 NPC = 一个 JSON 对象（UTF-8）。**除 `id` 外所有字段都是可选的**；`{"id": "x"}` 也能跑
（会退化成「你是一个游戏角色」）。

### 1.1 核心字段

| 字段 | 类型 | 进提示词？ | 说明 |
|---|---|---|---|
| `id` | string | 否（不进模型消息） | 唯一必填；与文件名一致。控制台保存时若给且与路径不一致 → 400；缺失时自动补路径 id |
| `name` | string | 否 | 显示名，仅控制台 / 关系网展示（缺失时列表显示 id） |
| `profile` | string 或 string[] | **是（原样）** | 自由人设。字符串原样进系统提示词；字符串数组按行拼接。写了它，`identity` / `personality` / `speech_style` / `voice_samples` / `taboos` 全部忽略 |
| `identity` | string | 是（无 `profile` 时） | 身份标签 |
| `personality` | string | 是（无 `profile` 时） | 性格标签 |
| `speech_style` | string | 是（无 `profile` 时） | 说话风格标签 |
| `voice_samples` | string[] | 是（无 `profile` 时） | 语气锚点（模型模仿的语气样例） |
| `taboos` | string[] | 是（无 `profile` 时） | 忌讳 / 绝不做的事 |
| `rules.replies` | object（string → string） | 否（仅 LLM 不可用时兜底） | 关键词 → 兜底台词；按 JSON 键顺序命中第一条包含关系 |
| `rules.fallback` | string | 否（兜底） | 万能兜底台词；缺省回 `……` |
| `entity_synonyms` | object（string → string 或 string[]） | 否（供记忆检索） | 同义词族：标准词 → 别名列表；标准词本身也应写进列表，否则检索可能不命中 |
| `voice` | string | 否 | TTS 音色名（如 `zh-CN-XiaoxiaoNeural`）；依赖 `edge-tts` |
| `relations` | array of object | 否 | 关系网（仅控制台关系图）；条目可含 `who` / `target` / `how` / `type` / `weight` / `score` 及任意扩展元数据 |
| `game` | string | 否 | NPC 所属游戏（如 `模拟人生4`）；只用于控制台关系网按游戏分组筛选，不进提示词；留空归入「未分组」 |

- `name` 不进系统提示词；角色卡里没有「让模型自称 name」的专用字段，需要名字请写进 `profile` 或 `identity`。
- 读取容忍：`core/personas.read_persona` 只要求文件是 JSON 对象；字段类型写错（如 `taboos` 写成字符串）
  不会崩，只是该项不生效（`rules` 写错则当没写）。
- 读取失败（缺文件 / JSON 损坏 / 非对象 / 编码错误）→ `PersonaError`：游戏面转 400，控制台对缺卡回 404、对坏卡回 400。

### 1.2 可选元字段（T3）

以下字段全部**可选**，用于一句话简介、作者与分发信息；**不进系统提示词**、不改运行时 id 规则、控制台以只读面板展示：

| 字段 | 建议类型 | 含义 |
|---|---|---|
| `schema_version` | integer ≥ 1 | 卡片结构版本（如 `1`） |
| `summary` | string | 一句话简介（仅展示/分享说明用，不进系统提示词） |
| `author` | string | 作者；可写未来包标识 `author/id`（见 §4） |
| `license` | string | 许可协议；公开投稿的原创角色卡默认 `CC-BY-4.0`（见下方许可约定） |
| `rating` | string | 内容分级 / 适龄提示（如 `全年龄`） |
| `tags` | string[] | 标签 |
| `requires` | object | 依赖声明，如 `{"adapter": "sims4", "protocol": ">=1.0"}` |

约定：

- **许可与版权**：
  - 公开投稿的原创角色卡默认以 **CC-BY-4.0** 发布，`license` 写 `"CC-BY-4.0"` 并填写 `author`；
  - 同人内容注明原作，并遵守原作方的相关规定；
  - 本地自用的角色卡不要求填写 `author` / `license`；
  - 仓库代码本身仍为 MIT（`LICENSE` 文件不变）。
- **读取容忍、原样保存**：读取时不做类型校验；控制台保存（整份覆盖写）与手改 JSON 都保留这些字段
  以及一切未知字段；它们不会被读取逻辑清洗掉。
- **不进提示词**：`core.personas.build_system_prompt` 只读 `profile`（或 `identity` / `personality` /
  `speech_style` / `voice_samples` / `taboos`），元字段与未知字段天然不进入模型消息。
- 元字段**不**出现在控制台字段帮助表 `PERSONA_FIELD_HELP`（那是与本文档字段表同步的用户字段表；
  元字段只需在此规范说明）。
- 未知字段（含以下划线 `_` 开头的备注键）一律**原样保留、不进提示词**（见 [§3 未知字段与向前兼容](#3-未知字段与向前兼容)）。

### 1.3 角色卡 JSON 分享文件与控制台导入导出

角色卡 JSON 本身就是分享文件：不套外壳、不加 `format_version`、不改名 `schema_version`，也不包含记忆、头像或聊天记录。

- **导出**：控制台只对已保存的卡显示「导出」；重新 `GET /api/personas/{id}` 取上次保存的内容，强制把卡内 `id`
  设为当前文件名，按 UTF-8、2 空格缩进下载为 `{id}.json`，其余字段（含未知字段）原样保留。
- **导入**：只接受顶层为 JSON 对象且带合法 `id`（同 §0 口径，`npcIdProblem` 前端预校验）的 `.json` 文件；
  写入前预览完整 JSON 并经用户确认（`confirmLeaveGuard` 保护未保存修改）；重名时可选「改名」（默认建议 `{id}-2`
  递增、长度 ≤ 64）、「覆盖」或「取消」，最后走 `PUT /api/personas/{id}` 整份写入并同步卡内 `id`。
- 导入/导出不读写 `store/` 记忆卡、头像或聊天记录，也不新增后端接口。

## 2. 记忆卡（`store/{id}_memory.json`）

一个 NPC 一张记忆卡，文件是**记忆条目组成的 JSON 数组**（UTF-8，缩进 2 空格，可手改，存盘即生效）。

### 2.1 条目字段

| 字段 | 必填 | 类型 | 说明 |
|---|---|---|---|
| `id` | 归一化补全 | string | 缺省补 `uuid4().hex`；旧卡保留原 id（如 `mem_...`） |
| `content` | **是** | string（非空白） | 记住的事；缺失或空白 → 整卡按损坏处理（`ValueError`） |
| `importance` | 归一化补全 | integer 0–9 | 缺省 5；非法类型回落 5，越界钳制到 0–9 |
| `category` | 归一化补全 | string | 缺省 `general`；空白回落 `general` |
| `created_at` | 归一化补全 | number | epoch 秒；缺省当前时间；非法回落当前时间 |
| `origin` | 否（只读可选） | `seed` / `player` / `imported` | 来源标记；**缺省时不写该键**（旧卡字节兼容） |

- **未知字段原样保留**：`_normalize_entry` 以 `dict(raw)` 为底，因此手改卡里的其它字段不会被清掉。
  但契约只定义上表字段。
- `origin` 的写入规则（只读标记）：
  - `remember` 工具**新增**条目时写入 `origin: "player"`；
  - 通过 `replaces` 更新旧条目时**不动**旧条目的 `origin`；
  - 控制台手工新增条目**不写** `origin` 键（约为缺省，不是 `player`）；
  - 外部导入（预留）可写 `imported`；
  - `origin` **只读**：`memory.update_entry` 可改字段只有 `content` / `importance` / `category`；
    控制台 `PUT /api/npcs/{npc_id}/memory/{entry_id}` 的 `_EDITABLE_FIELDS` 同样不含 `origin`（只给 `origin` → 400）；
  - 读取容忍任意取值（即使手改成枚举外的值也能读，只是不建议）。
- `category = "action"`（旧版动作结果卡）**写入口硬闸**：控制台 add/update、remember 工具与
  `memory.add_entry` / `update_entry` / `remember_entry` 一律拒绝（400 / 工具错误 / `ValueError`）；
  动作结果不写记忆卡，读取侧也没有针对它的特殊处理。
- 记忆不自动注入上下文：NPC 需要往事时由模型自己调用 `recall`；写入与更新由 `remember` 工具
  （`replaces` 填 `recall` 返回的 6 位短编号，唯一前缀命中时原地更新）。
- 记忆卡损坏（非 JSON 数组 / 条目缺 `content` / 非法 UTF-8）→ 响亮失败（游戏面 / 控制台 400 或工具错误），
  不做静默丢弃。写入是原子写（临时文件 + `os.replace`）。

### 2.2 种子记忆 vs 存档记忆

- **种子记忆（`origin: "seed"`）**：随角色/作品预置、可分享的基础记忆条目；**只读来源标记**，
  写入可由导入器或手改标注（本步骤未实现导入导出）。
- **存档记忆（`origin: "player"` 或未标）**：玩家与 NPC 互动中由 `remember` 工具记住的条目；
  属于玩家体验与存档数据，**不得**随种子分享包对外分享。
- `origin: "imported"`：预留，用于外部导入的条目。

### 2.3 记忆种子分享包（只写规范，不实现）

未来的分享格式规范如下（`spec/schemas/memory-seed.json`）：

```json
{
  "schema_version": 1,
  "kind": "memory_seed",
  "entries": [
    {
      "id": "0b1c…",
      "content": "玩家很爱吃面。",
      "importance": 6,
      "category": "preference",
      "created_at": 1760000000.0,
      "origin": "seed"
    }
  ]
}
```

- 顶层 MUST 包含 `schema_version`（整数 ≥ 1）、`kind`（固定 `"memory_seed"`）、`entries`（数组）；不允许额外顶层字段
  （`additionalProperties: false`）。
- 每条 `entries` 条目 MUST 显式带 `origin: "seed"`，且 MUST 包含完整基础字段
  （`id` / `content` / `importance` / `category` / `created_at`）。
- **只允许 `origin=seed` 的条目对外分享**：`player`（玩家互动记住）与 `imported` 条目不得进入分享包。
- 本步骤**只写规范、不实现**导入导出工具与接口；后续实现时不得放宽「仅 seed 可分享」这一条。

## 3. 未知字段与向前兼容

- 角色卡与记忆卡都以**读取容忍**为前提：读到不认识的字段原样保留、不报错、不注入提示词。
- 这保证旧卡在新版本继续可用，也保证手写备注（如 `_备注`）不被清理。
- 反向约束：规范只定义上表字段的语义；依赖未定义字段参与模型行为是不受支持的。

## 4. （预留）包标识与未来注册表命名空间

- 命名空间形态：`author/id`（例如 `laozhou/gothic_bella`），用于**未来注册表 / 索引仓库**里的包标识。
- 它**不是**运行时 `npc_id`：本地安装到 `personas/` 时另有本地 id（仍受 §0 的 `^[\w.-]{1,64}$` 约束，
  且不能用 `/`——防止目录穿越）。当前代码**不解析、不校验** `author/id`，也不据此建索引或安装包。
- 注册表 / 索引仓库、网站、注册表包安装与 Tavern 卡导入均**不属于本步骤**（见 [设计说明 · 后续](../design-notes.md)）；
  控制台对单个角色卡 JSON 文件的导入/导出见 §1.3，不涉及注册表包安装。
