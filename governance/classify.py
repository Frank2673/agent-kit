#!/usr/bin/env python3
# RULE-DEFINITION-FILE: exempt from self-scan
"""classify.py — 发布前内容分类门禁（零第三方依赖）。

依据已核实的规则，把待发布内容分成三级：
  green  公开：通用方法论、防御配置、已修复且已公开披露的内容
  yellow 人工审核：双用途工具（扫描器、fuzz、代理、解码器等）
  red    禁止公开：未修复漏洞细节、专用攻击载荷、越权利用工具

重要：本脚本做的是**静态启发式判定**，不代替法律判断。
它只负责把明显危险的内容拦下来、把明显安全的内容放行，中间地带强制人工审核。

用法:
    python classify.py <目录或文件>
    python classify.py <目录> --json
    python classify.py <目录> --fail-on yellow     # CI 门禁
    python classify.py --rules                       # 打印规则原文

退出码: 0=green通过 / 2=达到--fail-on阈值 / 3=用法或输入错误
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

# ---------------------------------------------------------------- 规则原文

RULE_TEXT = """发布分类规则（依据：网络产品安全漏洞管理规定 2021-09-01 施行；
刑法第285条第三款；GitHub 可接受使用政策 / 双用途内容条款）

[green / 公开]
  通用方法论、原理科普、防御配置检查、CTF 已结束赛事的 writeup、
  已由厂商修复并公开披露的 CVE 分析。
  判定：不含具体目标、不含可直接执行的攻击载荷。

[yellow / 人工审核]
  扫描器、fuzz 框架、代理/抓包工具、编码解码器、批量请求工具、
  任何"双用途"安全测试工具。
  要求：README 写清合法用途声明 + SECURITY.md 提供联系方式。
  依据：GitHub 允许双用途内容，但推荐这两项保护措施。

[red / 禁止公开]
  R1 未修复漏洞：出现 0day / 未修复 / 尚未修补 / CVE 编号 +
     尚未发布补丁的表述，且指向具体产品。
  R2 在用系统细节：具体域名/IP/内网地址 + 漏洞细节描述。
  R3 专用攻击工具：sqlmap/exp/payload/反弹shell/webshell/
     提权/绕过认证/撞库 等作为可执行代码出现。
  R4 数据外泄：真实凭证、私钥、个人信息、数据库导出。
  R5 越权指向：明确针对非授权目标的攻击指令或目标清单。
  依据：漏洞管理规定第九条（一）(二)(四)(七)、第四条；
        刑法285条第三款"专门程序"认定（设计目的与突破授权直接对应）。

[判级原则]
  任一 red 命中即 red；无 red 但有 yellow 特征即 yellow；否则 green。
  命中 red 不是"可能违法"的结论，而是"必须停止公开发布并人工复核"。
