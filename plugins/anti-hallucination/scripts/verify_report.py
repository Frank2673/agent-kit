#!/usr/bin/env python3
"""核验记录审计器：检查裁定标签、证据链、置信度、来源独立性、未证实隔离。

退出码：0=按 --fail-on 阈值通过 / 2=发现问题 / 3=用法错误。
"""

import argparse
import json
import re
import sys
from pathlib import Path

EXIT_OK = 0
EXIT_ISSUE = 2
EXIT_USAGE = 3

VALID_VERDICTS = {"属实", "部分属实", "失实", "误导", "无法核实"}
VALID_CONFIDENCE = {"高", "中高", "中", "低", "未证实"}
VALID_CITATION_STATUS = {"verified", "mismatch", "bad-doi", "not-found", "retracted"}
SEVERITY_RANK = {"低": 1, "中": 2, "高": 3}
FAIL_RANK = {"high": 3, "medium": 2, "low": 1, "none": 0}
CITATION_RE = re.compile(r"\[S\d+\]")
SENTENCE_SPLIT = re.compile(r"(?<=[。！？!?；;\n])")
HEDGES = ("可能", "据称", "未证实", "尚无法", "疑似", "待核实", "无法核实", "未能证实", "不确定", "存疑", "有报道称", "据", "或许", "估计")

RULES_TEXT = """verify_report 审计规则
必填字段（每个断言）：
  verdict：属实 / 部分属实 / 失实 / 误导 / 无法核实（可带方括号）
  evidence：证据链数组，每项含 source_id（和可选 quote）
  confidence：高 / 中高 / 中 / 低 / 未证实
  independent：布尔值；strict 核验下 verdict=属实/部分属实 时必须为 true
可选字段：unverified（布尔）、conflicting_sources（数组）、conflict_handling（含「并列」）、
  citation_status（verified/mismatch/bad-doi/not-found/retracted）、independent_sources（数量）
顶层可选：sources（来源清单，用于校验 source_id）、answer（最终回答）、strict（严格档，逐句引用）、
  unverified_isolated（未证实项是否单独隔离）

问题严重度：
  高：缺裁定标签/标签非法、证据链为空、source_id 不存在、未证实内容被写成事实、
      未证实项未隔离、属实/部分属实但独立性不足、严格档句子缺 [S0] 引用
  中：缺置信度/置信度非法、独立性与裁定冲突、多源冲突未并列、
      citation_status 非法、置信度与证据强度明显不符
  低：证据缺原文片段
特殊情形：answer 精确等于 INSUFFICIENT_CONTEXT 时跳过逐句引用检查。
退出码：--fail-on high（默认）只统计高；medium 统计中+高；low 统计全部；none 恒为 0。"""


class UsageError(Exception):
    pass


def read_report(path):
    p = Path(path)
    if not p.exists():
        raise UsageError("错误：文件不存在：{}".format(path))
    if not p.is_file():
        raise UsageError("错误：路径不是普通文件：{}".format(path))
    try:
        raw = p.read_bytes()
    except OSError as exc:
        raise UsageError("错误：读取文件失败：{}".format(exc))
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        try:
            text = raw.decode("gb18030")
        except UnicodeDecodeError:
            raise UsageError("错误：输入文件编码无法识别，请使用 UTF-8 编码的 JSON。")
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise UsageError("错误：JSON 解析失败（第 {} 行第 {} 列）：{}".format(exc.lineno, exc.colno, exc.msg))

    if isinstance(data, list):
        data = {"claims": data}
    if not isinstance(data, dict):
        raise UsageError("错误：核验记录必须是 JSON 对象或断言数组。")
    if "claims" not in data:
        raise UsageError("错误：核验记录缺少 claims 字段。")
    if not isinstance(data["claims"], list):
        raise UsageError("错误：claims 必须是数组。")
    if "sources" in data and not isinstance(data["sources"], list):
        raise UsageError("错误：sources 必须是数组。")
    if "answer" in data and not isinstance(data["answer"], str):
        raise UsageError("错误：answer 必须是字符串。")
    return data


def normalize(value):
    if not isinstance(value, str):
        return ""
    return value.strip().strip("[]【】 ")


def split_sentences(text):
    return [s.strip() for s in SENTENCE_SPLIT.split(text) if s.strip()]


def sentence_has_hedge(sentence):
    return any(word in sentence for word in HEDGES)


