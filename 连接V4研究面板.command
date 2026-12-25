#!/bin/bash
set -eu
umask 077
base="$(/usr/bin/dirname "$0")"
dir="$base/.env.panel-v4"
if [[ ! -e "$dir" ]]; then /bin/mkdir -m 700 "$dir"; fi
[[ -d "$dir" && ! -L "$dir" && -O "$dir" ]] || exit 1
/bin/chmod 700 "$dir"
socket="$dir/control"
client=(/usr/bin/ssh -F "$base/.env.ssh.local" -S "$socket" -a -x -o BatchMode=yes -o ConnectTimeout=10 -o StrictHostKeyChecking=yes -o GatewayPorts=no)
running() { "${client[@]}" -O check polyquant-remote >/dev/null 2>&1; }
case "${1:-start}" in
  stop)
    if running; then "${client[@]}" -O exit polyquant-remote; fi
    echo "V4 本机访问已关闭，服务器模拟不受影响。"
    exit 0 ;;
  start) ;;
  *) exit 2 ;;
esac
if ! running; then
  "${client[@]}" -M -fNT -o ExitOnForwardFailure=yes -L 127.0.0.1:18747:127.0.0.1:18747 polyquant-remote
fi
running || { echo "隧道未就绪，请检查 SSH 连接。"; exit 1; }
url=http://127.0.0.1:18747/
/usr/bin/curl --noproxy "*" -fsS --max-time 8 -o /dev/null "$url"
echo "加密通道已连接，请打开 $url"
