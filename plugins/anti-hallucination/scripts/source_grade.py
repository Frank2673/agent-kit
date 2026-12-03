#!/usr/bin/env python3
"""来源分级器：按层级、独立性、时效、利益冲突给来源打分。

退出码：0=全部通过 / 2=发现问题（低分级、独立性不足等） / 3=用法错误。
输入是 JSON 数组，每项至少含 url/title/type/date 中的若干字段。
"""

import argparse
import datetime as dt
import json
import re
import sys
from pathlib import Path

EXIT_OK = 0
EXIT_ISSUE = 2
EXIT_USAGE = 3

TIER_MAP = {
    "一手原始": ("一手原始", 40, "A"),
    "primary": ("一手原始", 40, "A"),
    "official": ("一手原始", 40, "A"),
    "official_docs": ("一手原始", 40, "A"),
    "官方文档": ("一手原始", 40, "A"),
    "repo": ("一手原始", 40, "A"),
    "github": ("一手原始", 40, "A"),
    "权威机构": ("权威机构/同行评审", 32, "B"),
    "同行评审": ("权威机构/同行评审", 32, "B"),
    "authoritative": ("权威机构/同行评审", 32, "B"),
    "peer_reviewed": ("权威机构/同行评审", 32, "B"),
    "academic": ("权威机构/同行评审", 32, "B"),
    "主流二手": ("主流二手", 22, "C"),
    "mainstream_secondary": ("主流二手", 22, "C"),
    "independent_media": ("主流二手", 22, "C"),
    "media": ("主流二手", 22, "C"),
    "主流媒体": ("主流二手", 22, "C"),
    "个人匿名": ("个人/匿名", 10, "D"),
    "personal": ("个人/匿名", 10, "D"),
    "anonymous": ("个人/匿名", 10, "D"),
    "blog": ("个人/匿名", 10, "D"),
    "personal_blog": ("个人/匿名", 10, "D"),
    "论坛": ("个人/匿名", 10, "D"),
    "wiki": ("个人/匿名", 10, "D"),
}

URL_HINTS = [
    (re.compile(r"(^|\.)(doi\.org|nature\.com|science\.org|cell\.com|pubmed\.ncbi\.nlm\.nih\.gov|arxiv\.org)($|/)", re.I), "一手原始"),
    (re.compile(r"(^|\.)(gov\.cn|edu\.cn|ac\.cn|who\.int|un\.org|oecd\.org|imf\.org|worldbank\.org|cncf\.io|linuxfoundation\.org|ietf\.org|iso\.org)($|/)", re.I), "权威机构"),
    (re.compile(r"(^|\.)(docs|developer|developers|api|reference)\.[a-z0-9-]+\.(com|org|cn|io|net)($|/)", re.I), "权威机构"),
    (re.compile(r"(^|\.)(reuters\.com|apnews\.com|bbc\.com|xinhuanet\.com|people\.com\.cn|thepaper\.cn|caixin\.com|theregister\.com|helpnetsecurity\.com|zdnet\.com|techcrunch\.com|wired\.com|arstechnica\.com)($|/)", re.I), "主流二手"),
]

COI_MAP = {
    "none": (15, "无"),
    "无": (15, "无"),
    "无利益冲突": (15, "无"),
    "disclosed": (8, "已披露"),
    "已披露": (8, "已披露"),
    "suspected": (0, "疑似"),
    "疑似": (0, "疑似"),
    "high": (0, "高"),
    "高": (0, "高"),
}

DATE_PATTERNS = [
    re.compile(r"^(20\d{2})-(\d{1,2})-(\d{1,2})$"),
    re.compile(r"^(20\d{2})/(\d{1,2})/(\d{1,2})$"),
    re.compile(r"^(20\d{2})年\s*(\d{1,2})月\s*(\d{1,2})日?$"),
]
YEAR_ONLY = re.compile(r"^(20\d{2})$")

RULES_TEXT = """来源分级规则（总分 0-100）
1. 层级分（0-40）：一手原始=40；权威机构/同行评审=32；主流二手=22；个人匿名=10；未知=8。
   type 支持常见别名（official/official_docs/官方文档/github、authoritative/peer_reviewed/academic、
   independent_media/media、personal/blog/wiki 等），匹配不区分大小写。
   type 缺失或无法识别时按 URL 域名推断：doi/arxiv/nature 等→一手，docs./developer./api. 子域、
   gov.cn/edu.cn/cncf.io 等→权威机构，主流媒体域名→主流二手；仍无法推断才按「未知」并标记问题。
2. 独立性分（0-20）：is_reprint=true 或 reprint_of / derived_from 非空 => 0（转载不算独立）；
   与另一来源共享 content_hash / story_id / 同一机构+同标题 => 组内第一条 20，其余 0；
   无 publisher/organization 字段 => 8 并标记「独立性无法判定」；其余 => 20。
3. 时效分（0-25）：距今天 <=1 年=25；<=3 年=18；<=5 年=10；>5 年=4；日期缺失=6；未来日期=0。
   只有年份时按当年 1 月 1 日估算并标记。
4. 利益冲突分（0-15）：无=15；已披露=8；疑似/高=0；缺失=10 并标记。
等级：A>=80，B>=65，C>=50，D>=35，E<35。
可用性：A/B 可单独作证；C 必须交叉验证；D/E 不得作为结论依据。
严格核验要求至少 2 个相互独立来源（独立性分=20 的来源）。
退出码：出现 D/E、独立性不足 2 个、疑似/高利益冲突、日期缺失或过期、类型或独立性无法判定时返回 2。"""