def audit_claim(claim, source_ids, strict, issues, index):
    if not isinstance(claim, dict):
        issues.append({
            "claim_id": "C{}".format(index), "severity": "高", "code": "BAD_CLAIM_TYPE",
            "message": "第 {} 个断言不是对象，无法审计。".format(index),
        })
        return None

    cid = str(claim.get("id") or "C{}".format(index))
    verdict = normalize(claim.get("verdict"))

    def add(severity, code, message):
        issues.append({"claim_id": cid, "severity": severity, "code": code, "message": message})

    if not verdict:
        add("高", "MISSING_VERDICT", "缺少裁定标签。")
    elif verdict not in VALID_VERDICTS:
        add("高", "BAD_VERDICT", "裁定标签「{}」非法，应为：{}。".format(verdict, "/".join(sorted(VALID_VERDICTS))))

    evidence = claim.get("evidence")
    if not isinstance(evidence, list) or not evidence:
        add("高", "NO_EVIDENCE", "证据链为空，无法支持任何裁定。")
    else:
        for j, item in enumerate(evidence):
            if not isinstance(item, dict):
                add("高", "BAD_EVIDENCE", "第 {} 条证据不是对象。".format(j + 1))
                continue
            sid = str(item.get("source_id") or "")
            if not sid:
                add("高", "NO_SOURCE_ID", "第 {} 条证据缺少 source_id。".format(j + 1))
            elif source_ids is not None and sid not in source_ids:
                add("高", "UNKNOWN_SOURCE", "证据引用了不存在的来源 {}。".format(sid))
            if not item.get("quote"):
                add("低", "NO_QUOTE", "第 {} 条证据缺少原文片段，不便复核。".format(j + 1))

    confidence = normalize(claim.get("confidence"))
    if not confidence:
        add("中", "MISSING_CONFIDENCE", "缺少置信度标记。")
    elif confidence not in VALID_CONFIDENCE:
        add("中", "BAD_CONFIDENCE", "置信度「{}」非法，应为高/中高/中/低/未证实。".format(confidence))
    elif confidence == "未证实" and verdict in ("属实", "部分属实"):
        add("高", "CONFIDENCE_CONFLICT", "置信度为未证实，却给出 {} 裁定。".format(verdict))
    elif confidence == "高" and verdict == "无法核实":
        add("高", "CONFIDENCE_CONFLICT", "裁定无法核实却标记高置信度。")

    independent = claim.get("independent")
    if independent is None:
        add("中", "NO_INDEPENDENCE", "未标注来源是否相互独立。")
    elif independent is True and verdict in ("属实", "部分属实"):
        count = claim.get("independent_sources")
        if isinstance(count, int) and count < 2:
            add("高", "INDEPENDENCE_CONFLICT", "标记独立但独立来源只有 {} 个。".format(count))
    elif independent is False and verdict in ("属实", "部分属实"):
        add("高", "INDEPENDENCE_CONFLICT", "来源不独立，不能裁定为 {}。".format(verdict))

    if verdict == "无法核实" and claim.get("unverified") is not True:
        add("中", "UNVERIFIED_FLAG_MISMATCH", "裁定为无法核实，但未设置 unverified=true。")
    if claim.get("unverified") is True and verdict in ("属实", "部分属实"):
        add("中", "UNVERIFIED_FLAG_MISMATCH", "标记未证实却给出 {} 裁定。".format(verdict))

    conflicting = claim.get("conflicting_sources")
    if isinstance(conflicting, list) and len(conflicting) >= 2:
        handling = str(claim.get("conflict_handling") or "")
        if "并列" not in handling and "parallel" not in handling.lower():
            add("中", "CONFLICT_NOT_PARALLEL", "存在多源冲突但未按「并列」呈现，不得自行择一。")

    status = claim.get("citation_status")
    if status is not None and str(status).lower() not in VALID_CITATION_STATUS:
        add("中", "BAD_CITATION_STATUS", "引文状态「{}」非法。".format(status))

    if strict and verdict in ("属实", "部分属实") and isinstance(confidence, str):
        if confidence in ("低", "未证实"):
            add("中", "WEAK_CONFIDENCE", "严格档下置信度为「{}」，不足以支持肯定裁定。".format(confidence))

    return {"id": cid, "verdict": verdict or "缺失", "confidence": confidence or "缺失"}


