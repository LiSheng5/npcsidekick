# spec/ —— v1 协议草案的机器可读规范

| 路径 | 是什么 | 怎么来 |
|---|---|---|
| `spec/openapi.json` | **端点清单 / 版本快照**（只列适配器面端点，不是请求响应契约） | `python scripts/export_openapi.py` 生成，**不手改**；重复生成逐字节一致 |
| `spec/schemas/*.json` | **请求 / 响应 / 帧 / 卡片的契约**（手写 JSON Schema，Draft 2020-12） | 手写；与代码对齐口径见下 |
| `spec/examples/<schema>.valid.json` | 每个 schema 至少一个合法示例 | 测试会校验它必须通过对应 schema |
| `spec/examples/<schema>.invalid.json` | 每个 schema 至少一个非法示例 | 测试会校验它必须被对应 schema 拒绝 |

> 为什么 `openapi.json` 只是空壳：本项目的端点全部是 `Request` + `http_util.json_body()`
> 手工校验，没有 Pydantic 模型，FastAPI 自动导出的 OpenAPI 没有任何 `requestBody`。
> 所以按 D1：`openapi.json` 只当端点清单与版本快照，真正的契约以手写的 `spec/schemas/*.json` 为准。

## 校验口径：精选用例矩阵上对齐，不宣称语义等价

测试（`tests/test_spec_schemas.py`）对 `capabilities.request` 与 `events.request` 跑一组
**精选用例**（每条规则至少一个正例 + 一个反例），要求 schema 的判定与服务端 HTTP 判定相同。
以下服务端规则 **JSON Schema 表达不了或有方言差异**，在此显式写明：

### 1. `detail` 的字节上限（`events.request`）

服务端约束是「`detail` 用 `ensure_ascii=False` 序列化成 UTF-8 后 ≤ 4096 字节」
（`events.py` 的 `_MAX_DETAIL_BYTES`）。JSON Schema 无法表达「序列化后的字节体积」——
schema 只约束 `detail` 是对象或 null。这是**服务端附加约束**，测试单独断言
（超限对象 schema 判合法、服务端回 400；中文按 3 字节/字计）。

### 2. `\w` 的 Unicode 口径（`type` / `npc_id` / `save_id` / `id`）

服务端正则用 Python `re` 且带 `re.UNICODE`（`^[\w.-]{1,64}$`），**中文 id / 中文事件 type 放行**。
JSON Schema 规范文本要求 ECMA-262 正则，其 `\w` 只认 ASCII —— 按规范文字严格实现的其他语言校验器
会把中文判成非法。本项目的校验器是 Python `jsonschema`（底层 Python `re`，Unicode 感知），
与服务端口径一致；schema 里的 `pattern` 也写了 `[\w.-]`，**以 Python 校验器结果为准**。
`paramSpec.type` 则用 `enum` 限定为精确小写的四选一（与服务端一致，不再大小写不敏感）。

### 3. 需要额外约定的服务端行为

- **运行时宽容、开发期严格**：大脑对适配器的小偏差尽量放行并把偏差写进响应 `warnings`
  （元素形如 `{code, path, message}`；schema：`capabilities.response` / `events.response` /
  `action_result.response`）。`scripts/adapter_selftest.py` 默认把非空 `warnings` 当失败（`--allow-warnings` 放行）。
- **未知键忽略 + 告警**：`/api/capabilities` 顶层 / `actions[]` / 参数级与 `/api/events` 顶层的未知键
  服务端忽略并在 `warnings` 告警 `unknown_key`；以 `x-` 开头的私有键静默忽略。schema **不用**
  `additionalProperties: false`，同步放行未知键；`desc` 别名仍用 `not: {"required": ["desc"]}` 拒绝。
- **可选字段 `null` 视为未提供**：`capabilities` 的 `execute_url` / `params` / `type` / `description` / `enum` /
  `minimum` / `maximum` / `optional` / `default` / `examples` / `minLength` / `maxLength` / `pattern` /
  `exclusiveMinimum` / `exclusiveMaximum`、`events` 各可选字段、`/api/talk` 各可选字段均按未提供处理；
  schema 对应字段写 `["<type>", "null"]`。必填字段为 `null`（如 `protocol_version: null`）与非 `null` 的错误类型仍 400。
- **`severity` 拒收 bool**：`events` 里 `severity: true` 服务端 400。schema 写
  `"type": ["integer", "null"]`；Python `jsonschema` 不把 bool 当整数，判定与服务端一致。
- **`witnesses` 去重**：服务端按首次出现去重（保序），schema 只约束元素是合法 NPC id
  （允许重复）；测试单独断言去重结果。
- **`label` 截断与宽容**：`label` 超过 8 字符服务端截断到 8 字符并告警 `label_truncated`（不再 400）；
  非字符串 / 空白 `label` 按缺省（不报错、不告警）。schema 只约束 `string | null`，不设 `maxLength`。
- **`pattern` 与长度/区间约束**：`minLength` / `maxLength` / `pattern` 只对 `string` 生效，
  `minimum` / `maximum` / `exclusiveMinimum` / `exclusiveMaximum` 只对 `integer` / `number` 生效；写在不适用的
  类型上忽略并告警 `bound_ignored`（schema 只按类型声明，不阻止组合）。`pattern` 必须可编译且不得含反向引用或
  嵌套量词（ReDoS 防护）、`minLength > maxLength` 时两者都忽略并告警，这些是**服务端附加约束**：
  schema 只约束 `pattern` 是字符串且 ≤ 200 字符、`minLength`/`maxLength` 是非负整数，测试单独断言。
- **`timeout_seconds`**：动作级可选正数（schema：`number`，`exclusiveMinimum: 0`，可为 `null`）；运行时取
  `min(timeout_seconds, NPC_EXECUTE_TIMEOUT)`，不进 LLM 工具定义。
- **旧字段 `mod` 已移除**：请求里出现旧 `mod` 字段一律 400（提示改用 `adapter`），不静默忽略；
  `capabilities.request` / `events.request` 的 schema 用 `not: {"required": ["mod"]}` 同步拒绝。
  报到请求另有可选 `game`（哪个游戏）：只接收、记录并在响应中回显，不参与任何路由或隔离逻辑。
  角色卡元字段 `requires` 只认 `adapter`（旧键 `mod` 已移除）；磁盘上已有的旧卡不受影响 ——
  角色卡读取对未知字段一律原样保留、不进提示词、不改写。
- **旧写法已移除**：动作级 / 参数级出现 `desc` 别名、参数值写成老字符串、`type` 大写或带空白、
  `execute_url` 写空串 / 空白串 / 非 `http(s)` URL，服务端一律 400；schema 用 `not required desc`、`enum`、
  `required` 与类型约束同步拒绝，精选用例矩阵逐条对齐。
- **`protocol_version` 必填且主版本须兼容**：schema 写 `required` 并用 `pattern` 限定当前只接受主版本 `1`；
  缺省 / `null` / 非字符串 / 解析不出 / 主版本不兼容均 400。
- **`execute.response.json` 的 `status` enum 保持小写**（`done` / `running` / `failed`）：大脑对大小写 / 空白
  宽容（按规范小写处理），但 `adapter_selftest` 对非规范小写判 warning，建议适配器直接写小写。

## 重新生成 openapi.json

```bash
python scripts/export_openapi.py
```

脚本自建 app（桩 LLM + 临时 `Paths`），不 import 模块级 `server.app`、不碰真实 `store/` / `avatars/`；
输出 `sort_keys=True` + 固定缩进，重复运行字节一致。
