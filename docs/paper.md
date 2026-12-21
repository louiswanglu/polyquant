# v0.7 纸面执行

前向期限对照：远端首次用 `python3 research/expiry_trial.py --enroll data/observation/control-*` 排他创建协议，后续去掉 `--enroll` 只读复算。只比较登记时间之后的单钱包信号；保留全部原成交作为基线，筛选组只保留当时已知剩余时间严格大于 120 秒的交易，未知时跳过。共用原始执行快照，不再发盘口请求；不模拟资金再分配。差值为筛选组减基线，正值表示相对改善，不代表盈利。存在未退出、拒单、结算未成交或费率不明时不报告整体差值。未产生观测时也不报告零收益。试验独立于共振准入。

到期距离诊断（只读）：远端 `python3 research/expiry.py data/observation/*/paper.sqlite` 按信号时已可见的最近 Gamma `endDate` 分组，区间为已过期、(0,60] 秒、(60,120] 秒、超过 120 秒和未知。时间缺失、不含时区或仅事后可见均不猜测。计划截止时间不保证实际可成交。不同组可能含同一事件，事件数不能直接相加。本分析在观察到亏损后提出，仅供探索，不能当作策略改进验证；未来检验必须另定起点并保留所有对照。

到期退出失败处理（会更新指定的模拟账本）：`python3 research/settlement.py data/observation/control-*/paper.sqlite`。可加 `--follow-observer` 每分钟检查，主观察服务停止时退出。只有计划退出已过至少 60 秒、已有失败记录、Gamma 确认同事件同市场同资产的互补二元结算时，才取消该笔重复请求。原始持仓与结算快照留在 `settlement_evidence` 表。`settled_unfilled` 不是成功平仓；结算毛值扣除入场成本后单列为 `settlement_gross_usd`，不计入模拟净收益、配对成交或验收，不代表实际赎回。未确认结算的仓位仍保留原退出逻辑。

综合复核（只读）：`python3 research/readiness.py data/observation/control-* data/observation/paired-consensus-*`。逐实验结合原回放门槛、模拟配对、金额核对与市场费率估算。只允许共振组进入人工审查，要求市场费用估算和双倍压力下总净收益均为正。时间差单列但同价不单独阻断；未平仓和拒单均不能通过。报告与账本不是同一事务，运行中有变化时需复查。仅作额外的审查依据，既不替换原账本也不授权交易。

事件风险：远端运行 `python3 research/event_risk.py data/paper-*.sqlite data/observation/*/paper.sqlite`，逐账本分别计算已平仓净收益。先按事件合并，最大损失占比的分母是所有净亏损事件的损失绝对值之和。多结果仅指同一市场交易过不同资产，不代表同时对冲。按退出时刻汇总的已实现回撤不包含浮亏。任一平仓缺少可用费率则费率复算总计及压力结果均为未知。

共振配对旁路：远端运行 `python3 research/forward.py --strategy consensus`，消费主观察服务发布的共振信号，独立保存入组后请求的盘口与模拟结果到 `data/observation/paired-consensus-<实验指纹>/`。不能恢复此前缺失的快照，也不能用旁路结果覆盖主报告或将两组的同一事件重复计数。旁路与主组使用不同请求时间；即使模型配置相同，也需以目录及入组时间区分。

费用敏感性：远端运行 `python3 research/fee_audit.py data/paper-*.sqlite data/observation/control-*/paper.sqlite`。只读复算平仓样本。入场使用信号时、退出使用计划到期时已经接收的最近 Gamma 快照。仅对明确免手续费或 takerOnly 且指数为 1 的费表，按每腿 `份数 × rate × VWAP × (1−VWAP)` 估算，并报告双倍费用压力。缺失或未支持的参数不按零费用处理。不是逐档计费，未模拟舍入、费率变更传播或返利，不代表实际扣款，不更改原账本及验收结果。

