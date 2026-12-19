# v0.6 样本外回放

在项目根目录运行（Python 3.10+，只用标准库）：

```sh
python3 research/replay.py --signals data/signals.jsonl --strategy single \
  --books data/books.jsonl --shares 10 --fee-bps 10 --stress-multiplier 2 \
  --delay-ms 1000 --hold-ms 30000 --max-wait-ms 5000 --max-age-ms 5000 \
  --window-ms 86400000 > data/replay.json
python3 -B -m unittest discover -s research -p test_replay.py
```

10 bps 仅为示例，须自己核实双边费用假设；非交易所实时费率。不同延迟和策略用不同参数分别运行，保存不同输出，不能事后挑最优参数当作未见样本结果。

## 输入与时序

- `--signals` 每行一个 JSON：`id,token,condition,event_id,category,strategy,strategy_version` 为非空字符串，`ts_ms` 是首次可见时间，`train_end_ms` 是训练数据可见截止时间（均为 Unix 毫秒整数）。仅支持 BUY。`--strategy` 先筛选；不指定时混合策略拒绝验收。版本缺失或混合也不通过。
- `--books` 可传多个快照 JSONL，含 `token,condition,request_ms,received_ms,payload`；payload 包含 `asset_id,market,timestamp,bids,asks`，时间戳为毫秒，档位含 `price,size`。兼容 v0.1 `entry/exit`，忽略 `trades/signal` 头；信号仍由独立文件提供。无快照可省略此参数。
- 每笔严格要求 `train_end_ms < ts_ms`。按 UTC Unix 纪元对齐的半开区间划分信号，收益归入信号窗，退出可跨窗。回放不重新训练模型；上游必须保证只用当时已知数据且训练事件与测试事件隔离。不能仅靠时间戳证明无泄漏。
- 入场目标为信号观测时间加延迟，退出目标为入场快照接收时间加持仓时间。两次都取目标时刻起发出请求的首个返回快照，不能跳过坏报价。响应必须在等待上限内；服务端时间须在目标时间与接收时间之间且未超过新鲜度上限，两侧盘口均须非空。盘口身份冲突、文件损坏会非零退出，不应复用旧报告。
- 固定份数买卖，逐档吃卖盘和买盘，按双边成交额计费，压力情景将费用至少翻倍。未提供费率拒绝计价，零费率无法通过压力测试。深度不足不允许部分成交，同资产重叠信号拒绝。缺失退出不是零损失：只统计完整配对且拒绝整份报告通过。没有模拟撤单、资金约束或排队。

## 报告 `polyquant.replay.v1`

stdout 是一个 JSON。`config` 记录参数，`strategy`、`strategy_version` 标识策略，`as_of_ms` 为最后一笔成功退出快照的接收时间（无则 0）。`trades` 包含逐信号状态和拒绝原因，`windows` 仅列有信号的窗口。`summary` 含 `signals,filled,rejected,events,windows,fill_rate,rejections,net_usd,stress_net_usd,event_mean_usd`。金额均为十进制字符串；无成交时事件均值为 null。`events` 按已配对的 event_id 全局去重，先按事件合计净收益再取事件均值；事件 ID 不等于统计独立性证明。

`passed` 要求 `oos_passed` 与 `stress_passed` 同时成立：单策略单版本，至少 30 个不同事件、3 个有成交窗口，无拒绝记录，各窗口净收益及加压后净收益均为正。失败详见 `reasons` 和 `summary.rejections`。空信号文件返回 `passed=false` 和 `no_signals`，并非程序错误。该阈值只用于研究筛选，不是盈利证明，也不授权实盘。
