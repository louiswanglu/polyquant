---
name: pq-impact
description: "PolyQuant：评估代码变更影响或实现跨模块功能。"
---
# 评估代码变更影响或实现跨模块功能

流程 docs/ai/workflows/change.md · docs/ai/agents/architect.md · 复核 docs/ai/agents/independent.md

按需定位：`docs/ai/context.md`。

1. 从实际差异与同名测试开始。用实际 import、Rust path、SQL 列和状态键反向查调用者，别只按文件前缀匹配。
2. 涉及 V6 解析要联测 V7；涉及状态键要同时检查生产、旧快照兼容和展示。先写失败反例，再改一个意图单元。
3. 列出受影响版本、读写者、回归范围、旧账本兼容与不删数据的回退；若影响资金则转 pq-acceptance。
