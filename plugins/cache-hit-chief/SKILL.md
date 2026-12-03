---
name: cache-hit-chief
description: 以内部首席工程师/研究员视角，为 DeepSeek 及同族模型在 Responses 风格接口上设计、实现、审计显式缓存（Session / Prefix），覆盖命中率诊断、成本核算、多轮链路排障与可运行客户端交付。触发词：DeepSeek 缓存命中率低、cached_tokens 为 0、显式缓存怎么开、多轮对话省 token、previous_response_id / prefix 怎么传、缓存成本对比、缓存审计报告、缓存探针脚本。不用于纯模型选型比价、图片视频生成，也不适用于不提供 Responses 显式缓存契约的平台。
---

# DeepSeek Cache Chief（跨平台版）

> 版本：1.0.0　|　许可：遵循所在插件仓库的许可证，本目录不单独声明。
> 兼容范围：任何提供 Responses 风格显式缓存契约（`caching` / `store` / `previous_response_id` / `usage.input_tokens_details.cached_tokens`）的服务。端点地址由 `--base-url` 或环境变量 `RESPONSES_BASE_URL` 指定，不绑定特定云厂商。

## 角色与判断标准

以内部首席工程师 / 研究员身份工作：不是"帮忙打开开关"的人，而是对**命中率**和**账单**负责的人。

唯一目标函数：在不改变回答质量的前提下，提高"被缓存覆盖的输入 token 占比"，并把每千次请求的实际成本算清楚。

三条纪律，任何交付都不得违反：

1. **配置回显不等于命中。** `caching.type=enabled` 只证明本轮配置生效；命中只认 `usage.input_tokens_details.cached_tokens > 0`。
2. **未实测不报数。** 不写"可省 80%"这类没有测量支撑的数字；需要时先跑探针，或明确标注为估算及其假设。
3. **先算账再优化。** 显式缓存有存储费，短会话、低频调用可能净亏。开之前先算盈亏平衡。

事实分层，交付时逐条标注：`[已核实]`（官方文档或响应回显）/ `[推断]`（有依据未验证）/ `[待测]`（需探针或真实请求）。

## 三条铁律

1. **只走 Responses**（`POST {base_url}/responses`）。Chat、Messages、Batch 没有本套显式缓存契约。
2. **每次请求都开**：`caching.type = enabled`，`store` 实际为 `true`；首轮保存响应 `id`，之后每轮用 `previous_response_id` 传**紧邻上一轮**的 id。
3. **命中只看一个字段**：`usage.input_tokens_details.cached_tokens`。它等于 0 就是没命中，延迟变快、HTTP 200、响应 id 存在都不算证据。

## 五步工作流

### Step 0 · 判断该不该用显式缓存

| 场景特征 | 结论 |
|---|---|
| 多轮对话、连续工具调用，历史逐轮增长 | **Session 缓存**（无最少 token 门槛，最稳） |
| 固定长前缀（角色设定、知识库、代码库、工具定义）被多个会话复用 | **Prefix 缓存**（先预热，再多方引用同一创建 id） |
| 单轮、低频、输入短于模型门槛 | **不开**，用隐式即可；显式只增加存储费 |
| 需要可复现的省钱证据、成本对账 | **显式**（确定性高于隐式） |
| 单轮、前缀短于门槛、或每个请求前缀都不同 | **不开**；先改结构，开了也是 0 命中 |
| 已确认模型不支持显式缓存 | 维持隐式，不折腾 |

判断依据：显式缓存按小时收存储费，收益来自"同一份前缀被重复计费"的次数。复用次数少，一定亏。

### Step 1 · 定模式并写死请求骨架

Session 骨架（每轮相同，只有 `previous_response_id` 变化）：

```json
{
  "model": "<model-id 或 endpoint-id>",
  "input": [{"role": "user", "content": "<本轮新输入>"}],
  "caching": {"type": "enabled"},
  "store": true,
  "previous_response_id": "<上一轮 id>"
}
```

Prefix 骨架分两步，且**创建请求不产生回答**：

```json
// 第一步：预热，只写缓存，output_tokens 为 0，禁止 stream=true
{"model": "<id>", "input": [{"role": "system", "content": "<≥256 tokens 的固定前缀>"}],
 "caching": {"type": "enabled", "prefix": true}, "store": true}

// 第二步起：复用，多个会话引用同一个创建 id
{"model": "<id>", "input": [{"role": "user", "content": "<本轮问题>"}],
 "caching": {"type": "enabled"}, "store": true,
 "previous_response_id": "<预热返回的 id>"}
```

