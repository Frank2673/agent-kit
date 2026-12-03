# 设计溯源与取舍

本插件不是原创方法论，而是把公开设计整合成可落地的 Agent Skill。下面逐来源说明**吸收了什么**、**明确不照搬什么**。URL 为来源仓库主页或论文页。

## 总览

| 来源 | 吸收 | 不照搬 |
|---|---|---|
| `refrain2333/skills-study` · context-compression | 目标函数、三种生产方法、触发场景、相邻技能边界 | 不把不透明压缩当默认方案 |
| `AxeCode/oh-my-pi-notes` 第 12 章 | 按 token 护尾、配对边界、先剪枝后摘要、cache-aware | 不绑定特定 CLI 的实现细节 |
| `refrain2333/skills-study` · context-optimization | 预算分配、70/80/90 阈值、选择性观察屏蔽 | 不做 system prompt 重写 |
| `522blackcat/agent-framework-insights` · Hermes | tail_token_budget 公式、lean 模式、纯规则预剪枝、摘要承担连续性 | 不照搬 Hermes 的整体架构 |
| `zttt197/ai-agent-book` | 六种策略的相对优劣、量化 benchmark | 不把单次数字当定论 |
| LongLLMLingua | 问题感知相关性、文档重排、动态压缩比、子序列恢复思路 | **不依赖本地小模型 / GPU** |

---

## 1. refrain2333/skills-study — context-compression

URL：https://github.com/refrain2333/skills-study

### 吸收

- **优化目标**：每项任务的 token 总量，包含因压缩丢信息而重新检索的成本。只看压缩率是错的；99% 压缩但迫使用户重复追问，总成本可能更高。这是本插件第 0 节的核心原则。
- **三种生产方法**：
  1. **锚定式迭代摘要**——结构化持久摘要，含目标 / 文件修改 / 决策 / 后续步骤；只摘要新近截去的内容再合并，**不要从头重写**；固定章节强制填写，起检查清单作用。→ 本插件策略 B 与章节模板。
  2. **不透明压缩**——99%+ 压缩率但不可读，仅用于再检索便宜的短会话。→ 本插件策略 C，并明文禁止在调试 / 产物追踪场景使用。
  3. **重新生成完整摘要**——可读性重要且有明确阶段边界时。→ 本插件策略 D。
- **触发场景**：超窗口、大代码库、调试 agent 忘记改过哪些文件、交接摘要。→ SKILL.md 第 1 节。
- **相邻工作归属**：token 效率 / 前缀缓存 → `context-optimization`；长上下文失效诊断 → `context-degradation`；长期语义记忆 → `memory-systems`。→ SKILL.md 第 2 节明确列出。

### 不照搬

- 不把不透明压缩作为通用默认方案；只有在「再检索便宜」成立时才允许。
- 不把「压缩」当成上下文质量问题的解决方案——这是 `context-degradation` 的职责。

---

## 2. AxeCode/oh-my-pi-notes — 第 12 章

URL：https://github.com/AxeCode/oh-my-pi-notes

### 吸收

- **按 token 而非消息数保护尾部**：一条长消息可能独占尾部预算，把重要的短消息挤出。→ 策略 A 与切分规则。
- **切分边界对齐 turn start 与 tool call/result 配对**：绝不切在 assistant toolCall 和 toolResult 之间，宁可多保留一段。→ `compression-playbook.md` 第 4 节；`compress_audit.py` 的配对检查。
- **工具结果先剪枝再摘要**：默认保护最近 40000 token 工具输出；批量剪枝至少省 20000 token 才动手；保护 skill 读取等关键结果。→ 第 3 节。
- **占位符约定**：无信息量结果 → `[Uneventful result elided]`；被新读取覆盖 → `[Superseded by a newer read of this file]`。→ 第 3.2 节。
- **cache-aware**：改写很老但仍在 warm prefix 的结果，可能为省 input token 付出更高 cache-write 代价；优先改便宜的尾部。→ 第 3.3 节。
- **按 token 价值排序，不按纯大小排序**：2K 的计划可能比 20K 的旧日志更值得留。→ 第 3.4 节。
- **保护清单**：skill body / plan-goal / 工具调用配对 / 最近编辑结果。→ 第 3.1 节。

### 不照搬

- 不绑定原笔记里特定 CLI 的实现结构与命令名；本插件把它表达为通用规则 + 两个标准库脚本。
- 40000 / 20000 是默认阈值，不是硬约束；按实际窗口和 cache 状态调整。

