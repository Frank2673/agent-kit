# 设计溯源：吸收了哪些现成方案

记录本技能借鉴的公开实现，以及**哪些没有照搬**。目的有两个：便于复核依据，避免把别的平台机制误当成方舟契约。

## 1. 已吸收

| 来源 | 类型 | 吸收的设计 | 落在本技能的哪里 |
|---|---|---|---|
| **prefixcash**（GitHub） | 库 + CLI | ①「前缀断裂点检测」：定位连续两次调用从哪个字节分叉；② 断点原因归类（时间戳、UUID、重排、占位符、高熵片段）；③ `shared prefix but no hit` 检查（TTL / 路由）；④ 批量排序用自然流量预热；⑤ 明确反对 24/7 keep-alive | `scripts/cache_diff.py`；`hit-rate-playbook.md` §3.1、§6.1 |
| **cachemaxxing**（PyPI） | 库 | ① `diff` 输出「diverges at path char N (原因)」的可读格式；② `--min-hit-rate` 让 CI 在缓存退化时失败；③ 零运行时依赖 | `cache_diff.py` 输出结构；`cache_probe.py --min-hit-rate`（退出码 4） |
| **cache-efficiency**（Agent Monitor skill） | Skill | ① 区分命中率与复用率；② 70% / 40% 的健康分档；③ 「一次性会话很难收回写入成本」 | `cache_probe.py` 的 `health()`；`verification-cost.md` §1 |
| **cache-inspector**（claude-code-kit） | Skill | ① 开篇写清 When to Use / When NOT；② 报告必须来自真实数字，不编造；③ 破坏性操作先确认 | `SKILL.md` Step 0 决策表、禁止事项 |
| **prompt-cache-optimization**（lab-skills） | Skill | ① 显式标注适用版本范围，避免跨版本套用；② 把「截断/压缩策略」当作独立决策；③ 长上下文收益更大（150k 时 TTFT 降 67%，1k 时仅 7%） | 文档的 `[待核]` 标注习惯；`hit-rate-playbook.md` §3.1 |
| **DeepSeek prefix cache 实战指南** | 文章 | ① 工具结果原样回放，绝不 parse 后重新序列化；② 只从尾部截断；③ 文件上下文只加载一次，不带 mtime / git hash / size；④ 文件 dirty 后重载一次 | `hit-rate-playbook.md` §3.1（本技能最重要的一条补强） |
| **dshbase / Pi harness 实测** | 基准文章 | 工具集最小化（Pi 默认 4 个工具、append-only 会话，命中率 99.93%）；每个工具 schema 都永久占据前缀 | `hit-rate-playbook.md` §2「工具集最小化」 |
| **prompt-cache-warmer** | 库 | 预热的使用边界：短前缀、持续高流量、每租户独立前缀、多区域，都不该预热 | `hit-rate-playbook.md` §6.1 |
| **Claude Code 源码研究** | 文档 | 前缀匹配是字节级的，连 `cache_control` 标记变化都会断 | 只取思想，强化 §3 的「逐字节冻结」 |

## 2. 明确没有照搬

| 机制 | 为什么不用 |
|---|---|
| Anthropic 的 `cache_control` 断点、5 分钟 / 1 小时 TTL、写入 1.25× 计价 | 方舟 Responses 没有这些字段与分层；写进契约会误导 |
| OpenAI 的 `prompt_cache_key` 路由亲和 | 方舟的隐式缓存有同名能力，但显式缓存（Session / Prefix）不靠它命中；混用会让人以为调它就能提高显式命中 |
| 语义缓存（Go 写的 prompt-cache proxy 等） | 那是「相同/相似问题直接返回旧答案」的响应级缓存，与 KV 前缀复用是两件事；混在一起会掩盖回答质量问题 |
| 24/7 keep-alive 预热 | 方舟显式缓存按存储小时计费，持续 ping 只增加成本；除非有明确的空闲间隔，否则不做 |
| 各平台的 `prompt_cache_hit_tokens` 字段 | 方舟 Responses 用 `usage.input_tokens_details.cached_tokens`，字段不能互换 |

## 3. 一条判断

这些方案里，真正稀缺的不是「指标计算」，而是**断点定位**：大多数工具能告诉你命中率是 43%，但说不出「第 27 个字符开始，因为这里塞了时间」。所以本技能把 `cache_diff.py` 做成独立脚本，而不是塞进 probe 里当一个小功能。
