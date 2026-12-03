#!/usr/bin/env bash
# Agent Kit 安装器：把插件复制到本机各智能体平台的 skills 目录。
# 只做复制，不联网、不执行插件代码。
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PLUGINS_DIR="$ROOT/plugins"
PLUGINS=(cache-hit-chief anti-hallucination context-compression openshell-checklist)

MODE="install"
ONLY_PLUGIN=""

usage() {
  cat <<'EOF'
用法: ./install.sh [选项]

选项:
  --list                  只打印检测到的目标目录，不复制
  --plugin <name>         只安装指定插件（可重复）
  --all                   安装全部（默认）
  -h, --help              显示帮助

目标平台由本机实际存在的目录决定；不存在的目录不会创建。
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --list)   MODE="list"; shift ;;
    --plugin) ONLY_PLUGIN="$2"; shift 2 ;;
    --all)    shift ;;
    -h|--help) usage; exit 0 ;;
    *) echo "未知参数: $1" >&2; usage >&2; exit 3 ;;
  esac
done

if [[ ! -d "$PLUGINS_DIR" ]]; then
  echo "错误：找不到插件目录 $PLUGINS_DIR" >&2
  exit 3
fi

TARGETS=()
HOME_DIR="${HOME:-$USERPROFILE}"

# 每个平台：显示名 | 目标 skills 根目录
add_if_exists() {
  local label="$1" dir="$2"
  if [[ -d "$dir" ]]; then
    TARGETS+=("$label|$dir")
  fi
}

add_if_exists "Claude Code (user)"  "$HOME_DIR/.claude/skills"
add_if_exists "WorkBuddy (user)"    "$HOME_DIR/.workbuddy/skills"
add_if_exists "Cursor (user)"       "$HOME_DIR/.cursor/skills"
add_if_exists "Gemini CLI (user)"   "$HOME_DIR/.gemini/skills"
add_if_exists "Windsurf (user)"     "$HOME_DIR/.windsurf/skills"

# 项目级目录（当前工作目录）
for d in ".claude/skills" ".workbuddy/skills" ".cursor/skills" ".windsurf/skills"; do
  if [[ -d "$PWD/$d" ]]; then
    add_if_exists "project $(dirname "$d")" "$PWD/$d"
  fi
done

if [[ ${#TARGETS[@]} -eq 0 ]]; then
  echo "未检测到任何已知平台的 skills 目录。"
  echo "手动安装：把 plugins/<插件名>/ 整个复制到目标平台的 skills 目录。"
  echo "当前仓库插件目录：$PLUGINS_DIR"
  exit 0
fi

echo "检测到的目标平台："
for t in "${TARGETS[@]}"; do
  echo "  - ${t%%|*}  →  ${t#*|}"
done
echo

if [[ "$MODE" == "list" ]]; then
  echo "（--list 模式，未复制任何文件）"
  exit 0
fi

to_install=()
if [[ -n "$ONLY_PLUGIN" ]]; then
  found=0
  for p in "${PLUGINS[@]}"; do
    [[ "$p" == "$ONLY_PLUGIN" ]] && { to_install+=("$p"); found=1; }
  done
  if [[ $found -eq 0 ]]; then
    echo "错误：未知插件 $ONLY_PLUGIN。可选：${PLUGINS[*]}" >&2
    exit 3
  fi
else
  to_install=("${PLUGINS[@]}")
fi

echo "将安装：${to_install[*]}"
echo

count=0
for t in "${TARGETS[@]}"; do
  label="${t%%|*}"
  dest="${t#*|}"
  echo "[$label]"
  for p in "${to_install[@]}"; do
    src="$PLUGINS_DIR/$p"
    if [[ ! -d "$src" ]]; then
      echo "  跳过 $p（源目录不存在）" >&2
      continue
    fi
    if [[ -e "$dest/$p" ]]; then
      echo "  已存在 $p → 覆盖更新"
      rm -rf "$dest/$p"
    else
      echo "  安装 $p"
    fi
    cp -R "$src" "$dest/$p"
    count=$((count + 1))
  done
  echo
done

echo "完成：复制 $count 个插件目录。"
echo "提示：部分平台需要重启或在设置里重新扫描 skills 才会出现在菜单中。"