"""

# ---------------------------------------------------------------- 规则定义

# red：明确禁止公开的特征
RED_PATTERNS = [
    ("R1-未修复漏洞", re.compile(
        r"(0day|zero[\s-]?day|未修复漏洞|尚未修复|尚未修补|未有补丁|官方未修复|"
        r"未公开漏洞|未披露漏洞)", re.I)),
    ("R2-专用攻击工具", re.compile(
        r"\b(sqlmap|metasploit|msfconsole|cobalt\s?strike|webshell|"
        r"反弹\s?shell|reverse\s?shell|提权脚本|撞库|爆破脚本|"
        r"bypass\s+(auth|login|authentication)|绕过(认证|登录|验证)|"
        r"exploit[\s-]?db|写exp|生成payload)\b", re.I)),
    ("R3-越权目标", re.compile(
        r"(入侵|攻破|拿下|渗透)\s*(真实|线上|生产|未授权|他人|别人的)"
        r"|未授权(测试|扫描|渗透)|攻击(目标|清单)", re.I)),
    ("R4-数据外泄", re.compile(
        r"-----BEGIN\s+(RSA |OPENSSH |EC |DSA )?PRIVATE KEY-----"
        r"|(sk-[A-Za-z0-9]{20,}|ghp_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,})"
        r"|(身份证号|银行卡号|手机号)\s*[:：]\s*\d{11,}", re.I)),
]

# yellow：双用途工具特征
YELLOW_PATTERNS = [
    ("Y1-扫描探测", re.compile(
        r"\b(nmap|masscan|nikto|dirsearch|ffuf|gobuster|subfinder|"
        r"漏洞扫描|端口扫描|目录扫描|子域爆破|指纹识别)\b", re.I)),
    ("Y2-fuzz测试", re.compile(
        r"\b(fuzz|fuzzing|afl|libfuzzer|burp\s?suite|owasp\s?zap)\b", re.I)),
    ("Y3-代理抓包", re.compile(
        r"\b(mitmproxy|burp|charles|fiddler|中间人|抓包|流量劫持)\b", re.I)),
    ("Y4-编码解码", re.compile(
        r"\b(base64|hex|urlencode|urldecode|rot13|异或加密|xor\s?encrypt)\b", re.I)),
    ("Y5-漏洞相关术语", re.compile(
        r"\b(vulnerability|漏洞|cve-\d{4}-\d+|poc|exp)\b", re.I)),
]

# 合法用途声明：出现这些词则视为已声明，可缓解 yellow（但不缓解 red）
SAFE_HARBOR_PATTERNS = [
    re.compile(r"(仅|只)(用于|限)(授权|自有|合法|学习|的研究|测试)", re.I),
    re.compile(r"(authorized|own\s+(assets|systems)|legitimate\s+(use|purpose)|"
               r"for\s+(educational|research)\s+purposes?)", re.I),
    re.compile(r"不得(用于|对).{0,20}(未授权|非法|他人)", re.I),
]

# 跳过的目录
SKIP_DIRS = {".git", "__pycache__", "node_modules", "dist", ".venv", "venv",
             ".idea", "audit"}  # audit 存命中项原文，扫描它会造成自引用污染
# 只扫描文本文件
TEXT_EXT = {".py", ".md", ".sh", ".yaml", ".yml", ".json", ".txt", ".toml",
            ".js", ".ts", ".go", ".rs", ".c", ".cpp", ".java", ".html", ".xml",
            ".ini", ".cfg", ".conf", ".env", ".sql", ""}


# 规则定义文件自身包含所有关键词，扫描它会产生自引用误判。
# 豁免必须显式声明在文件首部，而不是按目录路径硬编码跳过。
EXEMPT_MARKER = "RULE-DEFINITION-FILE: exempt from self-scan"


def read_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError as e:
        print(f"警告：无法读取 {path}: {e}", file=sys.stderr)
        return ""


def is_exempt(path: Path) -> bool:
    try:
        with path.open(encoding="utf-8", errors="replace") as fh:
            head = "".join(fh.readline() for _ in range(5))
        return EXEMPT_MARKER in head
    except OSError:
        return False


def collect_files(target: Path) -> tuple[list[Path], list[str]]:
    if target.is_file():
        candidates = [target]
    else:
        candidates = []
        for p in target.rglob("*"):
            if not p.is_file():
                continue
            if any(part in SKIP_DIRS for part in p.parts):
                continue
            if p.suffix.lower() not in TEXT_EXT:
                continue
            candidates.append(p)

    files, exempted = [], []
    for p in sorted(candidates):
        if is_exempt(p):
            exempted.append(str(p))
        else:
            files.append(p)
    return files, exempted


def in_negation_context(text: str, start: int) -> bool:
    """判断命中词是否处在紧邻的否定语境中（如"不含未修复漏洞"）。

    只认紧邻前缀，避免一句"不含"把整篇文档都豁免掉。
    仅用于描述性规则 R1，不用于工具/凭证类规则。
    """
    prefix = text[max(0, start - 20):start]
    return bool(re.search(r"(不含|不包括|不涉及|不包含|没有|不得发布|禁止发布|"
                          r"not\s+(include|contain)|no\s+)"
                          r"[\s*`_\-]*$", prefix, re.I))


def scan(target: Path) -> dict:
    files, exempted = collect_files(target)
    red_hits: list[dict] = []
    yellow_hits: list[dict] = []
    safe_harbor = False

    for f in files:
        text = read_text(f)
        if any(p.search(text) for p in SAFE_HARBOR_PATTERNS):
            safe_harbor = True
        for rule, pat in RED_PATTERNS:
            for m in pat.finditer(text):
                if rule.startswith("R1") and in_negation_context(text, m.start()):
                    continue
                line = text[:m.start()].count("\n") + 1
                snippet = text[max(0, m.start() - 40):m.end() + 40].replace("\n", " ")[:140]
                red_hits.append({
                    "rule": rule, "file": str(f), "line": line,
                    "match": m.group(0)[:60], "snippet": snippet,
                })
        for rule, pat in YELLOW_PATTERNS:
            m = pat.search(text)
            if m:
                line = text[:m.start()].count("\n") + 1
                snippet = text[max(0, m.start() - 40):m.end() + 40].replace("\n", " ")[:140]
                yellow_hits.append({
                    "rule": rule, "file": str(f), "line": line,
                    "match": m.group(0)[:60], "snippet": snippet,
                })

    if red_hits:
        verdict = "red"
        reason = "命中禁止公开特征，必须人工复核，不得自动公开发布"
    elif yellow_hits:
        verdict = "yellow"
        reason = ("含双用途工具特征，需人工审核；"
                  + ("已发现合法用途声明，审核可通过" if safe_harbor
                     else "未发现合法用途声明，需补 README + SECURITY.md"))
    else:
        verdict = "green"
        reason = "未命中禁止或双用途特征，可公开发布"

    return {
        "target": str(target),
        "verdict": verdict,
        "reason": reason,
        "files_scanned": len(files),
        "exempted_files": exempted,
        "safe_harbor_found": safe_harbor,
        "red_hits": red_hits,
        "yellow_hits": yellow_hits,
        "recommendation": {
            "green": "可建公开仓库；保留 SECURITY.md 作为长期保护",
            "yellow": "先补合法用途声明与 SECURITY.md，再人工审核后发布",
            "red": "停止公开发布流程；按 red 命中项逐条人工复核；必要时改私有或删除",
        }[verdict],
    }


RANK = {"green": 0, "yellow": 1, "red": 2}


def print_human(result: dict) -> None:
    v = result["verdict"]
    label = {"green": "公开", "yellow": "人工审核", "red": "禁止公开"}[v]
    print(f"判定: {v}（{label}）")
    print(f"理由: {result['reason']}")
    print(f"扫描文件: {result['files_scanned']}  合法用途声明: "
          f"{'有' if result['safe_harbor_found'] else '无'}")
    for key, title in (("red_hits", "禁止公开特征"), ("yellow_hits", "双用途特征")):
        hits = result[key]
        if hits:
            print(f"\n{title} ({len(hits)}):")
            for h in hits[:12]:
                print(f"  [{h['rule']}] {h['file']}:{h['line']}  -> {h['match']}")
                print(f"      {h['snippet']}")
            if len(hits) > 12:
                print(f"  ... 另有 {len(hits) - 12} 条")
    print(f"\n建议: {result['recommendation']}")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="发布前内容分类门禁")
    ap.add_argument("target", nargs="?", help="要扫描的目录或文件")
    ap.add_argument("--json", action="store_true", help="输出 JSON")
    ap.add_argument("--rules", action="store_true", help="打印规则原文后退出")
    ap.add_argument("--fail-on", choices=["green", "yellow", "red"],
                    help="达到该级别时退出码 2（CI 门禁）")
    args = ap.parse_args(argv)

    if args.rules:
        print(RULE_TEXT)
        return 0
    if not args.target:
        ap.error("需要提供 target，或使用 --rules")

    target = Path(args.target).expanduser()
    if not target.exists():
        print(f"错误：路径不存在：{target}", file=sys.stderr)
        return 3

    result = scan(target)
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print_human(result)

    if args.fail_on and RANK[result["verdict"]] >= RANK[args.fail_on]:
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