def audit_answer(answer, claims, strict, issues):
    if not answer or not answer.strip():
        return
    if answer.strip() == "INSUFFICIENT_CONTEXT":
        return
    if strict:
        for i, sentence in enumerate(split_sentences(answer), start=1):
            if not CITATION_RE.search(sentence):
                issues.append({
                    "claim_id": "ANSWER", "severity": "高", "code": "MISSING_CITATION",
                    "message": "回答第 {} 句缺少 [S0] 形式引用：{}".format(i, sentence[:60]),
                })

    unverified_claims = [c for c in claims if isinstance(c, dict) and (
        c.get("unverified") is True or normalize(c.get("verdict")) == "无法核实"
    )]
    for claim in unverified_claims:
        text = str(claim.get("text") or "").strip()
        if len(text) < 6:
            continue
        key = text[:min(18, len(text))]
        for sentence in split_sentences(answer):
            if key in sentence and not sentence_has_hedge(sentence):
                issues.append({
                    "claim_id": str(claim.get("id") or "未编号"), "severity": "高", "code": "UNVERIFIED_AS_FACT",
                    "message": "未证实内容被写成事实：{}".format(sentence[:80]),
                })
                break


def print_rules(as_json):
    if as_json:
        print(json.dumps({"tool": "verify_report", "dry_run": True, "rules": RULES_TEXT}, ensure_ascii=False, indent=2))
    else:
        print(RULES_TEXT)
    return EXIT_OK


def main(argv=None):
    parser = argparse.ArgumentParser(description="审计核验记录是否完整、是否存在幻觉风险")
    parser.add_argument("path", nargs="?", help="核验记录 JSON 文件")
    parser.add_argument("--json", action="store_true", help="输出 JSON")
    parser.add_argument("--dry-run", action="store_true", help="打印审计规则，不读取输入")
    parser.add_argument("--fail-on", choices=["high", "medium", "low", "none"], default="high",
                        help="触发退出码 2 的最低严重度（默认 high）")
    args = parser.parse_args(argv)

    if args.dry_run:
        return print_rules(args.json)
    if not args.path:
        raise UsageError("错误：请提供核验记录 JSON 文件路径，或使用 --dry-run 查看规则。")

    data = read_report(args.path)
    claims = data["claims"]
    sources = data.get("sources")
    source_ids = None
    if sources is not None:
        source_ids = set()
        for source in sources:
            if isinstance(source, dict) and source.get("id") is not None:
                source_ids.add(str(source["id"]))

    issues = []
    claim_results = []
    for i, claim in enumerate(claims, start=1):
        result = audit_claim(claim, source_ids, bool(data.get("strict")), issues, i)
        if result:
            claim_results.append(result)

    has_unverified = any(
        isinstance(c, dict) and (c.get("unverified") is True or normalize(c.get("verdict")) == "无法核实")
        for c in claims
    )
    if has_unverified and data.get("unverified_isolated") is not True:
        issues.append({
            "claim_id": "GLOBAL", "severity": "高", "code": "UNVERIFIED_NOT_ISOLATED",
            "message": "存在未证实项，但未设置 unverified_isolated=true 单独隔离。",
        })
    if data.get("strict") and sources is not None and len(sources) == 0:
        issues.append({
            "claim_id": "GLOBAL", "severity": "中", "code": "NO_SOURCES",
            "message": "严格档要求逐句引用，但来源清单为空。",
        })

    audit_answer(data.get("answer"), claims, bool(data.get("strict")), issues)

    by_severity = {level: sum(1 for x in issues if x["severity"] == level) for level in ("高", "中", "低")}
    threshold = FAIL_RANK[args.fail_on]
    failed = any(SEVERITY_RANK[x["severity"]] >= threshold for x in issues) if threshold else False
    result = {
        "tool": "verify_report",
        "fail_on": args.fail_on,
        "notice": "本脚本只检查记录完整性和幻觉风险模式，不验证证据真实性。",
        "summary": {
            "claims": len(claims),
            "issues": len(issues),
            "by_severity": by_severity,
            "passed": not failed,
        },
        "claim_results": claim_results,
        "issues": issues,
    }
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print("断言 {} 个，问题 {} 个（高 {} / 中 {} / 低 {}）".format(
            len(claims), len(issues), by_severity["高"], by_severity["中"], by_severity["低"]
        ))
        for issue in issues:
            print("  [{}] {} - {}：{}".format(
                issue["severity"], issue["claim_id"], issue["code"], issue["message"]
            ))
        print("结论：{}（--fail-on {}）".format("未通过" if failed else "通过", args.fail_on))
    return EXIT_ISSUE if failed else EXIT_OK


if __name__ == "__main__":
    try:
        sys.exit(main())
    except UsageError as exc:
        print(str(exc), file=sys.stderr)
        sys.exit(EXIT_USAGE)
