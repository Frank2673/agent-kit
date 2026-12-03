# Agent Kit：四个跨智能体通用插件

按 [Agent Skills 开放规范](https://agentskills.io/specification) 打包，同一套目录可被 Claude Code、OpenAI Codex、Cursor、Gemini CLI、GitHub Copilot、WorkBuddy 等 30+ 平台直接发现。

**核心原则**：每个插件的 `SKILL.md` frontmatter 只有 `name` 和 `description`。这不是偷懒——Claude Code 的 plugin loader 对带 `license` / `compatibility` / `metadata` 的插件 skill 会降级到约 10 tokens 并排除出活跃上下文，且失败没有可见症状。版本与许可信息写在正文和仓库根目录。

## 四个插件

| 插件 | 解决什么 | 核心脚本 |
|---|---|---|
| `cache-hit-chief` | DeepSeek / Responses 接口显式缓存：命中率诊断、成本核算、链路排障 | `cache_doctor.py` 静态审计、`cache_probe.py` 实测探针、`cache_diff.py` 前缀断点定位 |
| `anti-hallucination` | 事实核验、来源分级、置信度标注、未证实项隔离 | `claim_audit.py` 断言识别、`source_grade.py` 来源分级、`verify_report.py` 报告审计 |
| `context-compression` | 长对话压缩：token 预算、保真校验、避免压缩丢信息 | `context_budget.py` 预算规划、`compress_audit.py` 保真审计 |
| `openshell-checklist` | NVIDIA OpenShell 九步验收 + 七个默认值陷阱的可执行检查 | `openshell_check.py` 四个子命令 |

## 快速安装

```bash
git clone https://github.com/Frank2673/agent-kit.git
cd agent-kit
./install.sh                  # 自动检测本机平台并安装到对应目录
./install.sh --list           # 只看会装到哪，不实际安装
./install.sh --plugin anti-hallucination   # 只装一个
```

`install.sh` 支持的目标平台：Claude Code、Cursor、Codex（`AGENTS.md` 约定）、Gemini CLI、Windsurf、WorkBuddy。检测不到时只打印目标路径，不猜。

## 手动安装

把 `plugins/` 下的单个插件目录整个复制到目标平台的 skills 目录即可：

| 平台 | 目录 |
|---|---|
| Claude Code | `~/.claude/skills/` 或项目 `.claude/skills/` |
| Cursor | `.cursor/skills/` |
| Gemini CLI | `skills/`（在扩展内） |
| WorkBuddy | `~/.workbuddy/skills/` |
| Codex / Copilot / Windsurf | 放任意位置，用 `AGENTS.md` 引用 |

## 设计取舍

1. **零第三方依赖**：所有脚本只用 Python 3 标准库。没有 `requests`、`yaml`、`tiktoken`——装了就能跑，不会因缺依赖静默失效。
2. **启发式工具不冒充验证**：`claim_audit.py` 只标记高风险断言，明确输出 `heuristic_only` 和"不得当作核实结论"；`source_grade.py` 只评来源质量，不等于断言属实；`compress_audit.py` 的 token 数是字符估算，脚本会标注。
3. **退出码分级**：`0` 通过 / `2` 发现问题 / `3` 用法或输入错误。可直接进 CI。
4. **失败要显式**：探测不到的前置条件标"未检测"，绝不标"通过"。例如 Windows 上 OpenShell 必须用 WSL2，注册表读不到就报未安装，不会假装支持。

## 溯源

每个插件的 `references/prior-art.md` 记录：吸收了哪些开源项目的什么设计、明确不照搬什么、为什么。防幻觉插件整合了 5 类 GitHub 方案；上下文压缩插件整合了 6 类来源（含 LongLLMLingua 论文与一份 6 策略量化 benchmark）。

## 许可

MIT。详见 [LICENSE](LICENSE)。

---

维护者：Frank2673 · 构建日期：2026-12-03
