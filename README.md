# 失控NPC v4

给游戏里的 NPC 装一个「大脑」：它能按角色设定说话，记得你说过的事，还能在游戏里做动作。
这是跑在你自己电脑上的服务，模型可以自选。

## 三步跑起来

先装好 Python，在项目文件夹里打开终端。

```bash
pip install -r requirements.txt
uvicorn server:app --host 127.0.0.1 --port 8000
```

然后用浏览器打开 <http://127.0.0.1:8000/>，进「模型」页：选厂商、填 key、点「连接并拉取模型」，选好模型后点「保存并应用」。

## 接下来看什么

- 控制台怎么用、出问题了怎么办：[使用指南](docs/user-guide.md)
- 改角色和记忆：[创作者指南](docs/creator-guide.md)
- 自己写代码接入一个游戏：[适配器指南](docs/adapter-guide.md)
- 让 AI 帮你接入游戏：把 [AGENTS.md](AGENTS.md) 发给它，并让它能访问整个项目文件夹

## 功能

- **对话**：按角色卡生成台词，逐字显示。
- **记忆**：NPC 需要时会自己回想以前的事。
- **动作**：只能做游戏适配器声明过的动作，可以同时接多个适配器。
- **玩家行为**：NPC 能知道你对它做了什么。
- **语音**（可选）：`pip install edge-tts` 后有声音。

运行测试用 `pytest`。想让记忆检索更准，可以装 `jieba`。

## 全部文档

### 规范（v1 草案）

- [协议规范（适配器 ↔ 大脑）](docs/spec/protocol.md) —— 版本策略、全部端点、SSE 帧、执行结果契约、`call_id`、多适配器命名、events 规则
- [卡片规范（角色卡 / 记忆卡 / 包标识）](docs/spec/cards.md) —— 字段契约、`npc_id` 口径、元字段、`origin`、种子分享包
- [词表与命名约定](docs/spec/vocab.md) —— 事件 `type`、`severity` 0–9、`game_time`、动作命名建议
- [机器可读规范（schema / 示例 / 端点快照）](spec/README.md) —— `spec/schemas/*.json`、`spec/examples/`、`spec/openapi.json`
- [兼容策略](docs/compat-policy.md) —— 旧写法与旧数据格式可直接删除、删本地数据前先备份、变更记入 CHANGELOG

### 指南

- [适配器作者指南](docs/adapter-guide.md) —— 报到、SSE、`execute_url`、事件上报（Sims 4 约定）与自测工具
- [创作者指南](docs/creator-guide.md) —— 角色卡写法（字段一览）与记忆卡写法
- [使用指南](docs/user-guide.md) —— 启动、模型配置、控制台各页、常见问题

### 参考

- [控制台接口与日志](docs/reference/console-api.md)
- [配置参考（环境变量与关键开关）](docs/reference/config.md) —— 全量环境变量、思考档位映射、Prompt 缓存、开关行为
- [设计说明与后续](docs/design-notes.md) —— 设计取舍、上下文分层、trace、目录结构、测试与后续
- [变更记录](CHANGELOG.md)

## License

[MIT](LICENSE)
