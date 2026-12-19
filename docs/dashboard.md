# 本地研究面板

使用 Python 3.10+ 标准库。在仓库根目录运行 `python3 research/dashboard.py`，浏览器打开生成的 `data/dashboard.html`。默认只读 `data/trades.sqlite`，不要求同时运行采集器。没有数据库也能生成空白面板，不会创建数据库。无需网络、脚本或服务端。

现有文件可按需组合，示例（缺失文件显示未知）：

```sh
python3 research/dashboard.py --db data/trades.sqlite \
  --wallets data/wallets.jsonl --signals data/signals.jsonl \
  --paper data/paper.jsonl --replay data/replay.json \
  --output data/dashboard.html
```

- **成交覆盖**：全表成交笔数、忽略地址大小写的独立钱包数、资产数。图中按成交时间分桶，最多 24 桶；悬停可看起点和数量。回填、缓存及采集缺口影响覆盖，不能推断全市场交易量。
- **钱包画像**：指定 `wallets.py` 生成的单个快照，按成交额取前 10 名。成交额与现金流都不代表盈利。
- **信号和模拟交易**：分别传入信号与纸面交易导出 JSONL，每条信号或模拟交易一行。用 `ts_ms` 排序，展示最新 10 条。模拟汇总遍历整个导出文件，每个 ID 应只有最新状态，不合并重复行。净收益只计 `closed`，若尚未平仓或任一已平仓记录缺少有效净收益则汇总显示未知。
- **样本外回测**：传入带 `passed`、`reasons` 和 `summary` 的回放报告 JSON。直接展示报告的门槛和压力测试结果，不自行判定或发出交易指令。

全部时间使用 UTC，金额按美元保留两位小数。不同来源独立显示，不做跨时间或跨样本对账。未传入的可选文件不会自动发现；无效 JSON 会导致生成失败。重新运行可刷新静态页面。页面包含钱包和交易标识，默认保留在本机，不要直接公开分享。
