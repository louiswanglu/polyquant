# 采集 Polymarket 公开盘口

在项目根目录运行，Python 3.10+ 标准库，无须私钥。只读取资产标识；每次采样都会向 `https://clob.polymarket.com/book?token_id=...` 发起新的 HTTP 请求，不重用历史报价。

```sh
# 无信号时，从本地最近 5000 条成交选成交笔数最多的资产，过滤 slug 含 -updown- 的市场
python3 research/books.py --exclude-updown --limit 3 --rounds 2 --interval 1
# 有信号时，取最近出现的去重 token
python3 research/books.py --signals data/signals.jsonl --limit 5 --rounds 3
```

`--signals` 每行应包含 `{"token":"123","condition":"0x...","ts_ms":1797675311165}`。仅启动时选一次资产，同一 token 指向不同市场则拒绝。历史信号不会回填旧盘口。默认来源是只读 `--db data/trades.sqlite`，不自动排除已关闭市场；`--exclude-updown` 只适用于数据库来源。

`--limit` 默认 5（1–50），`--rounds` 默认 1（1–100），`--interval` 默认 1 秒（0.5–3600），是每两次串行请求之间的最短休息时间，非每资产固定周期。请求超时 12 秒。失败的请求跳过并记录到标准错误，无成功样本则非零退出。

默认向 `--output data/books.jsonl` 追加，每行含 `token`、`condition`、`request_ms`、`received_ms` 和 `payload`，后者保留服务端 `asset_id`、`market`、`timestamp`、`bids`、`asks` 等字段。本地 Unix 毫秒时间分别位于发请求前和收到完整响应后，服务端时间戳保留原始类型。回放时按**收到时间**判断可见性，另检查服务端时间、时钟偏差、行情过期和深度。新请求不保证服务器返回新盘口，单侧无深度也可能是有效快照。数据只保存在本地。
