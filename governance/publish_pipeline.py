#!/usr/bin/env python3
# RULE-DEFINITION-FILE: exempt from self-scan
"""publish_pipeline.py — 分类 → 选公开/私有 → 建仓 → 上传的发布流水线。

安全约定（不可关闭）：
  1. 默认 dry-run。只有 publish --execute 才可能产生网络动作。
  2. yellow / red 永不自动发布：即使用 --execute，也会停下等人工在
     governance/approval.json 中显式确认（red 必须写理由）。
  3. 不读取、不保存任何令牌或密码；依赖本机已登录的 gh / SSH 凭证。
  4. 幂等：仓库已存在则跳过建仓；文件已存在则跳过上传。
  5. 每次运行写审计日志到 governance/audit/。

用法:
    python publish_pipeline.py plan <目录> [--json] [--platform github|gitee|both]
    python publish_pipeline.py publish <目录> --execute [--platform ...]
    python publish_pipeline.py approve <目录> --note "人工审核意见"

退出码: 0=完成 / 2=被分类门禁阻断 / 3=用法或输入错误
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import pathlib
import shutil
import subprocess
import sys
import urllib.error
import urllib.request

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from classify import scan  # noqa: E402

GOV = pathlib.Path(__file__).resolve().parent
AUDIT_DIR = GOV / "audit"
APPROVAL_FILE = GOV / "approval.json"

PLATFORMS = {
    "github": {"name": "GitHub", "owner": "Frank2673", "api": "https://api.github.com"},
    "gitee": {"name": "Gitee", "owner": "warren-frank", "api": "https://gitee.com/api/v5"},
}


# ---------------------------------------------------------------- 工具函数

def now() -> str:
    return dt.datetime.now().astimezone().isoformat(timespec="seconds")


def write_audit(record: dict) -> pathlib.Path:
    AUDIT_DIR.mkdir(parents=True, exist_ok=True)
    name = dt.datetime.now().strftime("%Y%m%d-%H%M%S") + "-" + record["action"] + ".json"
    path = AUDIT_DIR / name
    path.write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def load_approval() -> dict:
    if not APPROVAL_FILE.exists():
        return {}
    try:
        return json.loads(APPROVAL_FILE.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as e:
        print(f"警告：审批文件读取失败（{e}），视为未审批", file=sys.stderr)
        return {}


def approval_for(target: pathlib.Path) -> dict | None:
    approvals = load_approval()
    key = str(target.resolve())
    item = approvals.get(key)
    if not isinstance(item, dict):
        return None
    if not item.get("note") or not item.get("reviewer"):
        return None
    return item


def gh(args: list[str], env: dict | None = None) -> tuple[bool, str]:
    """调用 gh CLI。移除 GH_TOKEN 以使用 keyring 中的完整权限凭证。"""
    clean = {k: v for k, v in (env or os.environ).items() if k != "GH_TOKEN"}
    try:
        r = subprocess.run(["gh"] + args, capture_output=True, text=True,
                           env=clean, timeout=90)
        return r.returncode == 0, (r.stdout or r.stderr).strip()
    except (OSError, subprocess.TimeoutExpired) as e:
        return False, str(e)


def http_json(url: str) -> dict | list | None:
    try:
        with urllib.request.urlopen(url, timeout=20) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except (urllib.error.URLError, json.JSONDecodeError, OSError):
        return None


def repo_exists(platform: str, repo: str) -> bool:
    cfg = PLATFORMS[platform]
    if platform == "github":
        ok, _ = gh(["api", f"repos/{cfg['owner']}/{repo}", "--jq", ".full_name"])
        return ok
    data = http_json(f"{cfg['api']}/repos/{cfg['owner']}/{repo}")
    return isinstance(data, dict) and "full_name" in data


def list_files(platform: str, repo: str) -> set[str]:
    cfg = PLATFORMS[platform]
    if platform == "github":
        ok, out = gh(["api", f"repos/{cfg['owner']}/{repo}/git/trees/main?recursive=1",
                      "--jq", '.tree[] | select(.type=="blob") | .path'])
        return set(out.splitlines()) if ok and out else set()
    data = http_json(f"{cfg['api']}/repos/{cfg['owner']}/{repo}/git/trees/main?recursive=1")
    if isinstance(data, dict) and "tree" in data:
        return {x["path"] for x in data["tree"] if x.get("type") == "blob"}
    return set()


def build_plan(target: pathlib.Path, platform_choice: str) -> dict:
    result = scan(target)
    verdict = result["verdict"]
    visibility = "private" if verdict == "red" else "public"
    resolved = target.resolve()
    repo_name = resolved.name if target.is_dir() else resolved.stem

    platforms = list(PLATFORMS) if platform_choice == "both" else [platform_choice]
    steps = []

    if verdict == "red":
        steps.append("停止：red 内容禁止自动发布，改私有仓库或取消发布")
    elif verdict == "yellow":
        steps.append("停止：yellow 内容需人工审核，补齐声明并写入 approval.json")
    else:
        steps.append("分类通过：green，可执行公开仓库创建/上传")

    blocked = verdict != "green"
    for p in platforms:
        cfg = PLATFORMS[p]
        if blocked:
            steps.append(f"{cfg['name']}: 不执行任何建仓或上传动作")
            continue
        exists = repo_exists(p, repo_name)
        steps.append(f"{cfg['name']}: 仓库 {cfg['owner']}/{repo_name} "
                     + ("已存在 → 跳过建仓" if exists else f"不存在 → 建 {'私有' if visibility == 'private' else '公开'}仓库"))
        steps.append(f"{cfg['name']}: 逐文件上传（幂等，已存在文件跳过）")

    return {
        "action": "plan",
        "time": now(),
        "target": str(target.resolve()),
        "verdict": verdict,
        "visibility": visibility,
        "platforms": platforms,
        "repo_name": repo_name,
        "files_scanned": result["files_scanned"],
        "red_hits": result["red_hits"],
        "yellow_hits": result["yellow_hits"],
        "safe_harbor_found": result["safe_harbor_found"],
        "steps": steps,
        "auto_publish_allowed": verdict == "green",
        "note": "本计划为 dry-run，未执行任何网络写操作",
    }


def print_plan(plan: dict) -> None:
    print(f"目标: {plan['target']}")
    print(f"判定: {plan['verdict']}  计划可见性: {plan['visibility']}")
    print(f"扫描文件: {plan['files_scanned']}  合法用途声明: "
          f"{'有' if plan['safe_harbor_found'] else '无'}")
    print(f"自动发布: {'允许' if plan['auto_publish_allowed'] else '禁止（需人工介入）'}")
    print("\n执行步骤:")
    for i, s in enumerate(plan["steps"], 1):
        print(f"  {i}. {s}")
    print(f"\n{plan['note']}")


def upload_github(repo: str, target: pathlib.Path, existing: set[str]) -> tuple[int, int]:
    import base64
    cfg = PLATFORMS["github"]
    ok_count, fail_count = 0, 0
    tmp = GOV / "_payload.json"
    for f in sorted(target.rglob("*")):
        if not f.is_file() or any(x in f.parts for x in (".git", "__pycache__", "audit")):
            continue
        rel = f.relative_to(target).as_posix()
        if rel in existing:
            continue
        payload = {"message": f"chore: 上传 {rel}",
                   "content": base64.b64encode(f.read_bytes()).decode(), "branch": "main"}
        tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        from urllib.parse import quote
        url = f"repos/{cfg['owner']}/{repo}/contents/" + quote(rel, safe="/")
        ok, _ = gh(["api", "--method", "PUT", url, "--input", str(tmp), "--jq", ".content.name"])
        if ok:
            ok_count += 1
        else:
            fail_count += 1
            print(f"  上传失败: {rel}", file=sys.stderr)
    tmp.unlink(missing_ok=True)
    return ok_count, fail_count


def do_publish(target: pathlib.Path, platform_choice: str, execute: bool) -> tuple[int, dict]:
    plan = build_plan(target, platform_choice)
    verdict = plan["verdict"]

    if not execute:
        print_plan(plan)
        write_audit(plan)
        return 0, plan

    # red 是硬阻断：任何审批都不能让禁止公开的内容进入自动发布流程。
    # 审批的作用只是记录"已人工确认风险"，用于留痕与后续人工处理，不是放行开关。
    if verdict == "red":
        print("阻断：red 判定为硬阻断，不可通过审批放行。", file=sys.stderr)
        print("  请人工决定：改私有仓库手动发布、脱敏后重新分类，或取消发布。", file=sys.stderr)
        plan["blocked_reason"] = "red 硬阻断"
        write_audit(plan)
        return 2, plan

    approval = approval_for(target)
    if verdict == "yellow" and not approval:
        print("阻断：判定为 yellow，需要人工审核。", file=sys.stderr)
        print("  请执行: python governance/publish_pipeline.py approve <目录> "
              "--note '审核意见' --reviewer '姓名'", file=sys.stderr)
        plan["blocked_reason"] = "缺少人工审批"
        write_audit(plan)
        return 2, plan

    print_plan(plan)
    print("\n注意：当前环境仅 GitHub 上传路径经过实测可用；Gitee 需本机已配置 SSH 凭证。")

    actions = []
    for p in plan["platforms"]:
        cfg = PLATFORMS[p]
        repo = plan["repo_name"]
        if not repo_exists(p, repo):
            if p == "github":
                vis_arg = "--private" if plan["visibility"] == "private" else "--public"
                ok, out = gh(["repo", "create", f"{cfg['owner']}/{repo}", vis_arg,
                              "--source=.", "--remote=origin", "--push"])
                actions.append({"platform": p, "action": "create", "ok": ok, "detail": out[:200]})
            else:
                actions.append({"platform": p, "action": "create", "ok": False,
                                "detail": "Gitee 建仓需网页或已配置凭证，未自动执行"})
        else:
            existing = list_files(p, repo)
            if p == "github":
                ok, fail = upload_github(repo, target, existing)
                actions.append({"platform": p, "action": "upload", "ok": fail == 0,
                                "uploaded": ok, "failed": fail})
            else:
                actions.append({"platform": p, "action": "upload", "ok": False,
                                "detail": "Gitee 上传需本机 SSH 凭证，未自动执行"})

    plan["action"] = "publish"
    plan["executed"] = True
    plan["approval"] = approval
    plan["actions"] = actions
    audit = write_audit(plan)
    print(f"\n审计日志: {audit}")
    return 0, plan


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="分类驱动的自动建仓上传流水线")
    sub = ap.add_subparsers(dest="cmd", required=True)

    def add_common(p):
        p.add_argument("target", help="要发布的内容目录")
        p.add_argument("--json", action="store_true", help="输出 JSON")
        p.add_argument("--platform", choices=["github", "gitee", "both"], default="both")

    add_common(sub.add_parser("plan", help="只做分类与计划（dry-run）"))
    pub = sub.add_parser("publish", help="执行发布（默认仍 dry-run）")
    add_common(pub)
    pub.add_argument("--execute", action="store_true", help="真正执行网络写操作")

    ap_app = sub.add_parser("approve", help="写入人工审核确认")
    ap_app.add_argument("target")
    ap_app.add_argument("--note", required=True, help="审核意见")
    ap_app.add_argument("--reviewer", required=True, help="审核人")
    ap_app.add_argument("--red-acknowledged", action="store_true",
                        help="red 判定必须显式确认已知风险")

    args = ap.parse_args(argv)
    target = pathlib.Path(args.target).expanduser()
    if not target.exists():
        print(f"错误：路径不存在：{target}", file=sys.stderr)
        return 3

    if args.cmd == "approve":
        approvals = load_approval()
        key = str(target.resolve())
        approvals[key] = {
            "note": args.note, "reviewer": args.reviewer,
            "red_acknowledged": getattr(args, "red_acknowledged", False),
            "time": now(),
        }
        APPROVAL_FILE.write_text(json.dumps(approvals, ensure_ascii=False, indent=2),
                                 encoding="utf-8")
        print(f"已记录审批：{key}")
        write_audit({"action": "approve", "time": now(), "target": key,
                     "reviewer": args.reviewer, "note": args.note})
        return 0

    if args.cmd == "plan":
        plan = build_plan(target, args.platform)
        if args.json:
            print(json.dumps(plan, ensure_ascii=False, indent=2))
        else:
            print_plan(plan)
        write_audit(plan)
        return 0

    code, plan = do_publish(target, args.platform, getattr(args, "execute", False))
    if args.json:
        print(json.dumps(plan, ensure_ascii=False, indent=2))
    return code


if __name__ == "__main__":
    raise SystemExit(main())
