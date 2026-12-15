#!/usr/bin/env bash
# 板端入口：默认录制并启动网页。--plain 只运行原来的接收程序。
set -euo pipefail
base=$(dirname "$(readlink -f "$0")")
cd "$base"
if [[ ${1:-} == --plain ]]; then
    shift
    exec env LD_LIBRARY_PATH="$base/lib" ./neo_rgb_odom "${1:-config/neo.yaml}"
fi
exec python3 tools/capture.py "$@"
