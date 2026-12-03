#!/usr/bin/env python3
"""cache_probe.py — 实测 Responses 风格显式缓存命中，并核算成本。

只依赖 Python 标准库，不绑定特定云厂商。真实请求会产生费用，默认先跑 --dry-run。
端点由 --base-url 或环境变量 RESPONSES_BASE_URL 指定；凭证环境变量名由
--api-key-env 指定（默认 RESPONSES_API_KEY）。

用法:
    python cache_probe.py session --model <id> --dry-run
    python cache_probe.py session --model <id> --turns 6 --price-in 4 --price-cached 0.4
    python cache_probe.py prefix  --model <id> --prefix-file prefix.txt --turns 3
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.request

if hasattr(sys.stdout, "reconfigure"):
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

DEFAULT_BASE_URL = ""  # 必须由 --base-url 或 RESPONSES_BASE_URL 提供，不内置厂商地址

SEED_BASE = (
    "以下内容是本次会话的固定背景，用于建立可复用的稳定前缀。"
    "它不随轮次变化，也不包含时间、随机数或用户标识。"
    "工程约定：固定角色设定、输出格式与工具定义放在最前；"
    "领域知识与文档放在其次；本轮问题与检索片段只放在最后。"
)

QUESTIONS = [
    "请用一句话复述你已理解的背景，不要展开。",
    "把上面的背景归纳成三个要点，每点不超过十个字。",
    "基于同样的背景，指出一个最容易被忽略的风险。",
    "用一句话说明你会如何验证这个风险是否真实存在。",
    "给出一个最小可执行的检查步骤，只要一步。",
    "最后用一句话总结本次对话的结论。",
]


class ProbeError(RuntimeError):
    pass


def post_json(base_url: str, api_key: str, payload: dict, timeout: int = 180) -> dict:
    url = base_url.rstrip("/") + "/responses"
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=body,
        method="POST",
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as e:
        detail = e.read().decode("utf-8", errors="replace")
        raise ProbeError(f"HTTP {e.code}: {detail[:1200]}") from None
    except urllib.error.URLError as e:
        raise ProbeError(f"网络错误: {e.reason}") from None
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        raise ProbeError(f"响应不是 JSON: {raw[:400]}") from None


def usage_of(resp: dict) -> tuple[int, int, int]:
    usage = resp.get("usage") or {}
    inp = usage.get("input_tokens")
    if inp is None:
        inp = usage.get("prompt_tokens")
    out = usage.get("output_tokens")
    if out is None:
        out = usage.get("completion_tokens")
    details = usage.get("input_tokens_details") or {}
    cached = details.get("cached_tokens")
    if cached is None:
        cached = usage.get("cached_tokens")
    return int(inp or 0), int(cached or 0), int(out or 0)


def build_seed(repeat: int) -> str:
    return "\n".join(f"{SEED_BASE}（第 {i + 1} 段）" for i in range(max(1, repeat)))


def make_payload(args, content: str, prev_id: str | None, prefix: bool = False, role: str = "user") -> dict:
    payload: dict = {
        "model": args.model,
        "input": [{"role": "system" if prefix else role, "content": content}],
        "caching": {"type": "enabled"},
        "store": True,
    }
    if prefix:
        payload["caching"]["prefix"] = True
    if prev_id:
        payload["previous_response_id"] = prev_id
    if args.max_output_tokens and not prefix:
        payload["max_output_tokens"] = args.max_output_tokens
    if args.expire_at:
        payload["expire_at"] = args.expire_at
    return payload


def dry_run(args) -> int:
    if args.mode == "session":
        seed = build_seed(args.seed_repeat)
        p1 = make_payload(args, seed, None, role="system")
        p2 = make_payload(args, QUESTIONS[0], "resp_上一轮id")
        save_payload(args, p1, "dryrun_turn_01")
        save_payload(args, p2, "dryrun_turn_02")
        print("// 第 1 轮（system seed 建立可复用前缀）")
        print(json.dumps(p1, ensure_ascii=False, indent=2)[:1800])
        print("\n// 第 2 轮起（只发新输入，id 用上一轮返回）")
        print(json.dumps(p2, ensure_ascii=False, indent=2)[:1200])
        print(f"\n// seed 估算 tokens ≈ {estimate_tokens(seed)}；轮数 {args.turns}；间隔 {args.delay_ms}ms")
        print("// dry-run：未联网、未鉴权、未产生费用。")
    else:
        prefix_text = read_prefix(args)
        p0 = make_payload(args, prefix_text, None, prefix=True)
        p1 = make_payload(args, QUESTIONS[0], "resp_预热返回id")
        save_payload(args, p0, "dryrun_warm")
        save_payload(args, p1, "dryrun_reuse_01")
        print("// 第 0 步：预热（只写缓存，不生成输出；不带 stream / max_output_tokens）")
        print(json.dumps(p0, ensure_ascii=False, indent=2)[:1800])
        print("\n// 第 1 步起：多个请求引用同一个预热 id")
        print(json.dumps(p1, ensure_ascii=False, indent=2)[:1200])
        print(f"\n// 前缀估算 tokens ≈ {estimate_tokens(prefix_text)}（门槛 256）；复用 {args.turns} 次")
        print("// dry-run：未联网、未鉴权、未产生费用。")
    return 0


def estimate_tokens(s: str) -> int:
    cjk = sum(1 for ch in s if "\u4e00" <= ch <= "\u9fff")
    return int(cjk + (len(s) - cjk) / 4)


def read_prefix(args) -> str:
    if args.prefix_file:
        with open(args.prefix_file, encoding="utf-8") as f:
            text = f.read()
    else:
        text = build_seed(args.seed_repeat)
    if estimate_tokens(text) < 256:
        raise ProbeError(
            f"固定前缀估算 {estimate_tokens(text)} tokens，低于 256，Prefix 创建会失败。"
            " 用 --seed-repeat 增大，或改用 session 模式。"
        )
    return text


def cost_nocache(inp: int, out: int, p: dict) -> float:
    return inp * p["in"] + out * p["out"]


def cost_cached(inp: int, cached: int, out: int, p: dict) -> float:
    return (inp - cached) * p["in"] + cached * p["cached"] + out * p["out"]


def save_payload(args, payload: dict, name: str) -> None:
    if not args.save_payloads:
        return
    os.makedirs(args.save_payloads, exist_ok=True)
    path = os.path.join(args.save_payloads, f"{name}.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)
    print(f"[payload] {path}", file=sys.stderr)


def run_turn(args, content: str, prev_id: str | None, prefix: bool, rows: list,
             role: str = "user", tag: str | None = None) -> str:
    payload = make_payload(args, content, prev_id, prefix=prefix, role=role)
    save_payload(args, payload, tag or f"turn_{len(rows) + 1:02d}")
    resp = post_json(args.base_url, args.api_key, payload, timeout=args.timeout)
    inp, cached, out = usage_of(resp)
    rid = resp.get("id") or ""
    status = resp.get("status") or "unknown"
    cover = (cached / inp * 100) if inp else 0.0
    rows.append({
        "id": rid,
        "status": status,
        "input_tokens": inp,
        "cached_tokens": cached,
        "output_tokens": out,
        "coverage": round(cover, 2),
        "caching": resp.get("caching"),
        "output_tokens_zero": out == 0,
    })
    return rid


def health(rate: float) -> str:
    """社区经验分档，非官方标准。阈值取自 cache-efficiency skill 的实践口径。"""
    if rate >= 0.70:
        return "strong"
    if rate >= 0.40:
        return "moderate"
    return "weak"


def print_table(rows: list, prices: dict | None) -> None:
    head = f"{'turn':<5}{'status':<12}{'input':>8}{'cached':>8}{'cover':>8}  id"
    print(head)
    print("-" * len(head))
    for i, r in enumerate(rows):
        print(f"{i:<5}{r['status']:<12}{r['input_tokens']:>8}{r['cached_tokens']:>8}{r['coverage']:>7.1f}%  {r['id']}")

    tail = rows[1:] if len(rows) > 1 else rows
    tin = sum(r["input_tokens"] for r in tail)
    tc = sum(r["cached_tokens"] for r in tail)
    rate = (tc / tin) if tin else 0.0
    if tin:
        print(f"\n链加权覆盖率（剔除首轮）: {rate * 100:.1f}%  [{health(rate)}]")
    hits = sum(1 for r in tail if r["cached_tokens"] > 0)
    print(f"命中轮占比: {hits}/{len(tail)}")

    if prices:
        total_no = sum(cost_nocache(r["input_tokens"], r["output_tokens"], prices) for r in rows) / 1e6
        total_ca = sum(cost_cached(r["input_tokens"], r["cached_tokens"], r["output_tokens"], prices) for r in rows) / 1e6
        print(f"\n按给定单价（每百万 token）: 无缓存 {total_no:.6f} / 显式缓存 {total_ca:.6f} / 差额 {total_no - total_ca:+.6f}")
        storage = 0.0
        if prices.get("storage"):
            prefix_tokens = max((r["cached_tokens"] for r in rows), default=0)
            storage = prefix_tokens * prices["storage"] * max(1.0, prices.get("hours", 1.0)) / 1e6
            print(f"存储费粗估: {storage:.6f}（按峰值缓存 {prefix_tokens} tokens × {max(1.0, prices.get('hours', 1.0)):.0f}h）")
        print(f"净收益粗略值: {total_no - total_ca - storage:+.6f}（单价为用户输入，非官方报价）")


def main() -> int:
    ap = argparse.ArgumentParser(description="实测 Responses 风格显式缓存命中")
    ap.add_argument("mode", choices=["session", "prefix"])
    ap.add_argument("--model", required=True, help="模型 ID 或接入点 ID（按服务方约定）")
    ap.add_argument("--base-url", default=os.environ.get("RESPONSES_BASE_URL", DEFAULT_BASE_URL),
                    help="Responses 端点根地址，例如 https://<provider>/v1")
    ap.add_argument("--api-key-env", default="RESPONSES_API_KEY",
                    help="存放凭证的环境变量名，默认 RESPONSES_API_KEY")
    ap.add_argument("--turns", type=int, default=6, help="session: 轮数；prefix: 复用次数")
    ap.add_argument("--seed-repeat", type=int, default=8, help="内置固定背景的段数，越大前缀越长")
    ap.add_argument("--prefix-file", help="prefix 模式的固定前缀文本")
    ap.add_argument("--max-output-tokens", type=int, default=None)
    ap.add_argument("--expire-at", type=int, default=None, help="UTC Unix 秒")
    ap.add_argument("--delay-ms", type=int, default=120)
    ap.add_argument("--timeout", type=int, default=180)
    ap.add_argument("--price-in", type=float, default=None, help="输入单价 / 百万 token")
    ap.add_argument("--price-cached", type=float, default=None, help="缓存输入单价 / 百万 token")
    ap.add_argument("--price-out", type=float, default=None, help="输出单价 / 百万 token")
    ap.add_argument("--price-storage", type=float, default=None, help="存储单价 / 百万 token / 小时")
    ap.add_argument("--hours", type=float, default=1.0)
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--json", action="store_true", help="输出机器可读结果")
    ap.add_argument("--fail-if-miss", action="store_true", help="第 2 轮起全未命中则退出码 3")
    ap.add_argument("--min-hit-rate", type=float, default=None,
                    help="链加权覆盖率低于该值则退出码 3（0-1，或 0-100），适合 CI")
    ap.add_argument("--save-payloads", default=None,
                    help="把每轮请求体写入该目录，可直接交给 cache_diff.py")
    args = ap.parse_args()

    args.turns = max(1, min(args.turns, 20))

    if args.dry_run:
        return dry_run(args)

    if not args.base_url:
        print("缺少端点：请用 --base-url 指定 Responses 端点根地址，或设置环境变量 RESPONSES_BASE_URL。",
              file=sys.stderr)
        return 2
    args.api_key = os.environ.get(args.api_key_env, "")
    if not args.api_key:
        print(f"缺少凭证：请设置环境变量 {args.api_key_env}（可用 --api-key-env 改），或先跑 --dry-run。",
              file=sys.stderr)
        return 2

    prices = None
    if args.price_in is not None and args.price_cached is not None and args.price_out is not None:
        prices = {"in": args.price_in, "cached": args.price_cached, "out": args.price_out,
                  "storage": args.price_storage, "hours": args.hours}

    rows: list[dict] = []
    try:
        if args.mode == "session":
            seed = build_seed(args.seed_repeat)
            prev = run_turn(args, seed, None, prefix=False, rows=rows, role="system")
            time.sleep(max(0, args.delay_ms) / 1000)
            for i in range(args.turns - 1):
                prev = run_turn(args, QUESTIONS[i % len(QUESTIONS)], prev, prefix=False, rows=rows)
                time.sleep(max(0, args.delay_ms) / 1000)
        else:
            prefix_text = read_prefix(args)
            warm = run_turn(args, prefix_text, None, prefix=True, rows=rows)
            if rows and rows[0]["output_tokens"] != 0:
                print("警告: 预热响应 output_tokens 不为 0，可能未按 prefix 语义执行。", file=sys.stderr)
            time.sleep(max(0, args.delay_ms) / 1000)
            for i in range(args.turns):
                run_turn(args, QUESTIONS[i % len(QUESTIONS)], warm, prefix=False, rows=rows)
                time.sleep(max(0, args.delay_ms) / 1000)
    except ProbeError as e:
        print(f"请求失败: {e}", file=sys.stderr)
        return 2

    if args.json:
        tail = rows[1:]
        tin = sum(r["input_tokens"] for r in tail) or 0
        tc = sum(r["cached_tokens"] for r in tail) or 0
        print(json.dumps({
            "mode": args.mode,
            "model": args.model,
            "turns": rows,
            "chain_coverage": round(tc / tin * 100, 2) if tin else 0.0,
            "health": health(tc / tin if tin else 0.0),
            "hit_turns": sum(1 for r in tail if r["cached_tokens"] > 0),
            "checked_turns": len(tail),
            "prices": prices,
        }, ensure_ascii=False, indent=2))
    else:
        print_table(rows, prices)

    tail = rows[1:]
    tin = sum(r["input_tokens"] for r in tail) or 0
    tc = sum(r["cached_tokens"] for r in tail) or 0
    rate = (tc / tin) if tin else 0.0

    if tail and all(r["cached_tokens"] == 0 for r in tail):
        print("\n未命中。按顺序核对：1) 输入是否达到模型门槛 2) 前缀是否混入动态内容 "
              "3) 是否每轮都带 caching 与紧邻上一轮 id 4) 首轮后是否改过 tools/thinking "
              "5) 是否误用 Chat 接口。可先跑 cache_doctor.py，再用 cache_diff.py 定位断点。",
              file=sys.stderr)
        if args.fail_if_miss:
            return 3

    if args.min_hit_rate is not None:
        threshold = args.min_hit_rate / 100 if args.min_hit_rate > 1 else args.min_hit_rate
        if rate < threshold:
            print(f"覆盖率 {rate * 100:.1f}% 低于阈值 {threshold * 100:.1f}%。", file=sys.stderr)
            return 3
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