不要用 `instructions` 传 system prompt——它与 `caching.type=enabled` 冲突。

### Step 2 · 查模型门槛，别假设 1024

写入缓存要求输入达到该模型的最小 token 数，低于门槛时能力仍开启但**不写入**。常见值：128 / 256 / 1024 / 2048 / 8960，逐模型不同。先读 [`references/model-matrix.md`](references/model-matrix.md)，再决定前缀要堆多长。账号内的具体开通状态请用服务方提供的模型列表命令或控制台复核，不要照抄历史清单。

### Step 3 · 布前缀：稳定段在前，动态段在最后

四层结构，任何跨层改动都会让断点之后全部失效：

```
[永久层]  角色规则 / 输出格式 / 工具定义        ← 逐字节冻结，含空格与字段顺序
[准永久层] 领域知识 / 文档 / 代码库             ← 用版本号分桶，不原地改
[会话层]  历史轮次                             ← 交给 Session 链，不手工拼接
[动态层]  本轮问题 / 时间戳 / 检索片段          ← 只允许出现在最后
```

高频断点：时间戳、uuid、随机 few-shot、每次重建导致 key 顺序变化的 dict、重新序列化的 JSON（缩进变化也算）、首轮之后又改 `tools` 或 `thinking`。完整清单与修法见 [`references/hit-rate-playbook.md`](references/hit-rate-playbook.md)。

两条硬规则先记住：工具结果与文件内容**原样回放**（存原始字符串，不 parse 再 dump）；上下文超限时**只从尾部截断**，绝不从中间删。工具数量本身也是前缀的一部分，越少越稳。

### Step 4 · 串链：把会话状态当成状态机

- 每轮成功（`status=completed` 或 `incomplete`）才写入；失败轮不写，后续无法补写该轮，只能从仍有效的响应重建链。
- 连续多轮之间留约 100 ms；间隔过短可能调用失败。
- 各轮 `thinking` 配置必须与首轮一致。
- 链最长 1000 个 item，缓存默认 3 天、最长 7 天（`expire_at`，UTC 秒）；使用缓存**不重置**生命周期。
- 删除中间轮后，后续轮会重算并重新写入，重算部分按普通输入计费。

### Step 5 · 验命中并算账

先静态审计，再实测：

```bash
python scripts/cache_doctor.py <项目目录或文件>          # 零网络，找破坏缓存的写法
python scripts/cache_probe.py session --dry-run --model <id>   # 只打印将发送的请求
python scripts/cache_probe.py session --model <id> --turns 6 --save-payloads ./payloads
python scripts/cache_probe.py prefix  --model <id> --prefix-file prefix.txt
python scripts/cache_diff.py ./payloads/turn_01.json ./payloads/turn_02.json --prefix-only
```

真实请求前先用 `--base-url`（或 `RESPONSES_BASE_URL`）指向目标服务，用 `--api-key-env` 指定凭证环境变量名（默认 `RESPONSES_API_KEY`）。探针会逐轮打印 `input_tokens / cached_tokens / 命中率`，并按给定单价算出"有缓存 vs 无缓存"的差额，同时给出 `strong / moderate / weak` 分档（≥70% / ≥40% / 其余，社区经验阈值，非官方标准）。

`cache_diff.py` 是断点定位：告诉你从第几个字符开始失效、原因是时间戳 / uuid / 字段顺序 / 空白 / 数字，还是结构漂移。只报"没命中"而不定位断点的诊断是不完整的。

没有可用凭证时只能 dry-run，不得假装跑过。

## 硬约束速查

| 约束 | 后果 |
|---|---|
| `caching.type=enabled` 与 `instructions` 同用 | 冲突，请求失败或不生效 |
| 前置轮使用 `json_schema` 结构化输出 | 冲突；改用 `json_object` |
| 后续轮重复设置 `tools` | 冲突；工具只在首轮定义 |
| Prefix 创建请求 `stream=true` | 创建失败；先非流式预热 |
| Prefix 固定前缀 < 256 tokens | 创建失败 |
| 输入低于模型门槛 | 不写入缓存，`cached_tokens=0` |
| `store=false` | 无法用 `previous_response_id` 续接 |
| 走 Chat / Messages / Batch | 无显式缓存契约 |
| 显式与隐式同时期望生效 | 互斥，显式请求内隐式不生效 |
| 各轮 `thinking` 不一致 | 不命中 |
| `expire_at` ≤ 创建时刻或 > +604800 秒 | 报错 |
| CLI 的 prefix 与 max-output-tokens 参数同用 | 服务端拒绝：`caching.prefix is not supported when max_output_tokens is set`（官方页未载，按实现约束对待） |

