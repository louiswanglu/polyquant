---
name: pq-verify
description: "PolyQuant：远端隔离回归、发布前检查与回退设计。"
---
# 远端隔离回归、发布前检查与回退设计

流程 docs/ai/workflows/release.md · docs/ai/agents/release.md · 复核 docs/ai/agents/independent.md

按需定位：`docs/remote.md`、`tools/ai/verify.sh`、`research/test_v7_ai_eval.py`。

1. 核对授权范围、主机身份、目录、未提交差异和所需文件清单。未知或冲突就停止，不同步运行数据。
2. 仅在指定服务器的独立副本根目录运行 sh tools/ai/verify.sh；按改动补业务测试。记录退出码和未覆盖项，不启动服务。
3. 分别报告工程检查、业务测试、运行验收与回退路径。测试成功不是部署决定。
