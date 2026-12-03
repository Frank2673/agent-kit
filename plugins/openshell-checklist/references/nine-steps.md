# 九步验收表（原文）

来源：`research/openshell-agent-runtime-2026-11.md` §4「从零到可用的九步（每步带验收断言）」。
核验日期：2026-11-25。YAML 编写面以官方 Policy Schema Reference 为准。

> 原则：**每一步都要有一条"必须失败"的验证**。没有失败样本的配置等于没配。

| 步 | 动作 | 验收断言 |
|---|---|---|
| 1 | 安装。**不要**直接 `curl .../main/install.sh \| sh`，先读脚本、pin 版本或校验 checksum | `openshell status` 能连上网关 |
| 2 | 建无网沙箱：`sandbox create --no-auto-providers --policy no-network.yaml` | 沙箱内 `curl https://api.github.com/zen` **失败**，`openshell logs` 能看到是哪个程序发起的 |
| 3 | 加 read-only 规则并热更：`policy set <name> --policy github-readonly.yaml --wait` | `GET` 成功、`POST` 返回 **403** |
| 4 | 关遥测（默认开启，合规场景必做） | 配置文件/环境变量确认已关 |
| 5 | 挂 provider：`sandbox create --provider github -- codex` | 沙箱内 `env` **看不到真 token**；把占位符发到非授权端点被拒 |
| 6 | 开 policy advisor，但**保持人工审批**（默认即人工） | agent 提权提案出现在 pending 列表，`rule approve` 才生效 |
| 7 | 把 prover 边界检查接进 CI | 越界提案能被 `openshell-prover` 指出具体可达动作 |
| 8 | 观测：OCSF 审计流接 SIEM | 每条 allow/deny 都能查到 binary + 目标 + 方法 |
| 9 | 文档化 live / startup 两套变更流程 | 改文件系统策略时，流程里有"重建沙箱"这一步 |

## 平台门槛（原文）

平台门槛（写死，别踩）：Linux Debian/Ubuntu（x86_64 / aarch64）、macOS Apple Silicon + Docker Desktop、**Windows 走 WSL2 且标为实验性**；Docker 28+ / Podman 5.x / K8s 1.29+ / MicroVM；Linux 内核 **6.2+（Landlock ABI 3）**，不满足直接拒绝启动。`[一手]`+`[二手]`

> 对你的具体情况补一句：你 D 盘在跑的 Hermes 确实在官方支持列表里，但 **Windows 原生没有 Landlock**，只能走 WSL2 + Docker Desktop 这条实验路径，且沙箱实际跑在 Docker Desktop 的 Linux VM 内核里。

## 与脚本的对应关系

`scripts/openshell_check.py checklist` 输出的每一步均含 `command` 与 `assertion` 两列；上表第 1、3、6、7、8、9 步的命令列由脚本按动作补全官方 CLI 形式或流程动作，断言列逐字取自上表。用 `checklist --step N` 单步查看。
