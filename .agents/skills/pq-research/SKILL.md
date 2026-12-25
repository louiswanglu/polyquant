---
name: pq-research
description: "PolyQuant：设计可证伪的策略研究和样本外实验。"
---
# 设计可证伪的策略研究和样本外实验

流程 docs/ai/workflows/experiment.md · docs/ai/agents/researcher.md · 复核 docs/ai/agents/statistician.md

按需定位：`docs/sports-v7.md`、`research/replay.py`、`research/test_replay.py`、`docs/ai/templates/experiment.json`。

1. 把建议改写为比较问题。例如提前观察能否改善同额含费价格？预先指定对照、独立事件、时间切分、成本和拒绝条件。
2. 本地先检索 docs/experiments 与 docs/lessons；远端可用 python3 -B tools/ai/memory.py search 关键词。先核对旧结论适用性，区分提案与实测；冻结名单、版本、窗口和参数，保留固定留出组。
3. 输出新提案、最便宜的反证和需授权数据；看过结果才选门槛则重新立项，不修改旧记录。
