# PolyQuant

独立的 Polymarket 聪明钱研究项目。首先验证：公开钱包成交被观察到以后，按当时盘口跟随，是否还有可复制的价格优势？不依赖其他交易框架，不需要密钥，不下单。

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

- 持续采集与分页去重，记录首次观测、断档、报价新鲜度和当时费率；验证体育赛前及天气市场的数据覆盖。
- 重建事件净敞口，按领域识别钱包，排除双边套利和关联钱包重复投票。
- 按当时可知数据滚动选池，比较单钱包、多钱包共振、异常重仓和匹配随机对照；在不同延迟与持仓周期测算成本后表现。先验证样本外优势，再考虑模拟交易。
