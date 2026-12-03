#!/usr/bin/env python3
"""高风险断言启发式扫描器。

只标记「值得查证」的句子，不做任何真实检索或验证。
退出码：0=未发现需查证项 / 2=发现中高风险断言 / 3=用法错误。
"""

import argparse
import json
import re
import sys
from pathlib import Path

EXIT_OK = 0
EXIT_ISSUE = 2
EXIT_USAGE = 3

# (key, 中文标签, 正则, 权重, 建议核查问题)
RULES = [
    (
        "citation",
        "引用",
        re.compile(r"[“\"『][^”\"』\n]{4,}[”\"』]|《[^》\n]{2,40}》|\b10\.\d{4,9}/\S+|\barXiv:\d{4}\.\d{4,5}\b|\[\d{1,3}\]"),
        3,
        "引文原文、作者、题名与出处能否定位到一手材料？状态属于 verified/mismatch/bad-doi/not-found/retracted 中的哪一种？",
    ),
    (
        "cause",
        "因果词",
        re.compile(r"因为|由于|导致|致使|造成|使得|因此|之所以|原因是|原因在于|归因于|源于|源自|归咎于|意味着|证明|表明|直接推动"),
        3,
        "是否有机制证据排除「相关不等于因果」？是否存在对照、反例或共同原因？",
    ),
    (
        "url",
        "URL",
        re.compile(r"https?://[^\s，。；、）】\"“”]+|www\.[A-Za-z0-9.-]+\.[A-Za-z]{2,}"),
        3,
        "链接是否真实可达？打开后页面是否包含所声称的内容？是否为转载而非原始发布？",
    ),
    (
        "number",
        "数字",
        re.compile(r"(?<!\d)\d+(?:\.\d+)?\s*(?:%|％|个百分点|亿元|万元|亿美元|亿|万|千|元|美元|人|次|倍|位|项|件|例)(?!\d)|(?<![\d.])\d{2,}(?:\.\d+)?(?![\d.])"),
        2,
        "数字的原始出处、统计口径、单位和时点分别是什么？是否被截断或换了分母？",
    ),
    (
        "date",
        "日期时间",
        re.compile(r"\d{4}\s*年\s*\d{1,2}\s*月(?:\s*\d{1,2}\s*日)?|\d{4}-\d{1,2}-\d{1,2}|\d{4}\s*年(?:底|初|度)|(?:第[一二三四1234]季度)|(?:19|20)\d{2}\s*[-—~至]\s*(?:19|20)\d{2}"),
        2,
        "日期是否有公告、日志或发布页等原始记录佐证？是发布日还是生效日？",
    ),
    (
        "attribution",
        "归因",
        re.compile(r"(?:据|按|根据|引自|援引)[^，。；;\n]{1,24}(?:称|报道|透露|表示|指出|显示|数据|报告|研究|声明|消息)|(?:据|根据|按)[^，。；;\n]{1,12}(?:报告|数据|统计|研究|消息|声明|报道)|[^，。；;\n]{2,12}(?:表示|指出|声称|透露|回忆|写道)"),
        2,
        "被引述方是否真的说过这句话？原文与上下文能否找到？转述是否改变了限定条件？",
    ),
    (
        "person",
        "人名",
        re.compile(r"[赵钱孙李周吴郑王冯陈褚卫蒋沈韩杨朱秦尤许何吕施张孔曹严华金魏陶姜谢邹喻柏水窦章][\u4e00-\u9fa5]{1,2}(?=[\s，。、；:：]|表示|称|指出|说|写道)|\b[A-Z][a-z]+ [A-Z][a-z]+\b"),
        2,
        "人名、职务与所属机构是否有权威来源确认？是否存在同名混淆或旧职务被当成现任？",
    ),
    (
        "event",
        "事件",
        re.compile(r"发布|生效|通过|获准|批准|宣布|上线|下线|收购|任命|获奖|死亡|辞职|立案|开庭|签署"),
        1,
        "事件的主体、时间与结果是否有两个相互独立的来源交叉验证？",
    ),
    (
        "definition",
        "定义",
        re.compile(r"是指|定义为|指的是|称为|亦即|等同于"),
        1,
        "该定义出自哪份权威规范？是否存在不同口径或已过期版本？",
    ),
]

TYPE_PRIORITY = [
    ("citation", "[引用]"),
    ("attribution", "[归因]"),
    ("definition", "[定义]"),
    ("cause", "[数据]"),
    ("number", "[数据]"),
    ("date", "[数据]"),
    ("event", "[事件]"),
    ("person", "[事件]"),
]

SENTENCE_SPLIT = re.compile(r"(?<=[。！？!?；;\n])")


class UsageError(Exception):
    """输入或参数错误，退出码 3。"""


