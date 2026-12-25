---
name: pq-capacity
description: "PolyQuant：检查盘口执行、可成交容量和多本金压力。"
---
# 检查盘口执行、可成交容量和多本金压力

流程 docs/ai/workflows/analysis.md · docs/ai/agents/execution.md · 复核 docs/ai/agents/independent.md

按需定位：`src/bin/v7/depth.rs`、`src/bin/v7/pair_probe.rs`、`src/bin/v7/stress.rs`、`src/bin/v7/tests.rs`。

1. 固定同一事件、决策时点与预算。检查确认后盘口身份、新鲜度、最小份额、追价上限、深度折扣和逐档含费成本。
2. 对双路先统计单边和双边有效率，再比较双侧满额的等量单价。分开物理、门槛后、风险预算后、实际纸仓四层。
3. 分别列预算档、部分成交和缺测，不汇总反事实资金；缺少同额双侧证据时只能报告到达差。