远端只读核对：`python3 research/reconcile.py data/observation/control-<实验指纹>`。按信号 ID、策略版本、训练时间和资产核对，分别复算两套费用及净收益。差额方向为模拟减回放，拆分为入场价格、退出价格和费用三项；时间差为毫秒。仅已平仓且回放完整、金额复算一致的样本参与分解。两份输入不是同一数据库事务，遇到未配对或状态变化需在下一轮后重查。

远端观察服务运行时，可独立执行 `python3 research/forward.py` 作为单钱包对照。只接受本实验首次启动后观测的 single 信号，至少延迟 1 秒，持有 30 秒后尝试退出，重启沿用原入组时间和独立 SQLite 账本。实验目录为 `data/observation/control-<实验指纹>/`。每次请求的盘口保存到 `books.jsonl`；`status.json` 给出配对和未通过原因。回放与纸面使用同一批快照，不是独立行情验证；每边 10 bps 和双边每份 $0.005 是不同的假设成本。该对照不参与主共振账户，不能授权实盘。

只 GET 公开 CLOB `/book`，不签名、不下单。Python 3.10+ 标准库。在仓库根目录运行：

```sh
python3 research/paper.py tick data/signals.jsonl --fee-per-share 0.005 --shares 10 --hold-seconds 300
python3 research/paper.py export --db data/paper.sqlite > data/paper.jsonl
python3 -m unittest discover -s research -p test_paper.py
```

每次 `tick` 先尝试卖出启动时已到期的持仓，再逐行处理新信号，然后退出。请重复运行；若仅处理退出，可传空文件。不会在两次调用之间监控行情。实际持有时长包含调用间隔和请求延迟。默认 SQLite 为 `data/paper.sqlite`，用 `--db` 区分实验。单进程运行，每个信号独立提交；重复输入只认首次写入的 id，包括拒绝记录。不要用同一 id 重做实验。

输入为 JSONL，必填示例（时间为信号首次可见的 Unix 毫秒，历史示例会拒绝）：

```json
{"id":"a1","ts_ms":1700000000000,"token":"123","condition":"0xabc","category":"sports","side":"BUY"}
```

`side` 缺省为 BUY。缺少标识、时间或 JSON 格式错误会中止，之前已提交的记录保留。非 BUY、过期或未来信号拒绝；信号时效在请求前后检查（`--max-signal-age-ms 30000`）。盘口必须匹配资产和市场，时间不早于信号或到期时间、不晚于本地接收时间，并在 `--max-book-age-ms 5000` 内。需本机校时；低活跃市场可能因盘口未更新而被拒绝。HTTP 错误、单边空簿、交叉盘口或深度不足不模拟成交。入场失败为 `rejected`；退出失败保留 `open` 并记录原因和 `exit_failures`，等待后续重试，**不按零损益平仓**。已结算市场可能永久无法卖出，需单列未平仓敞口。

`export` 输出 JSONL 当前状态（每 id 一行，非历史流水）。字段有 `id, ts_ms, token, condition, category, status, entry_ms, exit_ms, shares, entry_price, exit_price, gross_usd, fee_usd, net_usd, reason` 等。状态为 `open/closed/rejected/settled_unfilled`；`settled_unfilled` 由 `settlement.py` 在确认结算但未能模拟退出时写入，不计入已平仓净收益或验收。时间为接收毫秒；`entry_book_ms/exit_book_ms` 为服务器时间。金额及份数用十进制字符串，未成交或未平仓的收益为 null。对 `closed` 记录：按 `markout.vwap` 逐档吃卖盘买入、吃买盘卖出，净收益 = (卖出均价 − 买入均价 − 每份双边总费用) × 份数。`--fee-per-share` 必填，单位美元，示例值非真实费率；重启后使用原仓位的费用、份数和盘口时效参数。结果不模拟撤单竞争、账户资金约束、跨信号深度消耗、最低下单量或事件结算；仅统计已平仓记录会有选择偏差。