class UsageError(Exception):
    pass


def read_sources(path):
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
    if not isinstance(data, list):
        raise UsageError("错误：输入 JSON 必须是数组，例如 [{\"url\": \"...\", \"type\": \"一手原始\"}]。")
    if not data:
        raise UsageError("错误：来源数组为空，没有可分级的数据。")
    for i, item in enumerate(data):
        if not isinstance(item, dict):
            raise UsageError("错误：第 {} 项必须是 JSON 对象。".format(i + 1))
    return data


def normalize_type(item):
    raw = item.get("type")
    if isinstance(raw, str) and raw.strip().lower() in TIER_MAP:
        key = raw.strip().lower()
        return TIER_MAP[key]
    url = item.get("url") if isinstance(item.get("url"), str) else ""
    for pattern, hint in URL_HINTS:
        if pattern.search(url):
            return TIER_MAP[hint]
    return ("未知", 8, "E")


def parse_date(value, today):
    if not isinstance(value, str) or not value.strip():
        return None, "日期缺失"
    raw = value.strip()
    for pattern in DATE_PATTERNS:
        m = pattern.match(raw)
        if m:
            try:
                return dt.date(int(m.group(1)), int(m.group(2)), int(m.group(3))), None
            except ValueError:
                return None, "日期无效：{}".format(raw)
    m = YEAR_ONLY.match(raw)
    if m:
        return dt.date(int(m.group(1)), 1, 1), "仅有年份，按当年 1 月 1 日估算"
    return None, "日期格式无法识别：{}".format(raw)


def timeliness_score(parsed, today):
    if parsed is None:
        return 6
    days = (today - parsed).days
    if days < 0:
        return 0
    if days <= 365:
        return 25
    if days <= 1095:
        return 18
    if days <= 1825:
        return 10
    return 4


def coi_score(value):
    if value is None:
        return 10, "利益冲突未声明"
    key = value.strip().lower() if isinstance(value, str) else str(value)
    if key in COI_MAP:
        score, label = COI_MAP[key]
        if score == 0:
            return score, "存在{}利益冲突".format(label)
        return score, None
    return 10, "利益冲突字段无法识别：{}".format(value)


def duplicate_keys(items):
    groups = {}
    for i, item in enumerate(items):
        key = None
        for field in ("content_hash", "story_id"):
            value = item.get(field)
            if isinstance(value, str) and value.strip():
                key = "{}:{}".format(field, value.strip())
                break
        if key is None:
            publisher = item.get("publisher") or item.get("organization") or item.get("author")
            title = item.get("title")
            if isinstance(publisher, str) and publisher.strip() and isinstance(title, str) and title.strip():
                key = "group:{}|{}".format(publisher.strip().lower(), title.strip().lower())
        if key:
            groups.setdefault(key, []).append(i)
    return groups


def grade_of(total):
    for label, threshold in (("A", 80), ("B", 65), ("C", 50), ("D", 35)):
        if total >= threshold:
            return label
    return "E"


def usable_of(grade):
    if grade in ("A", "B"):
        return "可单独作证"
    if grade == "C":
        return "必须交叉验证"
    return "不可作为结论依据"