def read_text(path):
    p = Path(path)
    if not p.exists():
        raise UsageError("错误：文件不存在：{}".format(path))
    if not p.is_file():
        raise UsageError("错误：路径不是普通文件：{}".format(path))
    try:
        raw = p.read_bytes()
    except OSError as exc:
        raise UsageError("错误：读取文件失败：{}".format(exc))
    for enc in ("utf-8-sig", "utf-8", "gb18030", "gbk"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    raise UsageError("错误：文件编码无法识别（已尝试 utf-8、gb18030、gbk），请转存为 UTF-8 后重试。")


def split_sentences(text):
    parts = SENTENCE_SPLIT.split(text)
    return [p.strip() for p in parts if p.strip()]


def scan(text):
    sentences = split_sentences(text)
    claims = []
    seen_question = set()
    for idx, sentence in enumerate(sentences, start=1):
        signals = []
        for key, label, pattern, weight, question in RULES:
            matches = [m.group(0) for m in pattern.finditer(sentence)]
            if not matches:
                continue
            unique = []
            for match in matches:
                if match not in unique:
                    unique.append(match)
            signals.append(
                {
                    "kind": label,
                    "key": key,
                    "matches": unique[:5],
                    "weight": weight,
                    "question": question,
                }
            )
            if question not in seen_question:
                seen_question.add(question)
        if not signals:
            continue
        keys = {s["key"] for s in signals}
        claim_type = "[其他]"
        for key, label in TYPE_PRIORITY:
            if key in keys:
                claim_type = label
                break
        score = sum(s["weight"] for s in signals)
        risk = "高" if score >= 5 else ("中" if score >= 2 else "低")
        # 每个断言最多给 5 条建议问题，避免输出膨胀
        questions = []
        for signal in signals:
            if signal["question"] not in questions:
                questions.append(signal["question"])
            if len(questions) >= 5:
                break
        claims.append(
            {
                "id": "C{}".format(len(claims) + 1),
                "sentence_index": idx,
                "text": sentence[:300],
                "type": claim_type,
                "risk": risk,
                "score": score,
                "signals": signals,
                "questions": questions,
            }
        )

    summary = {
        "sentences": len(sentences),
        "claims": len(claims),
        "high": sum(1 for c in claims if c["risk"] == "高"),
        "medium": sum(1 for c in claims if c["risk"] == "中"),
        "low": sum(1 for c in claims if c["risk"] == "低"),
    }
    return summary, claims


def print_rules(as_json):
    rules = [
        {
            "kind": label,
            "weight": weight,
            "question": question,
            "pattern": pattern.pattern,
        }
        for _, label, pattern, weight, question in RULES
    ]
    if as_json:
        print(json.dumps({"tool": "claim_audit", "dry_run": True, "rules": rules}, ensure_ascii=False, indent=2))
    else:
        print("claim_audit 启发式规则（仅标记，不验证）：")
        for rule in rules:
            print("  - {}（权重 {}）：{}".format(rule["kind"], rule["weight"], rule["question"]))
        print("风险判定：权重合计 >=5 为高，>=2 为中，否则为低。退出码：有中/高风险断言返回 2。")
    return EXIT_OK


def print_human(summary, claims):
    print("句子 {} 个，标记断言 {} 个（高 {} / 中 {} / 低 {}）".format(
        summary["sentences"], summary["claims"], summary["high"], summary["medium"], summary["low"]
    ))
    for claim in claims:
        print("\n[{}] {} {}（风险 {}，权重 {}）".format(
            claim["id"], claim["type"], claim["text"], claim["risk"], claim["score"]
        ))
        print("  信号：{}".format("、".join(
            "{}:{}".format(s["kind"], "/".join(s["matches"])) for s in claim["signals"]
        )))
        for q in claim["questions"]:
            print("  核查问题：{}".format(q))
    print("\n注意：以上只是启发式标记，不代表已核实。")


def main(argv=None):
    parser = argparse.ArgumentParser(description="扫描文本中的高风险断言（启发式，不做真实验证）")
    parser.add_argument("path", nargs="?", help="待扫描的文本文件路径")
    parser.add_argument("--text", help="直接传入待扫描文本")
    parser.add_argument("--json", action="store_true", help="输出 JSON")
    parser.add_argument("--dry-run", action="store_true", help="只打印规则，不读取输入")
    args = parser.parse_args(argv)

    if args.dry_run:
        return print_rules(args.json)
    if args.path and args.text is not None:
        raise UsageError("错误：path 与 --text 只能二选一。")
    if not args.path and args.text is None:
        raise UsageError("错误：请提供文本文件路径或使用 --text 传入字符串。")
    if args.text is not None:
        text = args.text
        source = {"mode": "text"}
    else:
        text = read_text(args.path)
        source = {"mode": "file", "path": args.path}
    if not text.strip():
        raise UsageError("错误：输入内容为空，没有可扫描的文本。")

    summary, claims = scan(text)
    result = {
        "tool": "claim_audit",
        "mode": "heuristic_only",
        "input": source,
        "notice": "本工具只做启发式标记，不执行真实检索或验证；不得把标记结果当作核实结论。",
        "summary": summary,
        "claims": claims,
    }
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print_human(summary, claims)
    return EXIT_ISSUE if (summary["high"] or summary["medium"]) else EXIT_OK


if __name__ == "__main__":
    try:
        sys.exit(main())
    except UsageError as exc:
        print(str(exc), file=sys.stderr)
        sys.exit(EXIT_USAGE)
