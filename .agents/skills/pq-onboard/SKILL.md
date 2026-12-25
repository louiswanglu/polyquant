---
name: pq-onboard
description: "PolyQuant：接手项目、辨认工作树与运行版本。"
---
# 接手项目、辨认工作树与运行版本

流程 docs/ai/workflows/orientation.md · docs/ai/agents/architect.md

按需定位：`README.md`、`docs/ai-review.md`、`Cargo.toml`。

1. 询问要解释的是历史行为、工作区实现还是远端现状。先用 git status --short 和 git log -1 看基线，再从 README 的问题表选一条链。
2. 按生产者 → 存储 → 消费者追踪一个字段。列出工作区独有模块；没有运行证据就把部署状态标为未知。
3. 交付一张带路径的依赖图、一个尚未证实的假设及最小下一步。
