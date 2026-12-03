#!/usr/bin/env python3
"""cache_doctor.py — 离线审计 Responses 显式缓存的写法问题。

零网络、零费用。只做启发式静态检查，结论需人工复核。
用法:
    python cache_doctor.py <文件或目录> [--format text|json] [--fail-on high|medium|low|never]
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from dataclasses import asdict, dataclass
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

EXTS = {".py", ".ts", ".js", ".mjs", ".cjs", ".json", ".yaml", ".yml", ".toml", ".go", ".java"}
SKIP_DIRS = {"node_modules", ".git", ".venv", "venv", "__pycache__", "dist", "build", ".next", "target"}
MAX_BYTES = 2 * 1024 * 1024


@dataclass
class Finding:
    rule: str
    severity: str
    path: str
    line: int
    message: str
    fix: str
    snippet: str = ""


def read_text(path: Path) -> str:
    try:
        if path.stat().st_size > MAX_BYTES:
            return ""
        return path.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return ""


def iter_files(root: Path):
    if root.is_file():
        yield root
        return
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS and not d.startswith(".cache")]
        for name in filenames:
            p = Path(dirpath) / name
            if p.suffix.lower() in EXTS:
                yield p


def has_cache_enabled(text: str) -> bool:
    return bool(re.search(r"""["']?caching["']?\s*[:=]""", text))


def looks_like_chat(text: str) -> bool:
    return bool(re.search(r"/chat/completions|chat\.completions\.create", text))


def looks_like_responses(text: str) -> bool:
    return bool(re.search(r"/responses|responses\.create", text))


def estimate_tokens(s: str) -> int:
    cjk = len(re.findall(r"[\u4e00-\u9fff]", s))
    return int(cjk + (len(s) - cjk) / 4)


def audit(path: Path, lines: list[str], text: str) -> list[Finding]:
    out: list[Finding] = []
    p = str(path)

    def add(rule, sev, i, msg, fix):
        out.append(Finding(rule, sev, p, i + 1, msg, fix, lines[i].strip()[:160]))

    cache = has_cache_enabled(text)

    responses = looks_like_responses(text)

    for i, line in enumerate(lines):
        low = line.lower()

        # 1. Chat 接口 + caching（按行附近判定，避免同文件的 Responses 调用被误报）
        if "caching" in low:
            window = "\n".join(lines[max(0, i - 15): i + 3])
            chat_near = re.search(r"/chat/completions|chat\.completions\.create", window)
            resp_near = re.search(r"responses\.create|/responses", window)
            if chat_near and not resp_near:
                add("CACHE-001", "high", i,
                    "在 Chat 接口上使用 caching：显式缓存仅通过 Responses 提供。",
                    "改走 POST /api/v3/responses；Chat 只能得到隐式缓存。")

        # 2. caching + instructions
        if "instructions" in low and cache:
            near = "\n".join(lines[max(0, i - 3): i + 4])
            if re.search(r"caching", near):
                add("CACHE-002", "high", i,
                    "caching.type=enabled 与 instructions 同用，属官方列明的冲突项。",
                    "把 system 内容放进 input 的 system item，不要用 instructions。")

        # 3. prefix + stream
        if re.search(r"""["']prefix["']?\s*[:=]\s*(true|True)""", line):
            near = "\n".join(lines[max(0, i - 5): i + 6])
            if re.search(r"stream\s*[:=]\s*(true|True)|--stream", near):
                add("CACHE-003", "high", i,
                    "Prefix 创建请求带 stream=true，创建会失败。",
                    "预热请求保持非流式；流式只能用于复用阶段。")
            if re.search(r"max_output_tokens|max-output-tokens", near):
                add("CACHE-004", "high", i,
                    "Prefix 创建与 max_output_tokens 同用会被服务端拒绝。",
                    "预热请求不要设置输出上限。")

        # 4. store=False + previous_response_id
        if re.search(r"""["']?store["']?\s*[:=]\s*(false|False)""", line):
            near = "\n".join(lines[max(0, i - 5): i + 6])
            if "previous_response_id" in near:
                add("CACHE-005", "high", i,
                    "store=false 时无法用 previous_response_id 续接。",
                    "保持 store 为 true，或放弃链式续接。")

        # 5. json_schema + caching
        if re.search(r"json_schema", low) and cache:
            near = "\n".join(lines[max(0, i - 3): i + 4])
            if "caching" in near:
                add("CACHE-006", "high", i,
                    "已启用缓存的前置轮使用 json_schema 会冲突。",
                    "改用 json_object，或把结构化约束移到缓存链之外。")

        # 6. 动态内容进入 system 前部
        if re.search(r"""["']role["']?\s*[:=]\s*["']system["']""", line) or "instructions" in low:
            window = "\n".join(lines[max(0, i - 3): i + 4])
            if re.search(r"datetime\.now|time\.time\(|uuid\.uuid4|random\.|System\.currentTimeMillis|new Date\(", window):
                add("CACHE-007", "high", i,
                    "system/instructions 附近出现时间戳、uuid 或随机值，会把前缀从首部打断。",
                    "动态值移到用户消息末尾，或放到请求 header / 日志里。")

        # 7. 循环内重复设置 tools
        if re.search(r"""["']?tools["']?\s*[:=]""", line):
            window = "\n".join(lines[max(0, i - 12): i + 1])
            if re.search(r"for\s+\w+\s+in|while\s+", window) and "previous_response_id" in "\n".join(lines):
                add("CACHE-008", "medium", i,
                    "疑似在每轮循环里重复传 tools；后续轮重复设置会与缓存冲突。",
                    "tools 只在首轮定义，后续轮沿用链上的定义。")

    # 8. 启用缓存但没有链式续接
    if cache and responses and "previous_response_id" not in text and "prefix" not in text:
        first = next((i for i, l in enumerate(lines) if "caching" in l.lower()), 0)
        add("CACHE-009", "medium", first,
            "启用了 caching，但全文件没有 previous_response_id / prefix：只能覆盖单轮前缀，多轮不会累积命中。",
            "多轮场景按 SKILL.md 接入 previous_response_id，并保存上一轮 id。")

    # 9. 可观测性
    if cache and "cached_tokens" not in text:
        first = next((i for i, l in enumerate(lines) if "caching" in l.lower()), 0)
        add("CACHE-010", "medium", first,
            "没有任何 cached_tokens 读取或日志，无法证明命中。",
            "记录 usage.input_tokens_details.cached_tokens 与 status。")

    # 10. Prefix 前缀长度
    m = re.search(r'(?:prefix_text|PREFIX|SYSTEM_PROMPT)\s*=\s*r?"""(.*?)"""', text, re.S)
    if m and re.search(r"""["']prefix["']?\s*[:=]\s*(true|True)""", text):
        n = estimate_tokens(m.group(1))
        if n < 256:
            line_no = text[: m.start()].count("\n")
            add("CACHE-011", "high", line_no,
                f"固定前缀估算约 {n} tokens，低于 256 门槛，Prefix 创建会失败。",
                "补足到 256 tokens 以上，或改用 Session 缓存。")
    return out


def collect(targets: list[str]) -> list[Finding]:
    findings: list[Finding] = []
    for t in targets:
        root = Path(t)
        if not root.exists():
            findings.append(Finding("SYS-001", "low", str(root), 0, "路径不存在，已跳过。", "检查参数"))
            continue
        for f in iter_files(root):
            text = read_text(f)
            if not text:
                continue
            findings.extend(audit(f, text.splitlines(), text))
    return findings


SEV_ORDER = {"high": 3, "medium": 2, "low": 1}


def main() -> int:
    ap = argparse.ArgumentParser(description="离线审计 Responses 显式缓存写法")
    ap.add_argument("targets", nargs="+", help="文件或目录")
    ap.add_argument("--format", choices=["text", "json"], default="text")
    ap.add_argument("--fail-on", choices=["high", "medium", "low", "never"], default="never")
    args = ap.parse_args()

    findings = collect(args.targets)
    findings.sort(key=lambda f: (-SEV_ORDER.get(f.severity, 0), f.path, f.line))

    if args.format == "json":
        print(json.dumps([asdict(f) for f in findings], ensure_ascii=False, indent=2))
    else:
        if not findings:
            print("未发现明显破坏缓存的写法。注意：这是启发式检查，不等于命中验证。")
        else:
            for f in findings:
                print(f"[{f.severity.upper():6}] {f.path}:{f.line}  {f.rule}")
                print(f"         {f.message}")
                print(f"         修复: {f.fix}")
                if f.snippet:
                    print(f"         代码: {f.snippet}")
            high = sum(1 for f in findings if f.severity == "high")
            print(f"\n合计 {len(findings)} 项，其中 high {high} 项。")
            print("下一步: 修完 high 项后，用 cache_probe.py 实测 cached_tokens。")

    if args.fail_on != "never":
        threshold = SEV_ORDER[args.fail_on]
        if any(SEV_ORDER.get(f.severity, 0) >= threshold for f in findings):
            return 3
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
