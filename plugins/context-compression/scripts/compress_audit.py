#!/usr/bin/env python3
"""压缩保真审计器：纯规则检查压缩文是否丢失关键信息。

不调用 LLM，不判断事实真伪，只做启发式标记：
  1) 数字 / 日期 / ID / 路径 / 人名是否保留
  2) 必需章节（目标 / 决策 / 文件状态 / 风险 / 后续）是否齐全
  3) 工具 call / result 配对是否被切断
  4) token 预算是否超出（字符数估算，明确标注为估算）

退出码：0=按 --fail-on 阈值通过 / 2=发现问题 / 3=用法错误。
"""

import argparse
import json
import math
import re
import sys
from pathlib import Path

EXIT_OK = 0
EXIT_ISSUE = 2
EXIT_USAGE = 3

SEVERITY_RANK = {"低": 1, "中": 2, "高": 3}
FAIL_RANK = {"high": 3, "medium": 2, "low": 1, "none": 0}

RULES_TEXT = """compress_audit 审计规则（纯规则，不调用 LLM）
输入：原文路径、压缩文路径；--budget 为压缩文的 token 预算（可选）。

检查项：
1. 关键信息保留：从原文抽取数字、日期、ID、路径、人名，检查是否原样出现在压缩文。
   - 高：ID / 日期 / 版本号 / 路径 / 长度>=2 的数字缺失
   - 中：疑似人名缺失（有误报，仅作提示）
   - 单个数字过于常见，不参与检查
2. 必需章节：压缩文需含目标、决策、文件状态、风险、后续（接受常见同义标题）。
   - 高：目标 / 决策 / 文件状态 / 后续 缺失
   - 中：风险 缺失
3. 工具配对：原文中 assistant toolCall 与 toolResult 必须成对出现在压缩文。
   - 高：call 出现但配对 result 缺失，或 result 出现但配对 call 缺失
   - 高：压缩文开头就是 result / 结尾就是 call（切在配对中间）
   - 未发现任何工具标记时跳过该检查
4. token 预算：字符数估算，明确标注为估算，不是真实 tokenizer 结果。
   估算公式：中文字符 1.0 token/字 + ASCII 字母数字 1 token/4 字符 + 其他 0.25 token/字符。
   - 高：估算值 > --budget

退出码：--fail-on high（默认）只统计高；medium 统计中+高；low 统计全部；none 恒为 0。
--dry-run 仅打印本规则，不读取文件。"""

DATE_RE = re.compile(r"\d{4}[-/.年]\d{1,2}[-/.月]\d{1,2}日?|\d{1,2}:\d{2}(?::\d{2})?")
ID_RE = re.compile(
    r"\b[A-Z][A-Z0-9]{1,15}-[A-Z0-9]{2,}\b"          # CVE-2024-1234 之类
    r"|\b[0-9a-f]{7,40}\b"                           # commit hash
    r"|\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b"
    r"|\bv?\d+\.\d+\.\d+(?:[-+][0-9A-Za-z.]+)?\b"   # 版本号
    r"|#[A-Za-z0-9_-]{3,}"
)
PATH_RE = re.compile(r"(?:[\w.\-]+/)+[\w.\-]+\.[A-Za-z0-9]{1,8}\b|\b[\w.\-]+\.(?:py|js|ts|md|json|yaml|yml|txt|log|sh|go|rs|java|cpp|c)\b")
NUMBER_RE = re.compile(r"(?<![\w.])\d[\d_]*(?:\.\d+)?%?(?![\w.])")
NAME_MARKER_RE = re.compile(
    r"(?:用户|作者|工程师|研究员|教授|博士|医生|律师|同事|客户|名为|叫|by|from|with|to)\s+"
    r"([\u4e00-\u9fa5]{2,4}|[A-Z][a-z]{1,15}(?:\s+[A-Z][a-z]{1,15}){0,2})"
)
ENGLISH_NAME_RE = re.compile(r"\b([A-Z][a-z]{2,15}(?:\s+[A-Z][a-z]{2,15}){1,2})\b")
STOPWORDS = {
    "The", "This", "That", "These", "Those", "Python", "JavaScript", "Java", "TypeScript",
    "Context", "Token", "Tool", "User", "System", "Assistant", "JSON", "YAML", "Markdown",
    "HTTP", "HTTPS", "API", "CVE", "Windows", "Linux", "Mac", "GitHub", "OpenAI", "Claude",
    "Codex", "WorkBuddy", "LongLLMLingua", "Hermes", "Function", "Result", "Call", "Output",
    "Input", "Error", "Warning", "Note", "Task", "Goal", "Plan", "Risk", "File", "Summary",
}

