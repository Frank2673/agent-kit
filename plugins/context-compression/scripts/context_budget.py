#!/usr/bin/env python3
"""上下文预算计算器：阈值、尾部预算与剩余可压缩预算。

优化目标是每项任务的 token 总成本，而不是压缩率。本脚本只做算术，
不读取对话内容，也不调用任何模型或第三方库。

退出码：0=未触发压缩线 / 2=触发压缩线或尾部预算无法满足 / 3=用法错误。
"""

import argparse
import json
import sys

EXIT_OK = 0
EXIT_ISSUE = 2
EXIT_USAGE = 3

WARN_RATIO = 0.70
TRIGGER_RATIO = 0.80
AGGRESSIVE_RATIO = 0.90

RULES_TEXT = """context_budget 计算规则
阈值：警告 70%、压缩触发 80%、激进压缩 90%（均按 --window 的 token 数计算）。
尾部预算 tail_token_budget：
  lean    模式：窗口的 2.5%，clamp 到 [10000, 25000]。1M 窗口约 25K，而非传统的 100-145K。
  classic 模式：窗口的 10%，clamp 到 [40000, 145000]，对应传统宽尾部做法。
组件 token 全部可选，默认 0；未提供的组件按 0 计入，请按实际填写。
  --system         system prompt（参考 500-2000）
  --tools          工具定义（单个工具参考 100-500）
  --skill          skill body（关键内容，优先保护）
  --history        对话历史
  --tool-output    工具输出（可能主导总用量）
  --retrieved      检索文档（通常是最大的一块）
  --output-reserve 为本次回复预留的输出 token

total_used = 各组件之和
headroom   = window - total_used（未分配余量）
compressible_budget = max(0, total_used - 触发阈值)，即回到 80% 以下需要移除的量
hard_compress_budget = max(0, total_used - window)，即仅为装下必须移除的量

问题严重度：
  高：total_used > window（超出容量）
  中：total_used > 90% 激进线，或 headroom < tail_token_budget（尾部放不下）
  低：total_used > 80% 触发线（应考虑压缩）
退出码：0=未触发 / 2=触发线及以上或尾部放不下 / 3=用法错误。
--dry-run 仅打印本规则，不读取任何输入。"""


class UsageError(Exception):
    pass


def _nonneg_int(value, name):
    try:
        n = int(value)
    except (TypeError, ValueError):
        raise UsageError("错误：{} 必须是整数，收到：{}".format(name, value))
    if n < 0:
        raise UsageError("错误：{} 不能为负数，收到：{}".format(name, n))
    return n


def compute(window, mode, components):
    """返回预算计算结果字典。"""
    if mode == "lean":
        tail = int(round(window * 0.025))
        tail = max(10000, min(25000, tail))
        tail_source = "2.5% clamp[10000,25000]"
    else:
        tail = int(round(window * 0.10))
        tail = max(40000, min(145000, tail))
        tail_source = "10% clamp[40000,145000]"

    thresholds = {
        "warn": {"ratio": WARN_RATIO, "tokens": int(window * WARN_RATIO)},
        "trigger": {"ratio": TRIGGER_RATIO, "tokens": int(window * TRIGGER_RATIO)},
        "aggressive": {"ratio": AGGRESSIVE_RATIO, "tokens": int(window * AGGRESSIVE_RATIO)},
    }
    total_used = sum(components.values())
    headroom = window - total_used
    over_by = max(0, -headroom)
    compressible = max(0, total_used - thresholds["trigger"]["tokens"])
    hard = max(0, total_used - window)

    issues = []
    if over_by > 0:
        issues.append({"severity": "高", "message": "总用量超出窗口 {} token，必须先移除至少这些 token".format(over_by)})
    elif total_used > thresholds["aggressive"]["tokens"]:
        issues.append({"severity": "中", "message": "总用量超过 90% 激进线，应执行激进压缩"})
    if headroom < tail:
        issues.append({"severity": "中", "message": "剩余余量 {} token 小于尾部预算 {} token，尾部窗口放不下".format(headroom, tail)})
    if total_used > thresholds["trigger"]["tokens"] and over_by == 0:
        issues.append({"severity": "低", "message": "总用量超过 80% 触发线，建议压缩到触发线以下"})

    if over_by > 0:
        status = "over"
    elif total_used > thresholds["aggressive"]["tokens"]:
        status = "aggressive"
    elif total_used > thresholds["trigger"]["tokens"]:
        status = "trigger"
    elif total_used > thresholds["warn"]["tokens"]:
        status = "warn"
    else:
        status = "ok"

    return {
        "window": window,
        "mode": mode,
        "thresholds": thresholds,
        "tail_token_budget": tail,
        "tail_source": tail_source,
        "components": components,
        "total_used": total_used,
        "headroom": headroom,
        "over_by": over_by,
        "compressible_budget": compressible,
        "hard_compress_budget": hard,
        "status": status,
        "issues": issues,
        "note": "token 数由用户提供的组件值精确相加；本脚本不估算原文 token。",
    }


