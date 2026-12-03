#!/usr/bin/env python3
"""cache_diff.py — 定位两次请求的前缀在哪一个字节开始分叉，并归类原因。

设计借鉴 prefixcash 的 intra-session prefix-breakage detection
与 cachemaxxing 的 `diff` 命令：不只告诉你没命中，而是告诉你断在哪、为什么断。

比较对象必须是「应用层视角的完整前缀」（system + tools + 历史），
不是 Responses 每轮只发增量的 input。两轮增量请求体天然不同，直接 diff 没有意义；
此时用 --prefix-only 只比 system / tools 等稳定段。

用法:
    python cache_diff.py full_a.json full_b.json
    python cache_diff.py a.txt b.txt --text
    python cache_diff.py req1.json req2.json --prefix-only
    python cache_diff.py a.json b.json --json
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from dataclasses import asdict, dataclass, field

if hasattr(sys.stdout, "reconfigure"):
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

TS_PATTERNS = [
    r"\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}",
    r"\d{4}/\d{2}/\d{2}",
    r"\b\d{1,2}:\d{2}:\d{2}\b",
    r"\b\d{10,13}\b",
]
UUID_RE = r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}"
NUM_RE = r"-?\d+(?:\.\d+)?"


@dataclass
class Divergence:
    path: str
    char_offset: int
    matched_chars: int
    matched_tokens_est: int
    reason: str
    before: str
    after: str
    hint: str


@dataclass
class Report:
    identical: bool = False
    total_chars: int = 0
    common_chars: int = 0
    reusable_ratio: float = 0.0
    divergences: list = field(default_factory=list)
    structural: list = field(default_factory=list)


def est_tokens(s: str) -> int:
    cjk = sum(1 for ch in s if "\u4e00" <= ch <= "\u9fff")
    return int(cjk + (len(s) - cjk) / 4)


def flatten(obj, prefix: str = "") -> list[tuple[str, str]]:
    """把请求体展平成有序的 (路径, 文本) 序列，供逐段比较。"""
    out: list[tuple[str, str]] = []
    if isinstance(obj, dict):
        for k, v in obj.items():
            p = f"{prefix}.{k}" if prefix else k
            out.extend(flatten(v, p))
    elif isinstance(obj, list):
        for i, v in enumerate(obj):
            out.extend(flatten(v, f"{prefix}[{i}]"))
    elif obj is None:
        out.append((prefix, ""))
    else:
        out.append((prefix, str(obj)))
    return out


def classify(a: str, b: str) -> tuple[str, str]:
    """返回 (原因, 修复提示)。只对可判定的模式下结论，其余归为 content。"""
    if a == b:
        return "none", ""
    if re.search(UUID_RE, a) or re.search(UUID_RE, b):
        return "uuid", "UUID / 请求 id 不要进前缀，放到 header 或日志"
    for pat in TS_PATTERNS:
        if re.search(pat, a) or re.search(pat, b):
            return "timestamp", "时间戳移到用户消息末尾，或只在请求外记录"
    if re.sub(r"\s+", " ", a).strip() == re.sub(r"\s+", " ", b).strip():
        return "whitespace", "固定序列化方式：缩进、行尾、全半角都要一致"
    na, nb = re.findall(NUM_RE, a), re.findall(NUM_RE, b)
    if na and nb and re.sub(NUM_RE, "N", a) == re.sub(NUM_RE, "N", b):
        return "numeric", "变化的数字（版本号、计数、价格）不要放在稳定前缀里"
    return "content", "把这一段整体移到动态层（消息末尾），别留在前缀里"


def compare_seq(seq_a: list[tuple[str, str]], seq_b: list[tuple[str, str]]) -> Report:
    rep = Report()
    keys_a = [k for k, _ in seq_a]
    keys_b = [k for k, _ in seq_b]

    if keys_a != keys_b:
        only_a = [k for k in keys_a if k not in keys_b][:5]
        only_b = [k for k in keys_b if k not in keys_a][:5]
        if sorted(keys_a) == sorted(keys_b):
            rep.structural.append("key-order: 字段集合相同但顺序不同（序列化不稳定）")
        elif only_a or only_b:
            rep.structural.append(
                f"schema-drift: 结构不同，仅在 A 出现 {only_a}，仅在 B 出现 {only_b}"
            )
        else:
            rep.structural.append("shape-drift: 数组长度或嵌套结构不同")

    total = 0
    common = 0
    for (pa, va), (pb, vb) in zip(seq_a, seq_b):
        total += len(va)
        if pa != pb:
            continue
        cp = len(os.path.commonprefix([va, vb]))
        common += cp
        if cp < len(va) or cp < len(vb):
            # 用断点前后更宽的窗口判原因：只看断点后的片段会丢掉日期上下文，容易误判
            reason, hint = classify(
                va[max(0, cp - 60): cp + 80],
                vb[max(0, cp - 60): cp + 80],
            )
            rep.divergences.append(Divergence(
                path=pa or "(root)",
                char_offset=cp,
                matched_chars=cp,
                matched_tokens_est=est_tokens(va[:cp]),
                reason=reason,
                before=va[max(0, cp - 20): cp + 40],
                after=vb[max(0, cp - 20): cp + 40],
                hint=hint,
            ))
            break  # 第一个断点之后的内容都不再复用，后续不必逐段报

    rep.total_chars = total
    rep.common_chars = common
    rep.reusable_ratio = round(common / total * 100, 2) if total else 0.0
    rep.identical = not rep.divergences and not rep.structural
    return rep


def load(path: str, is_text: bool):
    with open(path, encoding="utf-8") as f:
        raw = f.read()
    if is_text:
        return raw
    return json.loads(raw)


def main() -> int:
    ap = argparse.ArgumentParser(description="定位前缀断点")
    ap.add_argument("a")
    ap.add_argument("b")
    ap.add_argument("--text", action="store_true", help="按纯文本比较，而非 JSON")
    ap.add_argument("--prefix-only", action="store_true",
                    help="只比较 system / tools 等稳定段，跳过 input")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()

    try:
        a = load(args.a, args.text)
        b = load(args.b, args.text)
    except (OSError, json.JSONDecodeError) as e:
        print(f"读取失败: {e}", file=sys.stderr)
        return 2

    if args.text:
        seq_a = [("text", a)]
        seq_b = [("text", b)]
    else:
        seq_a = flatten(a)
        seq_b = flatten(b)

    if args.prefix_only:
        # previous_response_id 是链指针，不属于前缀内容，比较时一并跳过
        seq_a = [(k, v) for k, v in seq_a
                 if not k.startswith("input") and k != "previous_response_id"]
        seq_b = [(k, v) for k, v in seq_b
                 if not k.startswith("input") and k != "previous_response_id"]

    if not args.text and not args.prefix_only:
        prev_a = isinstance(a, dict) and a.get("previous_response_id")
        prev_b = isinstance(b, dict) and b.get("previous_response_id")
        if prev_a and prev_b:
            print("提示: 两份都是带 previous_response_id 的增量请求；它们的 input 本就不同。"
                  " 建议改用 --prefix-only，或先还原成完整前缀再比较。", file=sys.stderr)

    rep = compare_seq(seq_a, seq_b)

    if args.json:
        print(json.dumps(asdict(rep), ensure_ascii=False, indent=2))
    else:
        if rep.identical:
            print("两份请求的可复用前缀完全一致。")
        else:
            print(f"可复用前缀占比: {rep.reusable_ratio}%（按字符估算，仅作相对比较）")
            if rep.structural:
                print("\n结构层问题:")
                for s in rep.structural:
                    print(f"  - {s}")
            for d in rep.divergences:
                print(f"\n断点: {d.path} 第 {d.char_offset} 字符")
                print(f"  已匹配: {d.matched_chars} 字符 ≈ {d.matched_tokens_est} tokens")
                print(f"  原因:   {d.reason}")
                print(f"  修复:   {d.hint}")
                print(f"  A: ...{d.before}...")
                print(f"  B: ...{d.after}...")
            print("\n提示: 断点之后的内容本轮全部按普通输入计费；改动只应发生在这个位置之后。")

    return 0 if rep.identical else 3


if __name__ == "__main__":
    raise SystemExit(main())