TOOL_CALL_RE = re.compile(r"(?:toolCall|tool_call|tool_use|assistant\s+to=)", re.IGNORECASE)
TOOL_RESULT_RE = re.compile(r"(?:toolResult|tool_result|tool result)", re.IGNORECASE)

SECTION_SPECS = [
    ("目标", re.compile(r"目标|任务目标|目的|goal|objective", re.IGNORECASE), "高"),
    ("决策", re.compile(r"决策|决定|取舍|decision", re.IGNORECASE), "高"),
    ("文件状态", re.compile(r"文件状态|文件与修改状态|修改状态|改动文件|files?", re.IGNORECASE), "高"),
    ("风险", re.compile(r"风险|未决问题|遗留问题|risk|issue", re.IGNORECASE), "中"),
    ("后续", re.compile(r"后续|下一步|后续步骤|next step|todo", re.IGNORECASE), "高"),
]

MAX_EXAMPLES = 8


class UsageError(Exception):
    pass


def read_text(path, label):
    p = Path(path)
    if not p.exists():
        raise UsageError("错误：{}文件不存在：{}".format(label, path))
    if not p.is_file():
        raise UsageError("错误：{}路径不是普通文件：{}".format(label, path))
    try:
        raw = p.read_bytes()
    except OSError as exc:
        raise UsageError("错误：读取{}失败：{}".format(label, exc))
    for encoding in ("utf-8-sig", "gb18030"):
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            continue
    raise UsageError("错误：{}编码无法识别，请使用 UTF-8 编码。".format(label))


def estimate_tokens(text):
    cjk = 0
    alnum = 0
    other = 0
    for ch in text:
        if "\u4e00" <= ch <= "\u9fff":
            cjk += 1
        elif ch.isascii() and (ch.isalpha() or ch.isdigit()):
            alnum += 1
        else:
            other += 1
    return int(math.ceil(cjk * 1.0 + alnum / 4.0 + other * 0.25))


def unique_sorted(items):
    seen = set()
    out = []
    for item in items:
        key = item.strip()
        if key and key not in seen:
            seen.add(key)
            out.append(key)
    return sorted(out, key=lambda s: (-len(s), s))


def extract_facts(text):
    """返回 (类别, 值, 严重度) 列表。"""
    facts = []
    for value in DATE_RE.findall(text):
        facts.append(("日期", value, "高"))
    for value in ID_RE.findall(text):
        facts.append(("ID", value, "高"))
    for value in PATH_RE.findall(text):
        facts.append(("路径", value, "高"))
    for value in NUMBER_RE.findall(text):
        digits = value.rstrip("%")
        if len(digits.replace(".", "").replace("_", "")) >= 2:
            facts.append(("数字", value, "高"))
    for match in NAME_MARKER_RE.finditer(text):
        facts.append(("人名", match.group(1), "中"))
    for match in ENGLISH_NAME_RE.finditer(text):
        name = match.group(1)
        first = name.split()[0]
        if first not in STOPWORDS:
            facts.append(("人名", name, "中"))
    deduped = []
    seen = set()
    for category, value, severity in facts:
        key = (category, value)
        if key not in seen:
            seen.add(key)
            deduped.append((category, value, severity))
    return deduped


