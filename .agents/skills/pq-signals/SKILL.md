---
name: pq-signals
description: "PolyQuant：诊断信号缺失、延迟、去重及数据完整性。"
---
# 诊断信号缺失、延迟、去重及数据完整性

流程 docs/ai/workflows/analysis.md · docs/ai/agents/data.md · 复核 docs/ai/agents/independent.md

按需定位：`research/v5_feed.py`、`src/bin/v6_direct.rs`、`research/arrival_audit.py`、`research/test_arrival_audit.py`。

1. 明确比较的是源成交、首次接收、身份确认还是报价时刻。对齐时钟和单位，分别核对交易哈希、日志索引、区块与 token。
2. 按来源列出可配对、缺失、冲突、截断和未满观察期。对成功配对报告条件等权与剔除最大贡献钱包后的差异。
3. 给出时差方向、覆盖率分母和不能推断的价格效果。timing_only 不是交易信号，断档不能回填为实时。
