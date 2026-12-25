# change

必读规则：docs/ai/rules/engineering.md、docs/ai/rules/integrity.md、docs/ai/rules/safety.md、docs/ai/rules/remote.md
独立复核：docs/ai/agents/independent.md

确认调用者 → 确定不变量与失败反例 → 最小改动 → 隔离回归 → 非作者检查最终差异。

停止条件：不兼容的持久化变更必须有迁移与回退设计。任何未解释的验收差异都阻断交付。