def audit_sections(text):
    issues = []
    found = {}
    for name, pattern, severity in SECTION_SPECS:
        hit = bool(pattern.search(text))
        found[name] = hit
        if not hit:
            issues.append({
                "severity": severity,
                "category": "必需章节",
                "message": "压缩文缺少「{}」章节（或可识别的同义标题）".format(name),
            })
    return found, issues


def audit_tool_pairs(original, compressed):
    """按出现顺序配对 call/result，检查压缩文中是否成对保留。"""
    calls = len(TOOL_CALL_RE.findall(original))
    results = len(TOOL_RESULT_RE.findall(original))
    issues = []
    if calls == 0 and results == 0:
        return {"checked": False, "original_calls": 0, "original_results": 0}, issues

    pair_count = min(calls, results)
    if calls != results:
        issues.append({
            "severity": "低",
            "category": "工具配对",
            "message": "原文中 call({}) 与 result({}) 数量不等，按前 {} 对检查".format(calls, results, pair_count),
        })

    head = compressed[:300]
    tail = compressed[-300:]
    comp_calls = len(TOOL_CALL_RE.findall(compressed))
    comp_results = len(TOOL_RESULT_RE.findall(compressed))
    if TOOL_RESULT_RE.search(head) and not TOOL_CALL_RE.search(head):
        issues.append({
            "severity": "高",
            "category": "工具配对",
            "message": "压缩文开头出现 result 但没有对应 call，疑似切在配对中间",
        })
    if TOOL_CALL_RE.search(tail) and not TOOL_RESULT_RE.search(tail):
        issues.append({
            "severity": "高",
            "category": "工具配对",
            "message": "压缩文结尾出现 call 但没有对应 result，疑似切在配对中间",
        })
    if comp_calls < pair_count:
        issues.append({
            "severity": "高",
            "category": "工具配对",
            "message": "原文有 {} 对工具调用，压缩文仅保留 {} 个 call，配对被切断".format(pair_count, comp_calls),
        })
    elif comp_results < pair_count:
        issues.append({
            "severity": "高",
            "category": "工具配对",
            "message": "原文有 {} 对工具调用，压缩文仅保留 {} 个 result，配对被切断".format(pair_count, comp_results),
        })
    return {
        "checked": True,
        "original_calls": calls,
        "original_results": results,
        "compressed_calls": comp_calls,
        "compressed_results": comp_results,
        "pairs_checked": pair_count,
    }, issues


def audit(original, compressed, budget):
    issues = []
    facts = extract_facts(original)
    missing = []
    for category, value, severity in facts:
        if value not in compressed:
            missing.append({"category": category, "value": value, "severity": severity})
    for item in missing:
        issues.append({
            "severity": item["severity"],
            "category": "信息保留",
            "message": "原文中的{}「{}」未在压缩文中出现".format(item["category"], item["value"]),
        })

    sections, section_issues = audit_sections(compressed)
    issues.extend(section_issues)

    tool_info, tool_issues = audit_tool_pairs(original, compressed)
    issues.extend(tool_issues)

    est = estimate_tokens(compressed)
    token_info = {
        "estimate_tokens": est,
        "is_estimate": True,
        "method": "中文1.0 token/字 + ASCII字母数字1 token/4字符 + 其他0.25 token/字符",
        "budget": budget,
        "within_budget": None if budget is None else est <= budget,
    }
    if budget is not None and est > budget:
        issues.append({
            "severity": "高",
            "category": "token 预算",
            "message": "压缩文估算 {} token，超过预算 {} token（字符数估算，非真实 tokenizer）".format(est, budget),
        })

    counts = {"高": 0, "中": 0, "低": 0}
    for issue in issues:
        counts[issue["severity"]] += 1
    return {
        "facts_checked": len(facts),
        "facts_missing": len(missing),
        "missing_examples": missing[:MAX_EXAMPLES],
        "sections": sections,
        "tool_pairs": tool_info,
        "token_estimate": token_info,
        "issues": issues,
        "issue_counts": counts,
    }