def print_table(result):
    window = result["window"]
    print("上下文预算报告")
    print("窗口：{} token | 模式：{}".format(window, result["mode"]))
    print("-" * 58)
    print("{:<26}{:>12}{:>12}".format("项目", "token", "占比"))
    for key, label in (("warn", "警告阈值 (70%)"), ("trigger", "触发阈值 (80%)"), ("aggressive", "激进阈值 (90%)")):
        t = result["thresholds"][key]["tokens"]
        print("{:<26}{:>12}{:>11.1f}%".format(label, t, 100.0 * t / window))
    print("-" * 58)
    for name, value in result["components"].items():
        print("{:<26}{:>12}{:>11.1f}%".format("组件：" + name, value, 100.0 * value / window))
    print("-" * 58)
    print("{:<26}{:>12}{:>11.1f}%".format("合计 total_used", result["total_used"], 100.0 * result["total_used"] / window))
    print("{:<26}{:>12}{:>11.1f}%".format("未分配余量 headroom", result["headroom"], 100.0 * result["headroom"] / window))
    print("{:<26}{:>12}{:>12}".format("尾部预算 tail", result["tail_token_budget"], result["tail_source"]))
    print("{:<26}{:>12}{:>12}".format("需压缩到 80% 以下", result["compressible_budget"], ""))
    print("{:<26}{:>12}{:>12}".format("仅装下所需最小移除", result["hard_compress_budget"], ""))
    if result["issues"]:
        print("-" * 58)
        print("发现的问题：")
        for issue in result["issues"]:
            print("  [{}] {}".format(issue["severity"], issue["message"]))
    else:
        print("-" * 58)
        print("未发现预算问题。")


def build_parser():
    parser = argparse.ArgumentParser(description="计算上下文阈值、尾部预算与剩余可压缩预算。")
    parser.add_argument("--window", help="上下文窗口 token 数（必填，除非使用 --dry-run）")
    parser.add_argument("--mode", choices=["lean", "classic"], default="lean", help="尾部预算模式，默认 lean")
    parser.add_argument("--system", help="system prompt token 数")
    parser.add_argument("--tools", help="工具定义 token 数")
    parser.add_argument("--skill", help="skill body token 数")
    parser.add_argument("--history", help="对话历史 token 数")
    parser.add_argument("--tool-output", help="工具输出 token 数")
    parser.add_argument("--retrieved", help="检索文档 token 数")
    parser.add_argument("--output-reserve", help="为回复预留的输出 token 数")
    parser.add_argument("--json", action="store_true", help="输出 JSON")
    parser.add_argument("--dry-run", action="store_true", help="仅打印计算规则，不读取输入")
    return parser


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.dry_run:
        print(RULES_TEXT)
        if args.json:
            print(json.dumps({"dry_run": True, "rules": RULES_TEXT}, ensure_ascii=False, indent=2))
        return EXIT_OK

    if args.window is None:
        print("错误：缺少 --window 参数（或使用 --dry-run 查看规则）。", file=sys.stderr)
        return EXIT_USAGE
    window = _nonneg_int(args.window, "--window")
    if window == 0:
        print("错误：--window 必须大于 0。", file=sys.stderr)
        return EXIT_USAGE

    component_specs = [
        ("--system", args.system, "system"),
        ("--tools", args.tools, "tools"),
        ("--skill", args.skill, "skill"),
        ("--history", args.history, "history"),
        ("--tool-output", args.tool_output, "tool_output"),
        ("--retrieved", args.retrieved, "retrieved"),
        ("--output-reserve", args.output_reserve, "output_reserve"),
    ]
    components = {}
    for flag, value, key in component_specs:
        if value is not None:
            components[key] = _nonneg_int(value, flag)

    result = compute(window, args.mode, components)
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print_table(result)
    return EXIT_ISSUE if result["issues"] else EXIT_OK


if __name__ == "__main__":
    try:
        sys.exit(main())
    except UsageError as exc:
        print(str(exc), file=sys.stderr)
        sys.exit(EXIT_USAGE)
