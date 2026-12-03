#!/usr/bin/env python3
"""openshell_check.py — OpenShell 策略静态检查、本机前置条件探测与九步验收清单。

只依赖 Python 标准库。零配置可用；不会修改系统状态。
退出码：0 通过 / 2 用法或输入错误 / 3 检查未通过（--fail-on 命中）。

用法:
    python openshell_check.py policy-lint policy.yaml [--fail-on high] [--json]
    python openshell_check.py preflight [--json] [--dry-run]
    python openshell_check.py checklist [--step N] [--json]
    python openshell_check.py report [--policy policy.yaml] [--fail-on high] [--json] [--dry-run]
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import re
import shutil
import subprocess
import sys
from datetime import datetime, timezone

if hasattr(sys.stdout, "reconfigure"):
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

SEV_RANK = {"never": 0, "low": 1, "medium": 2, "high": 3}
KNOWN_TOP = {
    "version", "filesystem_policy", "landlock", "process",
    "network_policies", "network_middlewares",
}
MAX_PATHS = 256

STEPS = [
    {
        "step": 1,
        "action": "安装。不要直接 curl .../main/install.sh | sh，先读脚本、pin 版本或校验 checksum",
        "command": "openshell status",
        "assertion": "openshell status 能连上网关",
    },
    {
        "step": 2,
        "action": "建无网沙箱",
        "command": "openshell sandbox create --no-auto-providers --policy no-network.yaml",
        "assertion": "沙箱内 curl https://api.github.com/zen 失败，openshell logs 能看到是哪个程序发起的",
    },
    {
        "step": 3,
        "action": "加 read-only 规则并热更",
        "command": "openshell policy set <name> --policy github-readonly.yaml --wait",
        "assertion": "GET 成功、POST 返回 403",
    },
    {
        "step": 4,
        "action": "关遥测（默认开启，合规场景必做）",
        "command": "在配置文件中设置 telemetry.enabled: false 或设置对应 opt-out 环境变量",
        "assertion": "配置文件/环境变量确认已关",
    },
    {
        "step": 5,
        "action": "挂 provider",
        "command": "openshell sandbox create --provider github -- codex",
        "assertion": "沙箱内 env 看不到真 token；把占位符发到非授权端点被拒",
    },
    {
        "step": 6,
        "action": "开 policy advisor，但保持人工审批（默认即人工）",
        "command": "openshell policy advisor --human-approval（保持默认人工审批）",
        "assertion": "agent 提权提案出现在 pending 列表，rule approve 才生效",
    },
    {
        "step": 7,
        "action": "把 prover 边界检查接进 CI",
        "command": "在 CI 中对策略与变更提案运行 openshell-prover",
        "assertion": "越界提案能被 openshell-prover 指出具体可达动作",
    },
    {
        "step": 8,
        "action": "观测：OCSF 审计流接 SIEM",
        "command": "将 OCSF 审计流接入 SIEM 并检索 allow/deny 事件",
        "assertion": "每条 allow/deny 都能查到 binary + 目标 + 方法",
    },
    {
        "step": 9,
        "action": "文档化 live / startup 两套变更流程",
        "command": "把变更流程写进 runbook，区分 live 热更与 startup 重建",
        "assertion": "改文件系统策略时，流程里有“重建沙箱”这一步",
    },
]

PLATFORM_NOTE = (
    "平台门槛（写死，别踩）：Linux Debian/Ubuntu（x86_64 / aarch64）、macOS Apple Silicon + "
    "Docker Desktop、Windows 走 WSL2 且标为实验性；Docker 28+ / Podman 5.x / K8s 1.29+ / "
    "MicroVM；Linux 内核 6.2+（Landlock ABI 3），不满足直接拒绝启动。"
)


class CNParser(argparse.ArgumentParser):
    """把 argparse 的用法错误提示加上中文前缀。"""

    def error(self, message):
        self.print_usage(sys.stderr)
        translated = message
        m = re.match(r"the following arguments are required:\s*(.+)$", message)
        if m:
            translated = f"缺少必填参数：{m.group(1)}"
        m = re.match(r"argument\s+(--?[\w-]+):\s*invalid choice:\s*'([^']*)'\s*(.*)$", message)
        if m:
            choices = m.group(3).replace("choose from", "可选值").strip()
            translated = f"参数 {m.group(1)} 取值无效：{m.group(2)} {choices}".strip()
        m = re.match(r"unrecognized arguments:\s*(.+)$", message)
        if m:
            translated = f"无法识别的参数：{m.group(1)}"
        self.exit(2, f"错误：{translated}\n")


# ---------------------------------------------------------------------------
# 有限 YAML 子集解析（标准库实现，不依赖 PyYAML）
# ---------------------------------------------------------------------------

def strip_comment(line: str) -> str:
    quote = None
    out = []
    for i, ch in enumerate(line):
        if quote:
            out.append(ch)
            if ch == quote and (i == 0 or line[i - 1] != "\\"):
                quote = None
        elif ch in ('"', "'"):
            quote = ch
            out.append(ch)
        elif ch == "#":
            break
        else:
            out.append(ch)
    return "".join(out).rstrip()


def split_key_value(text: str):
    quote = None
    depth = 0
    for i, ch in enumerate(text):
        if quote:
            if ch == quote and (i == 0 or text[i - 1] != "\\"):
                quote = None
            continue
        if ch in ('"', "'"):
            quote = ch
            continue
        if ch in "[{":
            depth += 1
            continue
        if ch in "]}":
            depth -= 1
            continue
        if ch == ":" and depth == 0 and (i + 1 == len(text) or text[i + 1] in " \t"):
            return text[:i].strip(), text[i + 1:].strip()
    return None, None


def split_commas(text: str) -> list[str]:
    parts, buf = [], []
    quote, depth = None, 0
    for ch in text:
        if quote:
            buf.append(ch)
            if ch == quote:
                quote = None
            continue
        if ch in ('"', "'"):
            quote = ch
            buf.append(ch)
            continue
        if ch in "[{":
            depth += 1
            buf.append(ch)
            continue
        if ch in "]}":
            depth -= 1
            buf.append(ch)
            continue
        if ch == "," and depth == 0:
            parts.append("".join(buf).strip())
            buf = []
        else:
            buf.append(ch)
    if buf:
        parts.append("".join(buf).strip())
    return parts


def parse_scalar(value: str):
    v = value.strip()
    if v in ("", "null", "~"):
        return None
    if v.lower() == "true":
        return True
    if v.lower() == "false":
        return False
    if re.fullmatch(r"-?\d+", v):
        return int(v)
    if re.fullmatch(r"-?\d+\.\d+", v):
        return float(v)
    if v.startswith("[") and v.endswith("]"):
        inner = v[1:-1].strip()
        return [parse_scalar(p) for p in split_commas(inner)] if inner else []
    if v.startswith("{") and v.endswith("}"):
        inner = v[1:-1].strip()
        result = {}
        for part in split_commas(inner) if inner else []:
            k, val = split_key_value(part)
            if k is not None:
                result[k] = parse_scalar(val)
        return result
    if len(v) >= 2 and v[0] == v[-1] and v[0] in ('"', "'"):
        return v[1:-1]
    return v


def parse_block(lines: list[tuple[int, str]], i: int, indent: int):
    if i >= len(lines):
        return None, i
    if lines[i][1].startswith("- "):
        items = []
        while i < len(lines) and lines[i][0] == indent and lines[i][1].startswith("- "):
            text = lines[i][1][2:].strip()
            i += 1
            k, v = split_key_value(text)
            if k is not None:
                item = {}
                if v in (None, ""):
                    if i < len(lines) and lines[i][0] > indent:
                        item[k], i = parse_block(lines, i, lines[i][0])
                    else:
                        item[k] = None
                else:
                    item[k] = parse_scalar(v)
                if i < len(lines) and lines[i][0] > indent:
                    sub, i = parse_block(lines, i, lines[i][0])
                    if isinstance(sub, dict):
                        item.update(sub)
                items.append(item)
            else:
                if i < len(lines) and lines[i][0] > indent:
                    _, i = parse_block(lines, i, lines[i][0])
                items.append(parse_scalar(text))
        return items, i
    result = {}
    while i < len(lines) and lines[i][0] == indent and not lines[i][1].startswith("- "):
        k, v = split_key_value(lines[i][1])
        if k is None:
            i += 1
            continue
        i += 1
        if v in (None, ""):
            if i < len(lines) and lines[i][0] > indent:
                result[k], i = parse_block(lines, i, lines[i][0])
            else:
                result[k] = None
        else:
            result[k] = parse_scalar(v)
    return result, i


def parse_yaml(text: str):
    lines = []
    for raw in text.splitlines():
        cleaned = strip_comment(raw)
        if not cleaned.strip():
            continue
        indent = len(cleaned) - len(cleaned.lstrip(" "))
        lines.append((indent, cleaned.strip()))
    if not lines:
        return {}, lines
    root, i = parse_block(lines, 0, lines[0][0])
    return (root if isinstance(root, dict) else {}), lines[i:]


# ---------------------------------------------------------------------------
# policy-lint
# ---------------------------------------------------------------------------

def finding(fid, severity, field, message, fix):
    return {"id": fid, "severity": severity, "field": field, "message": message, "fix": fix}


def as_list(value):
    if value is None:
        return []
    return value if isinstance(value, list) else [value]


def is_false(value) -> bool:
    return value is False or (isinstance(value, str) and value.strip().lower() == "false")


def lint_policy(text: str, path: str | None = None) -> list[dict]:
    root, _ = parse_yaml(text)
    out: list[dict] = []

    # ⑧ 未知顶层字段：直接按原始行扫描，注释已剥离
    for raw in text.splitlines():
        cleaned = strip_comment(raw)
        if not cleaned or cleaned[0].isspace():
            continue
        m = re.match(r"^([A-Za-z_][\w-]*)\s*:", cleaned)
        if m and m.group(1) not in KNOWN_TOP:
            out.append(finding(
                "LINT-008", "high", m.group(1),
                f"未知顶层字段 “{m.group(1)}”：OpenShell 会直接拒绝整个策略。",
                "删除该字段；合法顶层字段为 " + "、".join(sorted(KNOWN_TOP)) + "。",
            ))

    # ④ filesystem_policy / include_workdir
    fs = root.get("filesystem_policy")
    if not isinstance(fs, dict):
        out.append(finding(
            "LINT-004", "high", "filesystem_policy",
            "省略 filesystem_policy 时 include_workdir 默认 true，工作目录默认可写。",
            "显式写 filesystem_policy: { include_workdir: false, ... }。",
        ))
        fs = {}
    elif not is_false(fs.get("include_workdir")):
        out.append(finding(
            "LINT-004", "high", "filesystem_policy.include_workdir",
            "include_workdir 未显式设为 false：工作目录仍可写。",
            "显式写 include_workdir: false，不要依赖默认值。",
        ))

    # ⑤ landlock.compatibility
    landlock = root.get("landlock")
    compat = landlock.get("compatibility") if isinstance(landlock, dict) else None
    if compat != "hard_requirement":
        out.append(finding(
            "LINT-005", "high", "landlock.compatibility",
            "landlock.compatibility 不是 hard_requirement（默认 best_effort）：路径全应用不上也照启动，只留一条 high 日志。",
            "设 compatibility: hard_requirement；启动失败好过静默降级。",
        ))

    # ⑥ read_write 含 /
    paths = []
    for key in ("read_only", "read_write"):
        for item in as_list(fs.get(key)):
            if isinstance(item, str) and item.strip():
                paths.append((f"filesystem_policy.{key}", item.strip()))
    for field, p in paths:
        if field.endswith("read_write") and p == "/":
            out.append(finding(
                "LINT-006", "high", field,
                "read_write 包含 “/”：等于放开整个文件系统，违反硬不变量。",
                "改为具体数据目录；PATH 内目录与可执行搜索路径一律只读。",
            ))

    # ⑦ 路径数超过 256（文件系统路径 + 二进制路径）
    network = root.get("network_policies") if isinstance(root.get("network_policies"), dict) else {}
    for rule_name, rule in network.items():
        if not isinstance(rule, dict):
            continue
        for b in as_list(rule.get("binaries")):
            if isinstance(b, dict) and isinstance(b.get("path"), str) and b["path"].strip():
                paths.append((f"network_policies.{rule_name}.binaries", b["path"].strip()))
            elif isinstance(b, str) and b.strip():
                paths.append((f"network_policies.{rule_name}.binaries", b.strip()))
    if len(paths) > MAX_PATHS:
        out.append(finding(
            "LINT-007", "high", "filesystem_policy / network_policies.binaries",
            f"路径数 {len(paths)} 超过单策略 {MAX_PATHS} 条上限。",
            "拆分为多个策略，或合并、删去冗余路径。",
        ))

    # ① enforcement 未写或为 audit；② 端点缺 protocol
    top_enforcement = root.get("enforcement")
    if isinstance(top_enforcement, str) and top_enforcement.lower() == "audit":
        out.append(finding(
            "LINT-001", "high", "enforcement",
            "顶层 enforcement 为 audit：违规请求被记录但放行，等于裸跑。",
            "显式写 enforcement: enforce，并把“应被拒”的探针做成测试。",
        ))
    for rule_name, rule in network.items():
        if not isinstance(rule, dict):
            continue
        endpoints = as_list(rule.get("endpoints"))
        for idx, ep in enumerate(endpoints):
            if not isinstance(ep, dict):
                continue
            field = f"network_policies.{rule_name}.endpoints[{idx}]"
            enforcement = ep.get("enforcement")
            if enforcement is None:
                out.append(finding(
                    "LINT-001", "high", field + ".enforcement",
                    "端点未写 enforcement，OpenShell 默认 audit：违规请求只记录、照放行。",
                    "显式写 enforcement: enforce，并用一成一败的探针断言状态码。",
                ))
            elif isinstance(enforcement, str) and enforcement.lower() == "audit":
                out.append(finding(
                    "LINT-001", "high", field + ".enforcement",
                    "端点 enforcement 为 audit：你以为在拦截，实际全程裸跑。",
                    "改为 enforcement: enforce，并把“应被拒”的探针做成测试。",
                ))
            if not ep.get("protocol"):
                out.append(finding(
                    "LINT-002", "high", field + ".protocol",
                    "端点缺 protocol：access 与 rules 全部失效，退化为纯 L4 放行。",
                    "按协议显式写 protocol: rest / graphql / mcp。",
                ))

        # ③ binaries 为空或缺失
        binaries = rule.get("binaries")
        if not binaries or not as_list(binaries):
            out.append(finding(
                "LINT-003", "high", f"network_policies.{rule_name}.binaries",
                "binaries 为空或缺失：规则不匹配任何二进制，静默失效。",
                "写入真实可执行文件路径；脚本填解释器路径；不要写 []。",
            ))
        else:
            has_path = any(
                (isinstance(b, dict) and b.get("path")) or (isinstance(b, str) and b.strip())
                for b in as_list(binaries)
            )
            if not has_path:
                out.append(finding(
                    "LINT-003", "high", f"network_policies.{rule_name}.binaries",
                    "binaries 里没有有效 path：规则不匹配任何二进制，静默失效。",
                    "至少给一条真实可执行文件路径，软链不认。",
                ))

    return out


# ---------------------------------------------------------------------------
# preflight
# ---------------------------------------------------------------------------

def run_command(argv: list[str], timeout: int = 8):
    try:
        proc = subprocess.run(
            argv, capture_output=True, text=True, timeout=timeout, errors="replace"
        )
        return True, ((proc.stdout or "") + (proc.stderr or "")).strip(), proc.returncode
    except (OSError, subprocess.SubprocessError) as exc:
        return False, str(exc), None


def preflight_result(name, status, detail, fix=""):
    return {"name": name, "status": status, "detail": detail, "fix": fix}


def run_preflight(dry_run: bool = False) -> list[dict]:
    results = []
    system = platform.system()

    if dry_run:
        skipped = [
            ("操作系统与发行版", "python -c 'import platform; print(platform.system(), platform.release())'"),
            ("Docker 版本", "docker --version"),
            ("Linux 内核版本", "platform.release() / uname -r"),
            ("Landlock ABI", "需要 Linux 上的专用探测程序；标准库无法可靠读取"),
            ("openshell CLI", "openshell --version"),
            ("WSL2 状态", "读取注册表 HKCU\\...\\Lxss DefaultVersion（仅 Windows，不启动 wsl.exe）"),
        ]
        for name, cmd in skipped:
            results.append(preflight_result(name, "未检测", f"dry-run，未执行：{cmd}"))
        return results

    # 操作系统
    if system == "Windows":
        results.append(preflight_result(
            "操作系统与发行版", "受限",
            "Windows 原生没有 Landlock；只能用 WSL2 + Docker Desktop 实验路径，沙箱实际跑在 Docker Desktop 的 Linux VM 内核里。",
            "安装 WSL2 并在其中实验；不要声称 Windows 原生支持。",
        ))
    elif system == "Linux":
        distro = "未检测"
        try:
            with open("/etc/os-release", encoding="utf-8", errors="replace") as fh:
                content = fh.read().lower()
            if "debian" in content or "ubuntu" in content:
                distro = "Debian/Ubuntu 系列"
            else:
                distro = "非 Debian/Ubuntu（需自行确认支持）"
        except OSError:
            pass
        arch = platform.machine().lower()
        status = "通过" if distro == "Debian/Ubuntu 系列" and arch in ("x86_64", "aarch64") else "未检测"
        results.append(preflight_result(
            "操作系统与发行版", status,
            f"{distro} / {arch}；官方支持 Linux Debian/Ubuntu（x86_64 / aarch64）。",
            "" if status == "通过" else "改用 Debian/Ubuntu x86_64 或 aarch64。",
        ))
    elif system == "Darwin":
        arch = platform.machine().lower()
        status = "通过" if arch in ("arm64", "aarch64") else "未检测"
        results.append(preflight_result(
            "操作系统与发行版", status,
            f"macOS / {arch}；官方支持 Apple Silicon + Docker Desktop。",
            "" if status == "通过" else "Intel Mac 不在官方支持矩阵内，请改用 Apple Silicon。",
        ))
    else:
        results.append(preflight_result(
            "操作系统与发行版", "未检测", f"{system} / {platform.machine()}；不在已知支持矩阵内。",
            "参考官方支持矩阵确认。",
        ))

    # Docker 版本
    docker_path = shutil.which("docker")
    if not docker_path:
        results.append(preflight_result(
            "Docker 版本", "未通过", "未找到 docker 命令：无法确认 Docker 28+ 前置条件。",
            "安装 Docker 28+（Windows 走 Docker Desktop + WSL2）或 Podman 5.x。",
        ))
    else:
        ok, output, code = run_command(["docker", "--version"])
        if not ok or code != 0:
            results.append(preflight_result(
                "Docker 版本", "未检测", f"执行 docker --version 失败：{output[:300]}",
                "确认 docker 命令可用后重试。",
            ))
        else:
            m = re.search(r"version\s+(\d+)\.(\d+)", output, re.I)
            if not m:
                results.append(preflight_result(
                    "Docker 版本", "未检测", f"无法解析版本字符串：{output[:300]}",
                    "人工核对是否 ≥28。",
                ))
            else:
                major, minor = int(m.group(1)), int(m.group(2))
                passed = major > 28 or (major == 28 and minor >= 0)
                results.append(preflight_result(
                    "Docker 版本", "通过" if passed else "未通过",
                    f"{output[:200]}（要求 28+）。",
                    "" if passed else "升级 Docker 到 28+。",
                ))

    # Linux 内核
    if system == "Linux":
        release = platform.release()
        m = re.match(r"(\d+)\.(\d+)", release)
        if not m:
            results.append(preflight_result(
                "Linux 内核版本", "未检测", f"无法解析内核版本：{release}", "人工核对是否 ≥6.2。",
            ))
        else:
            major, minor = int(m.group(1)), int(m.group(2))
            passed = major > 6 or (major == 6 and minor >= 2)
            results.append(preflight_result(
                "Linux 内核版本", "通过" if passed else "未通过",
                f"内核 {release}（要求 6.2+，Landlock ABI 3）。",
                "" if passed else "升级内核到 6.2+，否则 OpenShell 会拒绝启动。",
            ))
    else:
        results.append(preflight_result(
            "Linux 内核版本", "未检测" if system != "Windows" else "受限",
            "Windows 无 Linux 内核；沙箱实际运行于 Docker Desktop 的 Linux VM，需进入 VM 内确认内核。" if system == "Windows"
            else f"{system} 无 Linux 内核，需在虚拟机/容器内确认。",
            "在 Docker Desktop 的 Linux VM 中执行 uname -r。",
        ))

    # Landlock ABI：标准库无法可靠读取，如实标未检测
    results.append(preflight_result(
        "Landlock ABI", "未检测",
        "Landlock ABI 版本需通过专用 syscall 探测或 openshell 自检读取；标准库未可靠暴露该值，故不判定为通过。",
        "在 Linux 主机上运行 openshell 自检或 landlock ABI 探测程序。",
    ))

    # openshell CLI
    if shutil.which("openshell"):
        ok, output, code = run_command(["openshell", "--version"])
        if ok and code == 0:
            results.append(preflight_result("openshell CLI", "通过", output[:200]))
        else:
            results.append(preflight_result(
                "openshell CLI", "未检测", f"openshell --version 执行失败：{output[:300]}",
                "确认 CLI 安装完整。",
            ))
    else:
        results.append(preflight_result(
            "openshell CLI", "未通过", "未找到 openshell 命令。",
            "按官方方式安装并 pin 版本或校验 checksum。",
        ))

    # WSL2：只读注册表，不启动 wsl.exe（避免受本机进程黑名单影响）
    if system == "Windows":
        try:
            import winreg
            key = winreg.OpenKey(
                winreg.HKEY_CURRENT_USER,
                r"Software\Microsoft\Windows\CurrentVersion\Lxss",
            )
            try:
                value, _ = winreg.QueryValueEx(key, "DefaultVersion")
                version = int(value)
                results.append(preflight_result(
                    "WSL2 状态", "通过" if version == 2 else "受限",
                    f"注册表 DefaultVersion={version}（{'WSL2' if version == 2 else 'WSL1，不满足实验路径要求'}）。",
                    "" if version == 2 else "升级到 WSL2：wsl --set-default-version 2。",
                ))
            finally:
                winreg.CloseKey(key)
        except FileNotFoundError:
            results.append(preflight_result(
                "WSL2 状态", "未通过", "注册表无 Lxss 项：未安装 WSL。",
                "启用 WSL2 并安装一个 Linux 发行版。",
            ))
        except Exception as exc:
            results.append(preflight_result(
                "WSL2 状态", "未检测", f"读取注册表失败：{exc}",
                "人工运行 wsl --status 与 wsl -l -v 确认。",
            ))
    else:
        results.append(preflight_result("WSL2 状态", "未检测", "非 Windows 主机，不适用。"))

    return results


# ---------------------------------------------------------------------------
# 渲染
# ---------------------------------------------------------------------------

def render_findings_text(findings: list[dict]) -> str:
    if not findings:
        return "未发现上述 8 类策略问题。注意：这是静态文本检查，不替代服务端的策略求值与 prover 差分。"
    lines = []
    for f in findings:
        lines.append(f"[{f['severity'].upper():6}] {f['id']}  {f['field']}")
        lines.append(f"         问题：{f['message']}")
        lines.append(f"         修复：{f['fix']}")
    counts = {s: sum(1 for f in findings if f["severity"] == s) for s in ("high", "medium", "low")}
    lines.append(f"\n合计 {len(findings)} 项：high {counts['high']} / medium {counts['medium']} / low {counts['low']}。")
    return "\n".join(lines)


def render_preflight_text(results: list[dict]) -> str:
    lines = []
    for r in results:
        lines.append(f"[{r['status']}]  {r['name']}")
        lines.append(f"         {r['detail']}")
        if r["fix"]:
            lines.append(f"         建议：{r['fix']}")
    return "\n".join(lines)


def render_checklist_text(steps: list[dict]) -> str:
    lines = [PLATFORM_NOTE, ""]
    for s in steps:
        lines.append(f"第 {s['step']} 步 · {s['action']}")
        lines.append(f"  命令：{s['command']}")
        lines.append(f"  断言：{s['assertion']}")
        lines.append("")
    return "\n".join(lines).rstrip()


def render_report_markdown(data: dict) -> str:
    summary = data["summary"]
    lines = [
        "# OpenShell 验收汇总", "",
        f"生成时间：{data['generated_at']}", "",
        "## 摘要", "",
        f"- 策略问题：{summary['lint_findings']} 项（high {summary['lint_high']}）",
        f"- 前置条件：通过 {summary['preflight_passed']} / 未通过 {summary['preflight_failed']} / 未检测 {summary['preflight_undetected']} / 受限 {summary['preflight_limited']}",
        f"- 验收清单：{summary['checklist_steps']} 步",
        f"- 结论：{data['verdict']['text']}", "",
        "## 策略静态检查", "",
    ]
    lines.append(render_findings_text(data["policy_lint"]["findings"]) if data["policy_lint"]["policy"] else "未提供策略文件，跳过。")
    lines.extend(["", "## 本机前置条件", "", render_preflight_text(data["preflight"]), "", "## 九步验收清单", ""])
    lines.extend(render_checklist_text(data["checklist"]).splitlines())
    lines.extend(["", "## 机器可读摘要", "", "```json",
                  json.dumps(data, ensure_ascii=False, indent=2), "```", ""])
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# 命令
# ---------------------------------------------------------------------------

def cmd_policy_lint(args) -> int:
    if not os.path.isfile(args.policy):
        print(f"错误：策略文件不存在或不是普通文件：{args.policy}", file=sys.stderr)
        return 2
    try:
        with open(args.policy, encoding="utf-8") as fh:
            text = fh.read()
    except OSError as exc:
        print(f"错误：读取策略文件失败：{exc}", file=sys.stderr)
        return 2
    findings = lint_policy(text, args.policy)
    summary = {
        "policy": args.policy,
        "findings": findings,
        "summary": {"total": len(findings), "high": sum(1 for f in findings if f["severity"] == "high")},
    }
    if args.json:
        print(json.dumps(summary, ensure_ascii=False, indent=2))
    else:
        print(render_findings_text(findings))
    threshold = SEV_RANK[args.fail_on]
    if threshold and any(SEV_RANK.get(f["severity"], 0) >= threshold for f in findings):
        return 3
    return 0


def cmd_preflight(args) -> int:
    results = run_preflight(args.dry_run)
    if args.json:
        print(json.dumps({"checks": results}, ensure_ascii=False, indent=2))
    else:
        print(render_preflight_text(results))
    return 0


def cmd_checklist(args) -> int:
    if args.step is not None and args.step not in range(1, 10):
        print("错误：--step 只能是 1 到 9。", file=sys.stderr)
        return 2
    steps = [s for s in STEPS if args.step is None or s["step"] == args.step]
    if args.json:
        print(json.dumps({"steps": steps, "platform_note": PLATFORM_NOTE}, ensure_ascii=False, indent=2))
    else:
        print(render_checklist_text(steps))
    return 0


def cmd_report(args) -> int:
    findings = []
    policy_text = None
    if args.policy:
        if not os.path.isfile(args.policy):
            print(f"错误：策略文件不存在或不是普通文件：{args.policy}", file=sys.stderr)
            return 2
        try:
            with open(args.policy, encoding="utf-8") as fh:
                policy_text = fh.read()
        except OSError as exc:
            print(f"错误：读取策略文件失败：{exc}", file=sys.stderr)
            return 2
        findings = lint_policy(policy_text, args.policy)

    checks = run_preflight(args.dry_run)
    steps = list(STEPS)

    high_findings = sum(1 for f in findings if f["severity"] == "high")
    blockers = [c for c in checks if c["status"] == "未通过"]
    threshold = SEV_RANK[args.fail_on]
    failed = threshold > 0 and any(SEV_RANK.get(f["severity"], 0) >= threshold for f in findings)

    verdict = {
        "fail_on": args.fail_on,
        "failed": failed,
        "text": "未通过：存在达到阈值的策略问题。" if failed else (
            f"策略检查通过；本机有 {len(blockers)} 项前置条件未通过，未检测项不视为通过。" if blockers
            else "通过：未发现达到阈值的策略问题；未检测项不视为通过。"
        ),
    }
    data = {
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "policy_lint": {
            "policy": args.policy,
            "findings": findings,
        },
        "preflight": checks,
        "checklist": steps,
        "verdict": verdict,
        "summary": {
            "lint_findings": len(findings),
            "lint_high": high_findings,
            "preflight_passed": sum(1 for c in checks if c["status"] == "通过"),
            "preflight_failed": len(blockers),
            "preflight_undetected": sum(1 for c in checks if c["status"] == "未检测"),
            "preflight_limited": sum(1 for c in checks if c["status"] == "受限"),
            "checklist_steps": len(steps),
        },
    }
    if args.json:
        print(json.dumps(data, ensure_ascii=False, indent=2))
    else:
        print(render_report_markdown(data))
    return 3 if failed else 0


def add_common_flags(parser, suppress_default=False):
    # 子命令使用 SUPPRESS 默认值，避免覆盖命令行前段已设置的全局开关
    default = argparse.SUPPRESS if suppress_default else False
    parser.add_argument("--json", action="store_true", default=default, help="输出机器可读 JSON")
    parser.add_argument("--dry-run", action="store_true", default=default,
                        help="不执行命令，仅打印将执行的动作")


def build_parser() -> CNParser:
    parser = CNParser(description="OpenShell 九步验收与策略静态检查")
    add_common_flags(parser)
    sub = parser.add_subparsers(dest="command", required=True)

    p_lint = sub.add_parser("policy-lint", help="静态检查策略文件的 8 类默认值陷阱")
    p_lint.add_argument("policy", help="策略 YAML 路径")
    p_lint.add_argument("--fail-on", choices=["high", "medium", "low", "never"], default="never",
                        help="达到该严重级别时退出码 3，默认 never")
    add_common_flags(p_lint, suppress_default=True)
    p_lint.set_defaults(func=cmd_policy_lint)

    p_pre = sub.add_parser("preflight", help="检测本机前置条件")
    add_common_flags(p_pre, suppress_default=True)
    p_pre.set_defaults(func=cmd_preflight)

    p_chk = sub.add_parser("checklist", help="输出九步验收清单")
    p_chk.add_argument("--step", type=int, choices=range(1, 10), help="只查看第 N 步（1-9）")
    add_common_flags(p_chk, suppress_default=True)
    p_chk.set_defaults(func=cmd_checklist)

    p_rep = sub.add_parser("report", help="汇总 lint / preflight / checklist")
    p_rep.add_argument("--policy", help="可选：要静态检查的策略 YAML")
    p_rep.add_argument("--fail-on", choices=["high", "medium", "low", "never"], default="never",
                       help="达到该严重级别时退出码 3，默认 never")
    add_common_flags(p_rep, suppress_default=True)
    p_rep.set_defaults(func=cmd_report)

    return parser


def main() -> int:
    args = build_parser().parse_args()
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