def grade_sources(items):
    today = dt.date.today()
    groups = duplicate_keys(items)
    seen_group = set()
    graded = []
    global_issues = []

    for i, item in enumerate(items):
        flags = []
        tier_label, tier_score, _tier_grade = normalize_type(item)
        if tier_label == "未知":
            flags.append("来源类型未知，无法按域名推断层级")

        parsed, date_note = parse_date(item.get("date"), today)
        date_score = timeliness_score(parsed, today)
        if date_note:
            flags.append(date_note)
        if parsed and (today - parsed).days > 1825:
            flags.append("来源超过 5 年，疑似「过时为真」")

        coi_raw = item.get("conflict_of_interest")
        coi_score_value, coi_note = coi_score(coi_raw)
        if coi_note:
            flags.append(coi_note)

        derived = item.get("reprint_of") or item.get("derived_from")
        if item.get("is_reprint") is True or (isinstance(derived, str) and derived.strip()):
            ind_score = 0
            flags.append("转载来源不算独立证据")
        else:
            group_key = None
            for key, indexes in groups.items():
                if i in indexes:
                    group_key = key
                    break
            if group_key and group_key in seen_group:
                ind_score = 0
                flags.append("与其他来源共享 {}，判为非独立副本".format(group_key.split(":", 1)[0]))
            elif not (isinstance(item.get("publisher"), str) and item["publisher"].strip()) and not (
                isinstance(item.get("organization"), str) and item["organization"].strip()
            ):
                ind_score = 8
                flags.append("缺少发布机构信息，独立性无法判定")
            else:
                ind_score = 20
                if group_key:
                    seen_group.add(group_key)

        total = tier_score + ind_score + date_score + coi_score_value
        grade = grade_of(total)
        graded.append(
            {
                "id": item.get("id") or "S{}".format(i),
                "url": item.get("url") or "",
                "title": item.get("title") or "",
                "tier": tier_label,
                "grade": grade,
                "total": total,
                "score_breakdown": {
                    "层级": tier_score,
                    "独立性": ind_score,
                    "时效": date_score,
                    "利益冲突": coi_score_value,
                },
                "independent": ind_score == 20,
                "usable": usable_of(grade),
                "date_parsed": parsed.isoformat() if parsed else None,
                "flags": flags,
            }
        )

    independent_sources = [g for g in graded if g["independent"]]
    if len(independent_sources) < 2:
        global_issues.append("相互独立来源只有 {} 个，严格核验要求至少 2 个".format(len(independent_sources)))

    problem = (
        any(g["grade"] in ("D", "E") for g in graded)
        or len(independent_sources) < 2
        or any("利益冲突" in f and ("存在" in f or "无法识别" in f) for g in graded for f in g["flags"])
        or any("日期缺失" in f or "日期格式无法识别" in f or "日期无效" in f for g in graded for f in g["flags"])
        or any("来源类型未知" in f for g in graded for f in g["flags"])
        or any("独立性无法判定" in f for g in graded for f in g["flags"])
    )

    summary = {
        "total": len(graded),
        "by_grade": {g: sum(1 for x in graded if x["grade"] == g) for g in ("A", "B", "C", "D", "E")},
        "independent_count": len(independent_sources),
        "independent_pair_satisfied": len(independent_sources) >= 2,
        "issues": global_issues,
    }
    return summary, graded, problem


def print_rules(as_json):
    if as_json:
        print(json.dumps({
            "tool": "source_grade",
            "dry_run": True,
            "rules": RULES_TEXT,
            "tier_map": {k: v[1] for k, v in TIER_MAP.items()},
        }, ensure_ascii=False, indent=2))
    else:
        print(RULES_TEXT)
    return EXIT_OK


def print_human(summary, graded):
    print("{:<6} {:<6} {:<6} {:<18} {:<14} {}".format("ID", "等级", "总分", "层级", "可用性", "独立"))
    for g in graded:
        print("{:<6} {:<6} {:<6} {:<18} {:<14} {}".format(
            str(g["id"]), g["grade"], str(g["total"]), g["tier"], g["usable"], "是" if g["independent"] else "否"
        ))
        parts = ["{}={}".format(k, v) for k, v in g["score_breakdown"].items()]
        print("       计分：{}".format("，".join(parts)))
        for flag in g["flags"]:
            print("       标记：{}".format(flag))
    print("\n独立来源 {} 个：{}".format(
        summary["independent_count"], "满足至少 2 个要求" if summary["independent_pair_satisfied"] else "不满足至少 2 个要求"
    ))
    for issue in summary["issues"]:
        print("问题：{}".format(issue))


def main(argv=None):
    parser = argparse.ArgumentParser(description="来源分级：层级 + 独立性 + 时效 + 利益冲突")
    parser.add_argument("path", nargs="?", help="来源清单 JSON 数组文件")
    parser.add_argument("--json", action="store_true", help="输出 JSON")
    parser.add_argument("--dry-run", action="store_true", help="打印判定规则，不读取输入")
    args = parser.parse_args(argv)

    if args.dry_run:
        return print_rules(args.json)
    if not args.path:
        raise UsageError("错误：请提供来源 JSON 文件路径，或使用 --dry-run 查看规则。")

    items = read_sources(args.path)
    summary, graded, problem = grade_sources(items)
    result = {
        "tool": "source_grade",
        "notice": "分级只反映来源质量，不等于断言属实；转载不算独立来源。",
        "summary": summary,
        "graded": graded,
    }
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print_human(summary, graded)
    return EXIT_ISSUE if problem else EXIT_OK


if __name__ == "__main__":
    try:
        sys.exit(main())
    except UsageError as exc:
        print(str(exc), file=sys.stderr)
        sys.exit(EXIT_USAGE)
