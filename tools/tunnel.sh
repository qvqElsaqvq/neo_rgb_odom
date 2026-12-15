#!/usr/bin/env bash
set -euo pipefail
if (( $# < 1 || $# > 3 )); then
  echo "Usage: $0 user@board [local_port=8765] [board_port=8765]" >&2; exit 2
fi
target=$1
local_port=${2:-8765}
board_port=${3:-8765}
[[ $target != -* && $target != *[[:space:]]* ]] || exit 2
for value in "$local_port" "$board_port"; do
  [[ $value =~ ^[0-9]{1,5}$ ]] && (( 10#$value >= 1 && 10#$value <= 65535 )) || { echo 'Invalid port' >&2; exit 2; }
done
echo "Open http://127.0.0.1:$local_port in this computer's browser. Keep this SSH session running."
exec ssh -N -T -o ExitOnForwardFailure=yes -o ServerAliveInterval=15 -o ServerAliveCountMax=3 \
  -L "127.0.0.1:$local_port:127.0.0.1:$board_port" "$target"
