# 失控NPC v4

让 LLM 驱动的 NPC 拥有记忆、能对玩家行为做出反应。
给游戏 NPC 装上「大脑」的本地服务：一个 FastAPI 进程负责角色扮演、记忆与动作决策；游戏侧适配器只管报到、转发对话和执行动作。
模型不挑厂商，OpenAI 兼容接口即接即用（也支持 Claude 原生协议）。

## 它是什么

- **对话**：按角色卡（persona）生成台词，SSE 流式输出，逐字到端不卡首字。
- **记忆**：记忆卡 + 相关度检索，NPC 需要往事时自己 `recall`，记得玩家说过的事。
- **动作**：动作 = LLM 直接调用的工具。适配器报到声明能力清单（白名单），LLM 只能调用声明过的动作，
  由大脑同步转发给对应适配器执行，结果作为工具消息回到本轮上下文。
- **多适配器**：同一回合合并所有在线且给了执行接口的适配器的动作；单适配器用裸动作名，多适配器用 `adapter__action` 命名空间。
- **玩家行为库**：`to_npc` 互动推送给 NPC，`by_player` 一般行为由 AI 按可见性查询；按 `game / save_id` 隔离。
- **语音**：可选 TTS 输出通道（装 `edge-tts` 才有声，缺依赖自动降级不出帧）。
- **控制台**：零构建本地 Web 控制台（`/console/`），管理角色卡、记忆卡、聊天记录、关系网与模型配置。

## 快速开始

```bash
pip install -r requirements.txt

# 可选：中文分词（检索召回更准）与语音
pip install jieba edge-tts

# 配置 LLM 三件套（OpenAI 兼容端点，或 Claude 原生端点）
set AGENT_MODEL=your-model-name
set NPC_API_KEY=sk-...
set NPC_BASE_URL=https://your-endpoint/v1

uvicorn server:app --host 127.0.0.1 --port 8000
```

打开 <http://127.0.0.1:8000/> 即进入控制台（重定向到 `/console/`）。
模型与 key 也可以在控制台「模型」页配置；详细说明见 [使用指南](docs/user-guide.md) 与 [配置参考](docs/reference/config.md)。

```bash
pytest          # 运行测试
```

## 文档索引

### 规范（v1 草案）

- [协议规范（适配器 ↔ 大脑）](docs/spec/protocol.md) —— 版本策略、全部端点、SSE 帧、执行结果契约、`call_id`、多适配器命名、events 规则
- [卡片规范（角色卡 / 记忆卡 / 包标识）](docs/spec/cards.md) —— 字段契约、`npc_id` 口径、元字段、`origin`、种子分享包
- [词表与命名约定](docs/spec/vocab.md) —— 事件 `type`、`severity` 0–9、`game_time`、动作命名建议
- [机器可读规范（schema / 示例 / 端点快照）](spec/README.md) —— `spec/schemas/*.json`、`spec/examples/`、`spec/openapi.json`
- [兼容策略](docs/compat-policy.md) —— 旧写法与旧数据格式可直接删除、删本地数据前先备份、变更记入 CHANGELOG

### 指南

- [适配器作者指南](docs/adapter-guide.md) —— 报到、SSE、`execute_url`、事件上报（Sims 4 约定）与自测工具
- [创作者指南](docs/creator-guide.md) —— 角色卡写法（字段一览）与记忆卡写法
- [使用指南](docs/user-guide.md) —— 控制台各页、模型配置、模型档案卡

### 参考

- [配置参考（环境变量与关键开关）](docs/reference/config.md) —— 全量环境变量、思考档位映射、Prompt 缓存、开关行为
- [设计说明与后续](docs/design-notes.md) —— 设计取舍、上下文分层、trace、目录结构、测试与后续
- [变更记录](CHANGELOG.md)

## License

[MIT](LICENSE)