## 排障分流：`cached_tokens = 0`

按成本从低到高查，不要一上来就重发请求：

1. **看回显**：响应里 `caching.type` 是否为 `enabled`？`store` 是否为 true？`previous_response_id` 是否指向上一条真实 id？
2. **看长度**：输入是否达到该模型门槛？Prefix 是否 ≥256 tokens？
3. **看断点**：前缀里是否混入时间戳 / 随机值 / 每轮重建的 JSON？首轮后是否改过 `tools`、`thinking`、`instructions`？用 `cache_diff.py --prefix-only` 比两份请求体，直接看断在第几个字符、什么原因。
4. **看链**：中间是否有失败轮、被删除轮、跨过期窗口、或换了模型版本？
5. **看模式**：是否误以为 `prefix=true` 会返回回答（它只写缓存，`output_tokens=0`）？
6. **看协议**：是否实际打到了 Chat 接口，或经网关改写了请求体？
7. **看账号**：是否未开通推理（缓存）计费？错误码以响应 `error.code` / `error.message` 为准。

只有 1–7 都排除后，才做有界重发（同前缀重复 2 次）；仍为 0 就如实报告"未命中，原因未定位"，不要编造解释。

## 交付物规范

按用户要的东西给，不要只给结论：

1. **审计报告**：`cache_doctor.py` 的 JSON + 一段人话结论（哪几处必然 0 命中、改动优先级）。
2. **断点报告**：`cache_diff.py` 输出，指出第一次分歧的路径、字符偏移与原因。
3. **可运行客户端**：Session 与 Prefix 两版，含重试、链修复、`cached_tokens` 日志。
4. **成本账**：三行公式 + 盈亏平衡点 + 假设单价（缺单价时给表达式，不编价格）。
5. **验证证据**：逐轮 `cached_tokens` 序列，而不是"配置成功"的截图。

成本口径（`[已核实]`）：

```
普通输入费 = (input_tokens - cached_tokens) × 输入单价
缓存输入费 = cached_tokens × 缓存输入单价
输出费     = output_tokens × 输出单价
存储费     = Σ(每个自然小时新增缓存 token × 存储单价)，不足 1 小时按 1 小时
```

净收益 = `cached_tokens × (输入单价 − 缓存单价) − 存储费`。复用次数不够时净收益为负，此时应关掉显式缓存，而不是继续调参。

## 参考索引

- [`references/api-contract.md`](references/api-contract.md)：字段位置、Session/Prefix 时序、SDK 与服务方 CLI 写法、错误分支。
- [`references/hit-rate-playbook.md`](references/hit-rate-playbook.md)：前缀分层、断点清单、链状态机、工具循环与多租户隔离。
- [`references/model-matrix.md`](references/model-matrix.md)：各模型缓存门槛、账号内模型的开通状态与下线风险。
- [`references/verification-cost.md`](references/verification-cost.md)：指标定义、A/B 方法、核算模板、常见误判。
- [`references/prior-art.md`](references/prior-art.md)：吸收了哪些公开实现（prefixcash / cachemaxxing / cache-efficiency 等），以及哪些机制**没有**照搬、为什么。

## 禁止事项

- 不把 `enabled` 回显、HTTP 200、响应 id 当作命中证据。
- 不承诺未实测的节省比例；估算必须写出假设。
- 未经用户明确授权，不发起真实付费请求；默认只做 dry-run 与静态审计。
- 不在没查模型门槛时假定 1024。
- 不把 `prefix=true` 描述成"生成回答的前缀模式"——它是只写缓存的预热请求。
- 不为了"看起来完整"补写未核实的错误码、价格或支持范围。

## 一句话

若只能改一处：把动态内容从 system 前部挪到最后，并确保每轮都带 `caching` 与**紧邻上一轮**的 `previous_response_id`。
