---
name: pq-compare
description: "PolyQuant：比较两项实验的冻结条件与可比性。"
---
# 比较两项实验的冻结条件与可比性

流程 docs/ai/workflows/experiment.md · docs/ai/agents/researcher.md · 复核 docs/ai/agents/statistician.md

按需定位：`tools/ai/memory.py`、`docs/ai/templates/experiment.json`、`research/v6_compare.py`、`research/test_v6_compare.py`。

1. 要求两个实验 ID、主要指标和对照方向。仅远端运行 python3 -B tools/ai/memory.py compare <ID甲> <ID乙>，核对冻结条件。
2. 检查共同窗口、逐场配对、样本重叠、资金与费用口径；单独报告未配对样本和多重筛选。不能只比较两个总收益。
3. 输出是否可比、唯一处理变量、混杂因素与缺失证据；不具备对照条件则提出新实验。
