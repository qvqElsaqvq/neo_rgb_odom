#!/usr/bin/env bash
set -euo pipefail
if (( $# != 3 )); then
  echo "Usage: $0 user@board latest-or-absolute-session-path ./replays" >&2; exit 2
fi
target=$1
board_path=$2
destination=$3
# 用普通绝对路径，兼容默认 SFTP 与旧版 scp 的路径传递。
[[ $target =~ ^[a-zA-Z0-9_.@:-]+$ && $target != -* ]] || { echo 'Invalid SSH destination' >&2; exit 2; }
# 可直接取回最新会话，先确认板端已用 Ctrl+C 停止录制。
if [[ $board_path == latest ]]; then
  board_path=$(ssh -T "$target" 'python3 -' <<'PYTHON'
from pathlib import Path
sessions = sorted((Path.home() / "neo_debug_runs").glob("run_*/meta.json"))
if not sessions:
    raise SystemExit("未找到默认目录中的 Neo 会话")
print(sessions[-1].parent)
PYTHON
)
fi
[[ $board_path =~ ^/[a-zA-Z0-9_./-]+$ && $board_path != *..* && $board_path == */run_* ]] || { echo 'Use an absolute ASCII session path without spaces' >&2; exit 2; }
mkdir -p -- "$destination"
scp -r -- "$target:$board_path" "$destination/"
printf '离线回放命令：python3 tools/remote_debug.py --data %q --replay --port 8766\n' "$destination/${board_path##*/}"
