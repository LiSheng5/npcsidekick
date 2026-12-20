# 使用指南：控制台、模型配置与模型档案卡

> 面向使用本服务的人：怎么启动、控制台各页干什么、怎么配模型、模型档案卡怎么看。
> 配置项完整表与开关行为见 [配置参考](reference/config.md)；角色卡/记忆卡写法见 [创作者指南](creator-guide.md)。

## 1. 启动与入口

```bash
pip install -r requirements.txt

# 可选：中文分词（检索召回更准）与语音
pip install jieba edge-tts

# 配置 LLM 三件套（不预设厂商：OpenAI 兼容端点，或 Claude 原生端点）
set AGENT_MODEL=your-model-name
set NPC_API_KEY=sk-...
set NPC_BASE_URL=https://your-endpoint/v1

# 想用 Claude：模型名写 claude-*，端点留空（自动走官方）或显式填官方端点
# set AGENT_MODEL=claude-sonnet-4-5
# set NPC_BASE_URL=https://api.anthropic.com

uvicorn server:app --host 127.0.0.1 --port 8000
```

- 打开 <http://127.0.0.1:8000/> 会重定向到 `/console/`，即本地控制台（零构建静态页面，无登录，请只在本机/可信内网监听）。
- Windows 也可以直接运行 `start_brain.bat`（用项目 venv 起 uvicorn，见脚本内容）。
- key 也可放工程根目录 `api_key.txt`（不进仓库）或在控制台「模型」页填写（后者明文落 `store/llm_config.json`）；
  接口与日志只给掩码。想更安全就删掉文件、只用环境变量。
- 模型名 / key / 端点任缺一项 → 没有可用大脑：`/api/talk` 会走角色卡 `rules` 的兜底回复，不调用动作。
- 所有 `NPC_*` 配置每次现读环境变量，改完不用重启；详见 [配置参考](reference/config.md)。

## 2. 控制台页面

左侧导航（`web/console/app.js` 注册）：**总览 / 模型 / 关系网 / Mod / 能力 / 记忆卡 / 聊天记录 / 试对话 / 角色卡**。

### 2.1 总览

显示服务器概况：当前模型名、思考档位、NPC 数、记忆总条数、聊天消息总数、心跳超时秒数，以及各 mod 在线状态、
摘要阈值等（数据来自 `GET /api/state` 与 `GET /api/npcs`）。

### 2.2 模型

按**连接方式**引导配置，顶部「模型」页完成所有模型相关设置：

- **厂商直连**：从下拉选厂商，自动填官方端点 + 填 key；key 与对话只发给厂商，不经过任何第三方。
  含 **Anthropic Claude 原生协议**；厂商清单与端点只在 `core/vendor.py` 维护一份（目前 18 家，含豆包 / 混元 / 文心 /
  MiniMax / 阶跃 / 零一 / 百川 / 硅基流动等），经 `GET /api/llm` 下发给页面。
- **自定义端点**：自建、本地或第三方聚合网关（如 Ollama、OpenRouter、One API）。填第三方网关地址时，页面会动态提示
  「对话与 key 会经过网关运营方」——后端不维护网关域名清单，按地址是否为本地/内网/厂商官方端点判断。
- 填完 key 点「连接并拉取模型」自动请求 `POST /api/llm/models` 拉取 `/models` 列表供下拉选择；进页也会按已存配置自动拉一次；
  端点不支持 `/models` 时手输模型名继续（拉不到也返回 200 + `ok: false`，不是错误路径）。
