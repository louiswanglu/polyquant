---
name: pq-acceptance
description: "PolyQuant：复核 V7 纸仓阶段验收、风险和慢单压力。"
---
# 复核 V7 纸仓阶段验收、风险和慢单压力

流程 docs/ai/workflows/review.md · docs/ai/agents/risk.md · 复核 docs/ai/agents/independent.md

按需定位：`src/bin/v7/scorecard.rs`、`research/v7_acceptance.py`、`research/test_v7_acceptance.py`、`docs/ai-review.md`。

1. 先核对同一模型、提示、题库与复算版本的盲测通过记录；缺失或变更按 docs/ai-review.md 重测，不复用验收结果。核对账本身份、截止、心跳和独立复算；不采信截图、自报达标或过期结果。
2. 按两阶段分别核查时间、样本、命中及下界、ROI、回撤、有效延迟、逐期净额与慢单压力。影子、未结算及预算档不计入。
3. 输出每阶段 failed、qualified、缺口与证据时点，区分复算一致和纸仓达标，始终不授权实盘。
