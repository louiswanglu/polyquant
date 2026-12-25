# V7 纸仓

- `main.rs` 直接引用 `../v6.rs`。修改共享行情、盘口身份或费用时联测两个二进制。
- `samples` 正式结算与 shadow、stress、pair_probe、外部赔率隔离；不得用研究样本补正式仓位。
- 改 scorecard 时同步审查 `research/v7_acceptance.py`、证据投影、视图和两端测试。覆盖时窗开闭、缺失延迟、慢单正收益与亏损不对称、重复赛事及无样本。
