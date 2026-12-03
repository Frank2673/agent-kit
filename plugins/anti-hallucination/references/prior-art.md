# 溯源记录

记录本报告吸收了什么、明确不照搬什么。检索材料未给出可核验 URL 的条目，直接标注缺失，不编造链接。

## 1. pengzexi79-ops/anti-ai-hallucination-ultimate

URL：https://github.com/pengzexi79-ops/anti-ai-hallucination-ultimate

吸收：三级风险路由（创作 / 普通事实 / 严格事实）；不继承问题中的未证实前提；按当前真实工具能力检索、禁止模拟搜索；证据分级；交叉验证；数字与因果校验；置信度校准；输出前审计；失败降级协议。

不照搬：该项目依赖的专用模型推理链、在线服务接口和外部 API 调用。本插件把这些部分改写为纯文本规则 + 标准库脚本；没有检索工具时按降级协议处理。

## 2. findscripter/everything-skills（fact-checking skill）

URL：https://github.com/findscripter/everything-skills

吸收：原子化最小可验证单元（主体 + 谓词 + 数值/时间/地点）；类型标签 `[数据]` `[引用]` `[事件]` `[归因]` `[定义]`；来源优先级「一手原始 > 权威机构/同行评审 > 主流二手 > 个人匿名」；至少 2 个相互独立来源，转载不算独立；裁定标签 `[属实]` `[部分属实]` `[失实]` `[误导]` `[无法核实]`；四种典型失真（张冠李戴、幻觉引文、数字漂移、过时为真）；主观观点、预测、纯逻辑题不使用本技能。

不照搬：依赖外部事实核查 API 与自动网页抓取的实现；本插件的 `claim_audit.py` 只做启发式标记，不伪装成真实验证。

## 3. claude-dev-suite（rag-guardrails）

URL：检索材料只给出项目名，未给出可核验链接，故此处不填写，避免编造。

吸收：强制逐句引用 `[S0]` `[S1]`；来源不含答案时精确回复 `INSUFFICIENT_CONTEXT`；解析时用正则 `\[S\d+\]` 校验每句都有引用；分层防线「输入守卫 → 检索 → 强制引用 → 输出 groundedness 校验」；TRUE 式 judge 提示词。

不照搬：运行时 LLM judge 调用与向量库绑定。judge 提示词只作为文本模板放进 `references/evidence-protocol.md`，是否调用由宿主环境决定，属于可选项。

## 4. Metahemeralism/Agentex（latex-references）

URL：https://github.com/Metahemeralism/Agentex

吸收：绝不编造引文；引文状态限定为 `verified` / `mismatch` / `bad-doi` / `not-found` / `retracted`；不静默编辑用户文件，先给 diff 等批准；核验结果缓存。

不照搬：针对 LaTeX 工程的文件自动改写与外部 DOI 查询服务。本插件只规定行为约束，不内置写入逻辑。

## 5. 用户自己的 OpenShell 研究

URL：用户提供的本地研究材料，无公开链接。

吸收：来源分级表；置信度标记「高 / 中高 / 中 / 低 / 未证实」；冲突多源并列而非择一；未证实项单独隔离、不进结论。

不照搬：该研究中的私有数据、内部评分权重与特定工具调用链；本插件只保留可公开复用的规则框架。

## 共同的取舍

- 三个脚本全部使用 Python 3 标准库，零第三方依赖，不引入 yaml、requests、NLI 模型、GPU 依赖。
- 所有需要联网或调用模型的能力都降级为「可选 / 由宿主提供」，插件本身不假装拥有。
- 脚本只输出启发式标记与结构化审计结果，最终裁定必须由带真实证据的人或 Agent 做出。
