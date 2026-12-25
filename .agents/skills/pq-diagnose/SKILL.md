---
name: pq-diagnose
description: "PolyQuant：只读诊断 V7 为什么没有成交、收益或有效证据。"
---
# 只读诊断 V7 为什么没有成交、收益或有效证据

流程 docs/ai/workflows/analysis.md · docs/ai/agents/data.md · 复核 docs/ai/agents/independent.md

按需定位：`src/bin/v7/report.rs`、`src/bin/v7/strategy.rs`、`research/v7_acceptance.py`、`tools/ai/evidence.py`。

1. 先区分没有输入、没有合格报价、没有开仓与没有已结算记录。无授权账本则仅给排查计划，不猜当前状态。
2. 仅在授权服务器运行 python3 -B tools/ai/evidence.py <指定账本> --brief；供给或冷启动用 --supply。过期、身份或复算不符即停。
3. 以同窗口分母列出可证实的阻塞、未知环节和下一条最小证据。累计跳过不能直接除以窗口样本，不从零结算推断零仓位。
