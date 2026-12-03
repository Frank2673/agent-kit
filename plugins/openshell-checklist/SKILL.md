---
name: openshell-checklist
description: 把 NVIDIA OpenShell 的九步验收与七个默认值陷阱做成可执行检查：静态审计策略文件（audit 放行、缺 protocol、空 binaries、工作目录默认可写、Landlock 降级、read_write 为 /、路径超 256、未知字段），探测本机前置条件（含 Windows 只能走 WSL2 实验路径），输出带命令与断言的清单和 Markdown/JSON 汇总报告。触发词：OpenShell 验收、策略 lint、preflight、enforcement audit、Landlock ABI、九步验收、一成一败探针、WSL2 实验路径。不用于编写具体业务策略或替代服务端 prover。
---

# OpenShell Checklist（九步验收可执行版）

> 版本：1.0.0　|　许可：遵循所在插件仓库的许可证，本目录不单独声明。
> 依据：`research/openshell-agent-runtime-2026-11.md` §3 七个默认值陷阱、§4 九步验收表。
> 原则：**每一步都要有一条"必须失败"的验证**。没有失败样本的配置等于没配。

## 何时触发

- 要给 OpenShell 策略做上线前静态体检，尤其是"配了却没生效"的排查。
- 要建立 OpenShell 从安装到观测的验收流程，或把验收接进 CI。
- 要确认本机/本机容器是否满足 Docker 28+、内核 6.2+、Landlock ABI 3 等前置条件。
- 用户在 Windows 上问"能不能原生跑 OpenShell"，需要如实说明 WSL2 实验路径。

## 何时不触发

- 编写具体业务策略 YAML 的字段取值（用官方 Policy Schema Reference）。
- 评估提示注入防护效果——OpenShell **不解决注入**，只限制注入成功后的后果。
- 多智能体权限组合、Cedar 迁移等价性等研究问题（报告 §7 仍属开放问题）。
- 生成完整审计报告而不做检查——本技能只做可执行检查与清单输出。

## 四个子命令

脚本：`scripts/openshell_check.py`，标准库、零第三方依赖。

```bash
# 1) 静态检查策略文件：8 类问题，每条给修复建议
python scripts/openshell_check.py policy-lint <policy.yaml>
python scripts/openshell_check.py policy-lint <policy.yaml> --json --fail-on high

# 2) 本机前置条件：OS / Docker / 内核 / Landlock ABI / openshell CLI / WSL2
python scripts/openshell_check.py preflight
python scripts/openshell_check.py preflight --json --dry-run

# 3) 九步验收清单：每步有命令 + 期望断言
python scripts/openshell_check.py checklist
python scripts/openshell_check.py checklist --step 3

# 4) 汇总报告：Markdown（内嵌 JSON）+ 可用 --json 输出纯 JSON
python scripts/openshell_check.py report --policy <policy.yaml>
python scripts/openshell_check.py report --policy <policy.yaml> --fail-on high --json
```

全局开关 `--json`、`--dry-run` 可放在子命令前后。`--dry-run` 时不执行命令，前置条件一律标"未检测"。

退出码：`0` 通过；`2` 用法/输入错误；`3` 策略问题达到 `--fail-on` 阈值。前置条件的"未通过/未检测"只写入报告，不单独触发失败。

### policy-lint 检测的 8 类问题

| # | 问题 | 后果 | 修复 |
|---|---|---|---|
| 1 | `enforcement` 未写或为 `audit` | 违规被记录但放行，全程裸跑 | 显式 `enforcement: enforce`，并把"应被拒"探针做成测试 |
| 2 | 端点缺 `protocol` | `access` / `rules` 全失效，退化为纯 L4 | REST/GraphQL/MCP 显式声明 protocol |
| 3 | `binaries` 为空或缺失 | 不匹配任何二进制，规则静默失效 | 写真实可执行文件路径；脚本填解释器 |
| 4 | 省略 `filesystem_policy` 或 `include_workdir` 未显式 false | 工作目录默认可写 | 显式 `include_workdir: false` |
| 5 | `landlock.compatibility` 不是 `hard_requirement` | 默认 `best_effort`，路径全失效也照启动 | 用 `hard_requirement`，启动失败好过静默降级 |
| 6 | `read_write` 含 `/` | 违反硬不变量 | 只给数据目录；PATH 内目录只读 |
| 7 | 路径数 > 256 | 单策略硬上限，直接拒绝 | 拆策略或合并路径 |
| 8 | 未知顶层字段 | 整个策略被拒绝 | 删除；合法字段见脚本 `KNOWN_TOP` |

### preflight 的诚实原则

检测不到就标 **未检测**，绝不标"通过"。Landlock ABI 在标准库下无法可靠读取，固定标未检测；Windows 主机标 **受限**并说明只有 WSL2 + Docker Desktop 实验路径，沙箱实际跑在 Docker Desktop 的 Linux VM 内核里。

## 九步验收速查

| 步 | 动作 | 验收断言 |
|---|---|---|
| 1 | 安装（先读脚本、pin 版本或校验 checksum） | `openshell status` 能连上网关 |
| 2 | 建无网沙箱 | `curl https://api.github.com/zen` 失败，`openshell logs` 能看到发起程序 |
| 3 | 加 read-only 规则并热更 | `GET` 成功、`POST` 返回 403 |
| 4 | 关遥测（默认开启） | 配置文件/环境变量确认已关 |
| 5 | 挂 provider | 沙箱内 `env` 看不到真 token；占位符发到非授权端点被拒 |
| 6 | policy advisor 保持人工审批 | 提案出现在 pending，`rule approve` 才生效 |
| 7 | prover 边界检查接进 CI | 越界提案能被指出具体可达动作 |
| 8 | OCSF 审计流接 SIEM | 每条 allow/deny 可查到 binary + 目标 + 方法 |
| 9 | 文档化 live / startup 两套流程 | 改文件系统策略时流程里有"重建沙箱" |

完整命令与断言原文见 [`references/nine-steps.md`](references/nine-steps.md)。

## 七个默认值陷阱速查

1. `enforcement` 默认 `audit` → 记录但放行。显式写 `enforce`。
2. 端点不写 `protocol` → `access` / `rules` 失效，退化纯 L4。
3. `binaries: []` → 不匹配任何二进制，静默失效。
4. 省略 `filesystem_policy` → `include_workdir` 默认 `true`，工作目录可写。
5. `landlock.compatibility` 默认 `best_effort` → 路径全应用不上也照启动。
6. `access` 与 `rules` 二选一；MCP / JSON-RPC 只认 `rules`。
7. 可写目录下的符号链接会导致启动失败（含 `best_effort`）。

三条匹配语义：host 通配符至少 3 个 DNS label；精确主机名可访问其解析出的私有地址（需 `allowed_ips` 收紧）；`network_middlewares.on_error` 默认 `fail_closed` 是安全的，但 `tls: skip` 端点不能挂它。

## 工作纪律

- 平台门槛：Linux Debian/Ubuntu（x86_64 / aarch64）、macOS Apple Silicon + Docker Desktop、Windows 仅 WSL2 实验；Docker 28+ / K8s 1.29+；内核 6.2+（Landlock ABI 3）。
- 网络规则可热更；文件系统 / 进程 / Landlock 必须重建沙箱。改完策略要确认走的是哪套流程。
- 静态检查通过 ≠ 服务端接受；最终以官方 Schema Reference 和 prover 差集为准。
- `--fail-on high` 命中时退出码 3；未检测项不计为通过，也不单独触发失败。
