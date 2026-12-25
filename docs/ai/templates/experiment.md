# 实验模板填写顺序

复制 [experiment.json](experiment.json) 至 `../../experiments/<id>.json`。文件名用小写字母、数字和连字符。按 [示例](../../experiments/pair-quote-v1.json) 写可推翻假设和唯一处理变量 `variant`。`owner`、`ledger` 分别为稳定角色代号、全局唯一的隔离账本代号。不要写地址、路径、凭据、原始日志或交易。以下命令只在指定服务器的仓库根目录执行。

立项前用 `python3 -B tools/ai/memory.py search 关键词` 查历史。`digest` 遇到假设、反证条件、基线和变体均完全相同的其他记录会在标准错误提示，标准输出仍只含摘要。提示不拦截独立复现；先核查状态和复现目的。

按顺序向 `history` 追加状态，每一步单独留存审阅版本：

1. `proposed`：必填研究版本 `baseline.version`，尚未核实的其他基线用 null。
2. `frozen`：补齐所有基线，包括实际源码快照（提交与未提交差异标识）、协议与参数、名单快照、费率、深度、风险、UTC 半开窗口（如 `2000-01-01T00:00:00Z`）、留出、指标和停止规则。仍在提案态时运行 `python3 -B tools/ai/memory.py digest <id>`，将输出填入 `freeze` 并同步追加状态。冻结后更改设计必须另开 ID 和账本。
3. `running`：获授权且确实开始后才追加。
4. `measured`：`evidence` 对象填 `ref`（不可变脱敏摘要编号）、`cutoff_utc`（窗口右端）、`freeze`（原摘要）、`summary`（样本漏斗及观察值）、`limitations`（排除、缺测、偏差与失败样本）。
5. `reviewed`：独立复算后填 `review` 对象：`reviewer`（非作者）、`evidence_ref`（原 ref）、`recheck_ref`（另一个不可变复算编号）、`verdict`（supported / refuted / inconclusive）、`rationale`（反例和依据）。这不是验收签署。

复核前可追加终态 `cancelled` 并说明 `reason`，保留已有证据。未到相应状态的对象一律为 null。

`python3 -B tools/ai/memory.py` 校验全部实验；加 `compare <id甲> <id乙>` 检查两组均已复核、基线与假设相同、变体和账本不同。退出 0 表示格式或口径检查通过，1 表示记录异常或不可比。还需人工对照版本历史检查是否重写冻结项，核验证据真实性、复核人独立性、单变量、实际窗口配对及样本重叠。摘要不是签名，工具不校验远端事实或授权。
