---
name: pq-challenge
description: "PolyQuant：独立反驳策略结论、检查偏差和未来信息。"
---
# 独立反驳策略结论、检查偏差和未来信息

流程 docs/ai/workflows/review.md · docs/ai/agents/statistician.md · 复核 docs/ai/agents/independent.md

按需定位：`docs/ai-review.md`、`research/test_signals.py`、`research/test_v7_acceptance.py`、`docs/ai/templates/lesson.md`。

1. 先拿冻结协议和原始定义，不先读作者结论。提出一个即使策略无优势也能产生当前结果的替代解释。
2. 至少检查时间穿越、样本重叠、幸存者偏差及成本敏感性。优先给一个会改变判断的边界样本，注明发现与猜测。
3. 按阻断/警告/未知列证据位置、反例和解除条件。交由非作者复核；不以改阈值消除阻断。