---

## 3. refrain2333/skills-study — context-optimization

URL：https://github.com/refrain2333/skills-study

### 吸收

- **token 预算分配**：system 500–2000、每个工具 100–500、检索文档通常最大、工具输出可能主导总用量。→ `context_budget.py` 的可选组件参数。
- **阈值**：警告 70%、压缩触发 80%、激进压缩 90%。→ `context_budget.py` 与 SKILL.md 第 3 节。
- **选择性观察屏蔽**：保留核心观察、最近一回合、可能再被引用的内容。→ 工具结果剪枝规则。

### 不照搬

- 本插件不改 system prompt，也不做前缀缓存优化——那是 `context-optimization` 的职责，这里只引用其预算数字。

---

## 4. 522blackcat/agent-framework-insights — Hermes 分析

URL：https://github.com/522blackcat/agent-framework-insights

### 吸收

- **tail_token_budget**：按窗口的 2.5% 取值，clamp 到 `[10000, 25000]`。1M 窗口的 lean 模式约 25K，而不是传统的 100–145K。→ `context_budget.py --mode lean` 与 `--mode classic` 的对照。
- **摘要承担连续性**：逐字用户消息、约束章节、恢复指针由摘要负责；尾部只是小窗口，不是囤积仓。→ 章节模板与 SKILL.md 第 5 节。
- **压缩前先做不调 LLM 的纯规则预剪枝**。→ 策略 A 作为所有压缩的第一步。

### 不照搬

- 不照搬 Hermes 的 agent 架构、调度器与工具链；只取其上下文预算思路。
- classic 模式的 `[40000, 145000]` 是本插件为对照「传统宽尾部」而设的近似值，不是 Hermes 的原始参数。

---

## 5. zttt197/ai-agent-book — 量化 benchmark

URL：https://github.com/zttt197/ai-agent-book

### 吸收

六种策略对比的相对顺序：

| 策略 | token 量（报告值） | 说明 |
|---|---|---|
| context-aware summary | 40,157 | 最省 token |
| 非上下文感知的逐个摘要 | 276,608 | 明显更差 |
| context-aware with citations | 222,992 | 反而低效，且 3 次 overflow |
| windowed | 最快 | 字符压缩率约 100%，几乎没真压缩 |

结论落地：

- 优先 context-aware summary：只摘要与当前任务相关的部分，留恢复指针而不是全文塞进摘要。
- 不堆砌逐句引用：with-citations 变体在 benchmark 里反而更贵，引用只给恢复指针。
- **单次数字有波动，相对顺序才是结论**——本插件只引用量级与排序，不承诺复现具体数值。

### 不照搬

- 不把 benchmark 的绝对数字写进脚本当硬性阈值。
- 不照搬其实验框架与评测集。

---

## 6. LongLLMLingua

URL：https://arxiv.org/abs/2310.06839

### 吸收（只取思路）

- **question-aware 粗粒度相关性**：用 `p(question|document)` 判断文档与问题的相关性，作为压缩预算分配依据。
- **细粒度 token 对比困惑度**：比较「有 / 无问题作为上下文」时 token 的困惑度差异，判断 token 重要性。
- **文档重排**：把最相关的文档放到开头（或结尾），治 lost-in-the-middle。
- **动态压缩比**：问题 0% 压缩、高相关轻压、低相关重压。
- **子序列恢复**：生成后把残损实体还原为原文全称，例如 `Wilhelmgen` → `Wilhelm Conrad Röntgen`。本插件用 `compress_audit.py` 的原样实体检查近似实现这个约束。

### 明确不照搬

- **LongLLMLingua 依赖本地小语言模型与 GPU 来计算困惑度**；本插件是零依赖 Python 标准库脚本，不具备也不引入该运行时。
- 因此上述五点在本插件中是**可选思路借鉴**，不是实现依赖：由使用方自行判断文档相关性，脚本不做困惑度计算。
- 不复现其神经压缩器、训练流程和评测基准。

---

## 取舍总结

1. **能纯规则解决就不调模型**：预剪枝零成本、零幻觉。
2. **能留指针就不摘要全文**：重新检索便宜时，摘要全文是负优化。
3. **摘要要可读、要结构化**：固定章节既是检查清单，也是人工核对入口。
4. **尾部要小、要按 token 算**：摘要承担连续性，尾部不是囤积仓。
5. **不引入重型依赖**：需要小模型 / GPU 的方法只借鉴思想，不变成运行时要求。