- 思考档位下拉：不指定 / `off` / `minimal` / `low` / `medium` / `high` / `xhigh` / `max`；勾选「该模型不认思考参数」后一个思考参数都不发。
  各家方言换算见 [配置参考 · 思考档位](reference/config.md#4-思考档位按端点方言自动转换)。
- 上下文窗口（`context_window`）：三层合并，**控制台「模型」页 > `store/llm_config.json` > `NPC_CONTEXT_WINDOW`**，
  下限 8000，写坏回落默认 300000 并告警一次。换模型要同步改（滚动摘要阈值 = 窗口 × `NPC_SUMMARY_RATIO`）。
- 页面改动落 `store/llm_config.json`（进程内立即生效）；「重置」类操作调用 `DELETE /api/llm` 清页面设置回到环境变量。
- 成本面板：按模型汇总今日与累计 token 与估算费用（查不到价格的模型只报 token、`cost_usd` 为 `null`，不显示为 0）；
  清空只删 `store/usage_ledger.jsonl`（`POST /api/usage/reset`）。

### 2.3 模型档案卡（窗口 / 价格 / 能力）

控制台「模型」页填了模型名后，下面会显示这张**档案卡**：多大上下文、每百万 token 多少钱、认不认图、认不认思考档。

- 数据来自 [OpenRouter 公开目录](https://openrouter.ai/api/v1/models)（免费、无需 key，覆盖数百模型 / 数十家厂商；
  当前快照数量以 `store/model_catalog.json` 的 `count` / `providers` 为准）。首次点「刷新目录」拉一次落盘到
  `store/model_catalog.json`，**之后完全离线可用**，7 天后提示过期。
- 它是**本地快照 + 联网刷新**，不是发布时固化的静态表 —— 新模型上市，点一下刷新就有。
- 价格是 **OpenRouter 挂牌价（USD / 百万 token）**，与各家官网直连价可能有差，别拿它当账单。
- 窗口只是**建议**：档案卡说 1M，不会自动改你已生效的 `context_window`。要采纳点「用这个窗口」。
- 查不到模型就退回「按模型名关键词猜厂商」的兜底逻辑；没拉过目录也不影响任何功能。

| 接口 | 作用 |
|---|---|
| `GET /api/llm/catalog?q=&provider=&limit=` | 搜本地目录（返回 `models` + 精确匹配的 `match` + 目录状态），不联网不花钱 |
| `POST /api/llm/catalog/refresh` | 重新拉一次目录（联网），失败返回 `ok:false` 但不影响服务 |
| `GET /api/llm` | 状态里多 `vendors`（厂商直连下拉清单） |

> 与 `POST /api/llm/models` 的区别：那个是问**你的端点**有哪些模型（要 key，可能 404）；这个查**本地目录**里模型的底细（不要 key）。

### 2.4 关系网

根据角色卡的 `relations` 字段绘制关系图（只读展示，不影响对话）。`relations[].who` 可以写不存在的 id（玩家/阵营/物件），
控制台会补成合成节点。节点可上传头像（`POST /api/npcs/{npc_id}/avatar`，前端转 data URI 提交，单张上限 2MB，
落 `avatars/{id}.<ext>`，静态挂在 `/avatars`）。

### 2.5 Mod / 能力

只读查看已报到 mod 的能力清单与在线状态（`GET /api/capabilities`：每个 mod 的 `online`、`last_seen_s_ago`、`actions`、
`execute_url`），并提供「模拟报到」表单（直接调 `POST /api/capabilities`，用于没有游戏时调试动作声明与协议响应）。

### 2.6 记忆卡

管理某个 NPC 的记忆条目（`store/{id}_memory.json` 的界面）：

- 新增条目：填内容 / 重要性 0–9 / 分类；控制台手工新增的条目不写 `origin` 键。
- 条目可改字段：`content` / `importance` / `category`；可删除单条。
- `origin`（`seed` / `player` / `imported`）只读展示，不能在控制台修改。
- 直接手改 JSON 也可以（见 [创作者指南 · 记忆卡](creator-guide.md#记忆卡怎么写)）。

### 2.7 聊天记录

查看 `/api/talk` 持久化的聊天记录（`store/{id}_chat.jsonl`）：分页每页 200 条、加载更早；支持删除当前记录、
**归档**当前聊天与滚动摘要（`POST /api/npcs/{npc_id}/chat/archive`）—— 归档可在下方列表查看、恢复或删除。
归档只针对主对话（`channel=main`）；试对话的记录不归档。

### 2.8 试对话

独立的调试对话窗口（`channel=play`，历史存 `store/{id}_play_chat.jsonl`，与主「聊天记录」互不混用）。
真实调用流式对话并展示 SSE 帧序列（含动作执行记录），用于不启动游戏直接调角色卡 / 动作。

### 2.9 角色卡

- 列表 / 新建 / 打开已有卡 / 删除；编辑区是**原始 JSON 文本**（`Ctrl+S` 保存），保存走 `PUT /api/personas/{npc_id}`（整份覆盖写）。
- 字段帮助表来自 `/api/state` 的 `persona_field_help`（单一来源 `console_api.PERSONA_FIELD_HELP`，与
  [创作者指南 · 字段一览](creator-guide.md#字段一览) 保持同步）。
- 元字段（`schema_version` / `author` / `license` / `rating` / `tags` / `requires`）有**只读展示面板**，随 JSON 编辑刷新；
  不提供写入控件，保存仍走整个 JSON 文本，元字段原样保存。
- 删除卡只删 `personas/{id}.json`，**记忆卡与聊天记录保留**（重建同名角色卡可接着用）；以 `_` 开头的模板/说明文件不允许删。

## 3. 控制台端点（调试面，不属于 mod 契约）

以下端点只供控制台使用（前缀 `/api`），与 [协议规范](spec/protocol.md) 的 mod 契约分开，不属于对外协议：

| 资源 | 端点 |
|---|---|
| 能力清单 | `GET /api/capabilities` |
| 模型设置 | `GET /api/llm`、`PUT /api/llm`、`DELETE /api/llm`、`POST /api/llm/models`、`GET /api/llm/catalog`、`POST /api/llm/catalog/refresh` |
| 角色卡 | `GET /api/personas`、`GET /api/personas/{npc_id}`、`PUT /api/personas/{npc_id}`、`DELETE /api/personas/{npc_id}` |
| 关系网与头像 | `GET /api/relationships`、`POST /api/npcs/{npc_id}/avatar`、`DELETE /api/npcs/{npc_id}/avatar` |
| 记忆 | `GET/POST /api/npcs/{npc_id}/memory`、`PUT/DELETE /api/npcs/{npc_id}/memory/{entry_id}` |
| 聊天记录 | `GET/DELETE /api/npcs/{npc_id}/chat`、`POST /api/npcs/{npc_id}/chat/archive`、`GET /api/npcs/{npc_id}/chat/archives`、`GET /api/npcs/{npc_id}/chat/archives/{archive_id}`、`POST /api/npcs/{npc_id}/chat/archives/{archive_id}/restore`、`DELETE /api/npcs/{npc_id}/chat/archives/{archive_id}` |
| 非契约游戏面辅助 | `POST /api/tts`、`POST /api/usage/reset`、`GET /api/state`、`GET /api/npcs`、`GET /api/events` |

错误口径：控制台端点找不到资源（如缺角色卡）→ 404，请求体非法 → 400；游戏面端点缺角色卡 → 400（见 [设计说明 · 已知差异](design-notes.md#6-已知差异)）。

## 4. 日志与调试

- 服务日志是结构化日志（structlog），含 `capabilities_declared`、`pending_action_expired`、`action_result_unmatched`、
  `events_recorded`、`anthropic_cache_rejected` 等事件；key 在日志与报错中一律脱敏。
- 每回合输出一条 `turn_trace`（字段说明见 [设计说明 · 回合 trace](design-notes.md#3-回合-trace)）；设 `NPC_TRACE_FILE` 可落 JSONL。
- 手测脚本见 [设计说明 · 测试与手测](design-notes.md#5-测试与手测)。
