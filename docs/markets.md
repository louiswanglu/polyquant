# 市场快照与结算证据

`python3 research/prefetch.py` 额外查询 BTC、ETH 的 5 分钟和 15 分钟当前及后两个周期的开放市场。只有 Gamma 返回的双资产、单事件、可分类映射才入库，使用实际接收时间，不倒填历史，不刷新已知映射的 TTL。`--follow-observer` 以独立进程每 120 秒预取，检查主进程状态、心跳、截止时间、磁盘和 STOP 标记；下一轮看到停止条件即退出。它不是盘口监控或交易信号，也不修改冻结名单。重启主服务后如需此功能请单独重启预取。

先运行 `collect` 生成成交库，再在仓库根目录执行：

```sh
python3 research/markets.py --limit 60 --ttl 3600
python3 -m unittest discover -s research -p test_markets.py
```

仅依赖 Python 3.10+ 标准库及 SQLite JSON 支持。只读连接 `data/trades.sqlite`，从 `raw.condition_id` 和 `token` 配对，按缺少新鲜快照的成交数降序选取至多 `--limit` 个 condition；默认 20 个，`--ttl` 为秒，0 表示强制刷新。每批最多 20 个条件。`matched` 计至少匹配一个交易资产的市场数，不表示全部 token 或全部市场已覆盖。未匹配记录不写缓存；重复失败时可增大 limit 避免阻挡后续市场。网络失败直接退出，已提交快照可继续使用。

请求 [Gamma markets](https://gamma-api.polymarket.com/markets) 时重复传 `condition_ids` 并加 `include_tag=true`，分别查询 `closed=false` 和尚未匹配的 `closed=true`。必须校验返回 condition 与实际交易 token；只接受二元市场，按 `clobTokenIds` 与 `outcomes` 对齐，不信任成交记录的 `outcome_index`。`event_id` 仅取唯一关联事件，否则为空。类别优先取标签，缺失时用 `classify(slug, title)` 保守推断：`sports`、`weather`、`politics`、`crypto`、`economy` 或 `unknown`。不以类别或市场数量代替独立事件数量。

`data/markets.sqlite` 的 `markets` 以 `(condition, token, observed_ms)` 为主键；每次请求接收完毕时记本地 Unix 毫秒，新增快照而不覆盖旧状态。`raw` 保存完整单市场字段。`payout` 为文本，仅在已关闭、`resolutionStatus` 或 `umaResolutionStatus` 明确为 `resolved` 且二者不冲突、`outcomePrices` 为字符串互补 0/1 时才赋值。其余为 SQL NULL，**不能当作输**。这是平台提供的结算证据，不是链上赎回、打款或真实 PnL 证明。取消、平分和模糊状态不估算。

查询某一时点的最新观测（`visible` 同样返回以下四列，未观测返回 None）：

```sql
SELECT category,event_id,payout,observed_ms FROM markets
WHERE condition=lower(:condition) AND token=:token AND observed_ms<=:as_of_ms
ORDER BY observed_ms DESC LIMIT 1;
```

必须先取最新快照再判定结算，不能先过滤空值。历史成交第一次补采时可能尚无历史市场快照，禁止将今天查得的分类或终值倒填为过去可见。

2026-12-19 有限实测：本地按成交活跃度选择的 60 个市场匹配 120 个 token；其中 98 个具有上述结算证据（49 胜、49 负）。另抽查 [一个已关闭市场的 CLOB 记录](https://clob.polymarket.com/markets/0x011b3acf0f6050154540852c6f0d0b3430000000000000000000000000000000)，对应胜方与 Gamma 一致。采集器并未逐条交叉检查 CLOB，且本样本偏向高频市场。
