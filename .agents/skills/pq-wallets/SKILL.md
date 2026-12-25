---
name: pq-wallets
description: "PolyQuant：分析赛前钱包、身份与样本独立性。"
---
# 分析赛前钱包、身份与样本独立性

流程 docs/ai/workflows/analysis.md · docs/ai/agents/researcher.md · 复核 docs/ai/agents/independent.md

按需定位：`research/pregame_candidates.py`、`research/pregame_breadth.py`、`research/v4_identity.py`、`tools/ai/wallet_coverage.py`、`tools/ai/discovery_supply.py`、`research/test_pregame_breadth.py`、`tools/ai/probe_timing.py`。

1. 核对截止、入选和留出分区。获跨版只读授权后，在指定服务器运行 python3 -B tools/ai/wallet_coverage.py <体育根目录>，分开模型组和对照组；查看 supply_window 区分发现运行计数、事件对、钱包和探针。
2. 比较登记前后与同类对照。核对同一赛事衍生盘口、关联钱包及漏观测对冲，拒绝用当前排名回推历史资格。
3. 报告各阶段钱包/赛事分母、留出表现、身份不清项和最小新增样本；不得自动扩名单。
