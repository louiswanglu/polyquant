#!/bin/sh
# 指定服务器隔离副本的统一检查入口，不部署、不读取运行数据。
set -eu
: "${SSH_CONNECTION:?仅在指定服务器 SSH 会话内运行}"
test -f docs/ai/manifest.json || { echo "请从项目根目录执行" >&2; exit 2; }
python3 -B tools/ai/pq.py check
python3 -B -m unittest discover -s tools/ai -q
python3 -B -m unittest discover -s research -p "test_v7_*.py" -q
