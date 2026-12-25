# 控制台接口与日志（开发者参考）

## 控制台端点（调试面，不属于适配器契约）

以下端点只供控制台使用（前缀 `/api`），与 [协议规范](../spec/protocol.md) 的适配器契约分开，不属于对外协议：

| 资源 | 端点 |
|---|---|
| 能力清单 | `GET /api/capabilities` |
| 模型设置 | `GET /api/llm`、`PUT /api/llm`、`DELETE /api/llm`、`POST /api/llm/test`、`POST /api/llm/models`、`GET /api/llm/catalog`、`POST /api/llm/catalog/refresh` |
| 角色卡 | `GET /api/personas`、`GET /api/personas/{npc_id}`、`PUT /api/personas/{npc_id}`、`DELETE /api/personas/{npc_id}` |
| 关系网与头像 | `GET /api/relationships`（可选 `?game=<游戏名>` 按角色卡 `game` 字段筛选，`?game=__ungrouped__` 看未分组；不传返回全部）、`POST /api/npcs/{npc_id}/avatar`、`DELETE /api/npcs/{npc_id}/avatar` |
| 记忆 | `GET/POST /api/npcs/{npc_id}/memory`、`PUT/DELETE /api/npcs/{npc_id}/memory/{entry_id}` |
| 聊天记录 | `GET/DELETE /api/npcs/{npc_id}/chat`、`POST /api/npcs/{npc_id}/chat/archive`、`GET /api/npcs/{npc_id}/chat/archives`、`GET /api/npcs/{npc_id}/chat/archives/{archive_id}`、`POST /api/npcs/{npc_id}/chat/archives/{archive_id}/restore`、`DELETE /api/npcs/{npc_id}/chat/archives/{archive_id}` |
| 非契约游戏面辅助 | `POST /api/tts`、`POST /api/usage/reset`、`GET /api/state`、`GET /api/npcs`、`GET /api/events` |

错误口径：控制台端点找不到资源（如缺角色卡）→ 404，请求体非法 → 400；游戏面端点缺角色卡 → 400。

## 模型目录接口

| 接口 | 作用 |
|---|---|
| `GET /api/llm/catalog?q=&provider=&limit=` | 搜本地目录（返回 `models` + 精确匹配的 `match` + 目录状态），不联网不花钱 |
| `POST /api/llm/catalog/refresh` | 重新拉一次目录（联网），失败返回 `ok:false` 但不影响服务 |
| `GET /api/llm` | 状态里多 `vendors`（厂商直连下拉清单） |
| `POST /api/llm/test` | 用当前已保存的配置发一次最小对话请求；返回 `{ok, elapsed_ms, model, reply, error}`。失败也回 200 + `ok:false`，`error` 已脱敏截断（不含 key）；不写聊天记录和记忆，不走兜底回复；超时约 20 秒；产生的用量记入账本（`purpose="llm_test"`） |

> 与 `POST /api/llm/models` 的区别：那个是问**你的端点**有哪些模型（要 key，可能 404）；这个查**本地目录**里模型的底细（不要 key）。

## 日志与调试

- 服务日志是结构化日志（structlog），含 `capabilities_declared`、`pending_action_expired`、`action_result_unmatched`、
  `events_recorded`、`anthropic_cache_rejected` 等事件；key 在日志与报错中一律脱敏。
- 每回合输出一条 `turn_trace`（字段说明见 [设计说明 · 回合 trace](../design-notes.md#3-回合-trace)）；设 `NPC_TRACE_FILE` 可落 JSONL。
- 手测脚本见 [设计说明 · 测试与手测](../design-notes.md#5-测试与手测)。
