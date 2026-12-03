# Responses 显式缓存 · 接口契约

来源：方舟《上下文缓存》《文本生成（Responses API）》《Response 生命周期》《response object》。标注 `[已核实]` 的句子来自官方正文或响应回显。

## 1. 端点与鉴权

```
POST https://ark.cn-beijing.volces.com/api/v3/responses
Authorization: Bearer $ARK_API_KEY
Content-Type: application/json
```

- 仅 Responses 提供本套显式缓存契约；Chat / Messages / Batch 不提供。`[已核实]`
- `model` 可传支持显式缓存的 Model ID 或推理接入点 ID（`ep-...`）。`[已核实]`
- 使用前需开通「推理（缓存）定价」，未开通会直接报错。`[已核实]`

## 2. 请求字段

| 字段 | 类型 | 说明 |
|---|---|---|
| `model` | string | 模型 ID 或 Endpoint ID |
| `input` | array | Responses 的输入项；每轮只放**本轮新增**内容，历史由 `previous_response_id` 带入 |
| `caching.type` | string | `enabled` / `disabled`，默认 `disabled`。每轮都必须显式设置 |
| `caching.prefix` | bool | 默认 `false`。`true` = 仅写前缀缓存，**不生成输出**，`output_tokens=0` |
| `store` | bool | 默认 `true`；`false` 时无法用 `previous_response_id` 续接 |
| `previous_response_id` | string | 紧邻上一轮（或 Prefix 预热）的响应 id |
| `expire_at` | int | UTC Unix 秒；默认创建 +259200（3 天），上限 +604800（7 天） |
| `stream` | bool | Prefix 创建请求禁止 `stream=true` |
| `thinking` | object | 各轮必须与首轮一致，否则不命中 |
| `tools` | array | 只在首轮定义；后续轮重复设置会冲突 |
| `text.format` | object | 前置轮使用 `json_schema` 会与缓存冲突，改用 `json_object` |

### 明确冲突（会报错或不生效）`[已核实]`

- `caching.type=enabled` + `instructions`
- 前置轮 `json_schema` 结构化输出
- 后续轮重复设置 `tools`
- Prefix 创建时 `stream=true`
- `caching.prefix=true` 且固定前缀 < 256 tokens
- `expire_at` ≤ 创建时刻，或 > 创建时刻 + 604800
- 未开通缓存定价

### 实现层约束（官方页未载，按 CLI/服务端报错对待）

- `caching.prefix` 与 `max_output_tokens` 同用会被拒绝：
  `caching.prefix is not supported when max_output_tokens is set`。预热请求不要带输出上限。

## 3. 响应字段

```json
{
  "id": "resp_...",
  "object": "response",
  "status": "completed",
  "usage": {
    "input_tokens": 4210,
    "input_tokens_details": { "cached_tokens": 3840 },
    "output_tokens": 156
  },
  "caching": { "type": "enabled", "prefix": false },
  "store": true,
  "expire_at": 1764200000,
  "previous_response_id": "resp_..."
}
```

- **命中唯一判据**：`usage.input_tokens_details.cached_tokens > 0`。`[已核实]`
- `caching` 回显只表示"本轮配置生效"，不是命中证明。`[已核实]`
- `status=completed` 与 `status=incomplete`（长度截断）都会写入缓存；`failed` 不写。`[已核实]`
- 未回显的字段保持未知，不要为补字段再发一次推理。

## 4. 两种模式的时序

### Session：一条链向下串

```
R1  input=[U1]                     caching=enabled  store=true        → id=A   cached=0
R2  input=[U2]  prev=A             caching=enabled  store=true        → id=B   cached>0
R3  input=[U3]  prev=B             caching=enabled  store=true        → id=C   cached>0
         ↑ 每轮只放新输入，历史由链带入；轮间约 100ms
```

- 首轮没有可复用内容，`cached_tokens` 通常为 0，这是正常的。
- 任一前置轮未写入（失败、被删、过期），后续无法补写该轮，只能从仍有效的响应重建链。`[已核实]`

### Prefix：先预热，再多方引用

```
P0  input=[固定前缀 ≥256 tokens]  caching={enabled, prefix:true}  stream=false
    → id=P   output_tokens=0   （只写缓存，没有回答）

S1  input=[Q1]  prev=P  caching=enabled → cached>0
S2  input=[Q2]  prev=P  caching=enabled → cached>0
S3  input=[Q3]  prev=P  caching=enabled → cached>0
         ↑ 多个会话共享同一个 P；固定前缀不随轮次更新
```

- 预热请求"创建成功"不代表后续自动命中；必须实际传对 `previous_response_id`。`[已核实]`
- 固定前缀不足 256 tokens 时创建失败。`[已核实]`

## 5. 客户端写法

### 原生 HTTP（无 SDK 依赖）

```bash
curl https://ark.cn-beijing.volces.com/api/v3/responses \
  -H "Authorization: Bearer $ARK_API_KEY" \
  -H "Content-Type: application/json" \
  -d '{
    "model": "deepseek-v4-1-flash-261017",
    "input": [{"role": "user", "content": "继续"}],
    "caching": {"type": "enabled"},
    "store": true,
    "previous_response_id": "resp_xxx"
  }'
```

### Python `openai` 客户端

`caching` 是方舟扩展字段，须通过 `extra_body` 透传；线上 JSON 仍是顶层 `caching`。

```python
from openai import OpenAI

client = OpenAI(
    base_url="https://ark.cn-beijing.volces.com/api/v3",
    api_key=os.environ["ARK_API_KEY"],
)

resp = client.responses.create(
    model="deepseek-v4-1-flash-261017",
    input=[{"role": "user", "content": "继续"}],
    extra_body={"caching": {"type": "enabled"}},
    previous_response_id=prev_id,
)
cached = resp.usage.input_tokens_details.cached_tokens
```

不需要额外 `store=True`：服务端默认 `true`；要显式表达时同样放进 `extra_body`。

### arkcli

```bash
RID=$(arkcli +chat "第一轮" --model <id> --caching enabled --store --format json | jq -r .id)
arkcli +chat "第二轮" --model <id> --caching enabled --store --previous-response-id "$RID"

# 预热前缀（注意：不能同时给 --max-output-tokens）
arkcli +chat "固定前缀" --model <id> --caching enabled --cache-prefix --store
```

## 6. 错误分支

| 症状 / 报错 | 判定 | 修复 |
|---|---|---|
| `unsupported caching.type "X"` | 取值非法 | 只能用 `enabled` / `disabled` |
| Prefix 创建报流式相关错误 | `stream=true` | 改非流式预热 |
| 前缀过短 | <256 tokens | 补足固定前缀或改用 Session |
| `expire_at` 越界 | ≤创建时刻或 >+7 天 | 重算 UTC 秒 |
| 未开通推理（缓存）定价 | 账号未开通 | 开通后重试 |
| `previous_response_id` 不存在 | 未 `store`、已删或过期 | 重建链，不要去掉该字段后宣称续接成功 |
| 请求 200 但 `cached_tokens=0` | 未命中 | 按 SKILL.md 排障分流 1–7 查 |
| 400 字段冲突 | `instructions` / 重复 `tools` / `json_schema` | 按上表拆分 |

错误以响应 `error.code` 与 `error.message` 为准；不要用通用 HTTP 名称替代产品错误码。