def print_report(result, fail_on):
    print("压缩保真审计报告（纯规则，非事实判断）")
    print("-" * 60)
    print("抽取关键信息：{} 项，缺失：{} 项".format(result["facts_checked"], result["facts_missing"]))
    if result["missing_examples"]:
        print("缺失示例（最多 {} 项）：".format(len(result["missing_examples"])))
        for item in result["missing_examples"]:
            print("  [{}] {}：{}".format(item["severity"], item["category"], item["value"]))
    print("必需章节：")
    for name, hit in result["sections"].items():
        print("  {} {}：{}".format("[有]" if hit else "[缺]", name, "齐全" if hit else "缺失"))
    tool = result["tool_pairs"]
    if tool["checked"]:
        print("工具配对：原文 call={} result={}；压缩文 call={} result={}".format(
            tool["original_calls"], tool["original_results"],
            tool["compressed_calls"], tool["compressed_results"]))
    else:
        print("工具配对：原文未发现工具标记，跳过检查")
    tok = result["token_estimate"]
    budget_text = "无" if tok["budget"] is None else str(tok["budget"])
    within = "未设置" if tok["within_budget"] is None else ("是" if tok["within_budget"] else "否")
    print("token 估算：{}（估算，非真实 tokenizer）| 预算：{} | 在预算内：{}".format(
        tok["estimate_tokens"], budget_text, within))
    print("  估算方法：{}".format(tok["method"]))
    print("-" * 60)
    counts = result["issue_counts"]
    print("问题统计：高={} 中={} 低={} | --fail-on={}".format(counts["高"], counts["中"], counts["低"], fail_on))
    if result["issues"]:
        print("问题清单：")
        for idx, issue in enumerate(result["issues"], 1):
            print("  {}. [{}][{}] {}".format(idx, issue["severity"], issue["category"], issue["message"]))
    else:
        print("问题清单：无")


def build_parser():
    parser = argparse.ArgumentParser(description="纯规则审计压缩文的保真度。")
    parser.add_argument("original", nargs="?", help="原文路径")
    parser.add_argument("compressed", nargs="?", help="压缩文路径")
    parser.add_argument("--budget", help="压缩文 token 预算（可选，字符数估算）")
    parser.add_argument("--fail-on", choices=["high", "medium", "low", "none"], default="high",
                        help="失败阈值，默认 high")
    parser.add_argument("--json", action="store_true", help="输出 JSON")
    parser.add_argument("--dry-run", action="store_true", help="仅打印审计规则，不读取文件")
    return parser


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.dry_run:
        print(RULES_TEXT)
        if args.json:
            print(json.dumps({"dry_run": True, "rules": RULES_TEXT}, ensure_ascii=False, indent=2))
        return EXIT_OK

    if not args.original or not args.compressed:
        print("错误：缺少原文或压缩文路径（或使用 --dry-run 查看规则）。", file=sys.stderr)
        return EXIT_USAGE
    budget = None
    if args.budget is not None:
        try:
            budget = int(args.budget)
        except ValueError:
            print("错误：--budget 必须是整数，收到：{}".format(args.budget), file=sys.stderr)
            return EXIT_USAGE
        if budget < 0:
            print("错误：--budget 不能为负数。", file=sys.stderr)
            return EXIT_USAGE

    original = read_text(args.original, "原文")
    compressed = read_text(args.compressed, "压缩文")
    result = audit(original, compressed, budget)
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print_report(result, args.fail_on)

    threshold = FAIL_RANK[args.fail_on]
    if threshold == 0:
        return EXIT_OK
    for issue in result["issues"]:
        if SEVERITY_RANK[issue["severity"]] >= threshold:
            return EXIT_ISSUE
    return EXIT_OK


if __name__ == "__main__":
    try:
        sys.exit(main())
    except UsageError as exc:
        print(str(exc), file=sys.stderr)
        sys.exit(EXIT_USAGE)
