# PolyQuant

独立的 Polymarket 聪明钱研究项目。首先验证：公开钱包成交被观察到以后，按当时盘口跟随，是否还有可复制的价格优势？不依赖其他交易框架，不需要密钥，不下单。

## v0.2 成交归档

在项目根目录运行，使用本地 SQLite（随 Rust 编译），不需要启动数据库服务：

```sh
cargo run --locked --bin collect -- backfill 3  # 从最新向历史回填，最多 3 页；再次执行续传
cargo run --locked --bin collect -- sync 5      # 最多追赶 5 页，未完成时再次执行
cargo run --locked --bin collect -- watch 30    # 持续同步，每轮完成后等 30 秒，Ctrl+C 停止
```

数据在 `data/trades.sqlite`。每页成交和进度在一个事务中提交。`backfill` 和 `sync` 各有游标，`watch` 复用 `sync`。建议同一时间只运行一个进程。首次回填会给增量同步设置起点；直接首次 `sync` 只取首页。之后每轮从首页向旧数据翻页，超过上次最新成交时间往前 60 秒才更新进度，避免同秒截断。页面之间至少等待 1 秒。`complete=false` 表示尚未完成本轮。网络或解析出错会退出，重跑从上次提交处继续；不自动跳过无效游标。

```sh
sqlite3 data/trades.sqlite 'SELECT count(*), count(DISTINCT wallet), min(ts), max(ts) FROM trades;'
sqlite3 data/trades.sqlite 'SELECT mode,watermark,pending,finished,version FROM progress;'
```

- 2026-12-19 实测 V2 不支持 offset，单页最多 1,000 条，按 `next_cursor` 翻页。首页曾返回 `Cache-Control: public, max-age=300`。日志 `cache_age_s` 为 HTTP Age，`latest_age_s` 是本页最新成交距接收的秒数；两者都不是实际发布延迟。不要用轮询间隔推断信号时效。
- `ts` 为成交秒时间，`first_seen_ms` 为本地首次采到该记录的毫秒时间，包括历史回填；`raw` 保存该条响应的 JSON 字段。价格、数量按文本存储。去重使用交易哈希、钱包、资产、方向、价格、数量、时间；缺少唯一成交序号，完全相同的拆单可能被合并，数字格式变化也可能造成重复。
- 这是 API 可见成交样本，不保证全市场完整性。缓存、迟到超过重叠窗口的记录、游标过期和历史深度限制仍可能造成遗漏。持续采集会占用磁盘，不自动清理。仅本地使用，不上传数据。

## 一次采样与回放

需要 Rust 1.93（已测试）和 Python 3.10+（仅标准库）。在项目根目录执行：

```sh
sample=$(cargo run --locked --quiet -- 30) && python3 research/markout.py "$sample" --shares 10
```

1. 从 [Data API v2](https://data-api.polymarket.com/v2/trades?limit=50) 请求最近一页，选第一笔字段可用的 BUY，**不代表聪明钱**。旧 `/trades` 接口在本次测试中返回 410。
2. 通过 [CLOB](https://clob.polymarket.com/book) 查询该 token 的盘口，等待指定秒数（默认 30），再查询一次。核对市场和资产。标准输出仅返回成功采样路径。
3. `data/` 下每次新建一个 JSONL，依次记录成交页、选中行号（从 0 开始）、入场和离场盘口。保留 API 响应字段及本地请求、接收时间（Unix 毫秒）。失败时可能留下不完整记录，分析器拒绝回放。数据含公开钱包资料，默认不提交。
4. 按指定份数逐档吃卖盘买入、吃买盘卖出，深度不足则拒绝计算。`gross_per_share` 是每份美元毛价差，已体现点差与可见深度。仅在手动指定双边合计费用（如 `--fee-per-share 0.005`，仅示例）时报告估算净价差。不是成交承诺，未模拟抢单、撤单、最低订单量或真实费率。

`trade_age_ms` 是收到成交页时距成交时间的差值，包含抽样、缓存、钟差和秒级时间戳误差，**不是接口首次公开延迟**。`entry_delay_ms` 从收到成交页到收到入场盘口；`hold_ms` 为两次盘口接收时间差。当前不校验服务端快照新鲜度。

## 验证

```sh
cargo fmt --check
cargo clippy --locked --all-targets -- -D warnings
cargo test --locked
python3 -m unittest discover -s research
```

## 下一步

- 检测断档、报价新鲜度和当时费率；验证体育赛前及天气市场的数据覆盖。
- 重建事件净敞口，按领域识别钱包，排除双边套利和关联钱包重复投票。
- 按当时可知数据滚动选池，比较单钱包、多钱包共振、异常重仓和匹配随机对照；在不同延迟与持仓周期测算成本后表现。先验证样本外优势，再考虑模拟交易。
