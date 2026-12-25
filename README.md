# PolyQuant

独立的 Polymarket 聪明钱研究项目。首先验证：公开钱包成交被观察到以后，按当时盘口跟随，是否还有可复制的价格优势？不依赖其他交易框架，不需要密钥，不下单。

**运行边界：** 本页及子文档的构建、测试、采集与模拟命令仅在[指定服务器](docs/remote.md)执行。本地只编辑、审阅、同步。下文是早期通用钱包流程，不是体育版部署手册。

| 想回答的问题 | 从这里开始 |
|---|---|
| 如何发现赛前钱包，避免事后挑选？ | [体育研究](docs/sports-research.md) → [V4](docs/sports-v4.md) |
| 何时真正看见成交，当时能否按盘口跟随？ | [V5 时效](docs/sports-v5.md) → [V6 执行](docs/sports-v6.md) |
| 费后优势能否支撑资金容量？哪些证据算数？ | [V7 前向纸仓与独立复算](docs/sports-v7.md) |
| 如何让 AI 修改、复核或交接实验？ | [AI 工作台：技能、命令、诊断、实验与门禁](docs/ai/README.md) · [协作约定](AGENTS.md) · [研究评审](docs/ai-review.md) |

## 1.0.0-rc.1 · 研究与模拟版

### 有限时长前向观察（仅指定服务器）

完成下方初始化并冻结至少一个入选地址后，在项目根目录运行：

```sh
cargo build --release --locked --bin collect
python3 -u research/observe.py --scores data/scores-discovery-01.jsonl --hours 72
```

请替换为实际评分文件。该进程在前台运行，使用 `data/observation/lock` 排他锁，读取 `data/observation/status.json` 可见心跳、截止时间（Unix 秒）、每项最近成功时间、连续失败次数和最新报告位置。每轮任务结束后等待：共振筛选与模拟 tick、盘口各 5 秒，链上连续补采 15 秒，定向钱包 30 秒，全市场同步 90 秒，元数据 5 分钟，发现新地址和报告各 1 小时。采集调用本身需要时间，不保证实时。新地址不自动进入冻结名单。盘口优先采近期共振资产，否则抽样非短周期资产。链上数据仅供比对，检查 remaining 判断是否落后。

失败退避后重试，单个子命令超时 180 秒；不自动删除数据。每约 30 秒检查磁盘，空闲低于 20 GiB 或 data 总量达到 30 GiB 时停止发起任务，等待在途命令结束。Ctrl+C 或在项目根目录执行 `touch data/observation/STOP` 可停止；如使用停止标记，重启前须人工移除该标记。关闭终端、睡眠或断网可能中断观察；未安装自启动服务。重启同一命令将沿用数据库、冻结名单及相同实验的账本，但重新计时。观察期间不要并行手动启动相同采集或改动实验代码。报告、模拟费用仅为假设，程序不连接生产下单服务。

`run.py` 的 `evidence.json` 将同一实验的回测成交与前向模拟按信号 ID、策略版本、市场、资产、事件和时间核对。回测通过、逐笔配对且无未完成记录、覆盖至少 30 个事件及 3 个不同 UTC 信号日、配对模拟合计净收益为正，才标记 `ready_for_review`。缩短回测分窗不能替代实际观测日。未配对时净收益为未知，不能当作零收益。该报告仅供人工审查，不是交易授权，也不能证明输入来源或盈利持续性。

**未通过实盘验收。** 可从公开数据生成候选、信号、样本外报告、模拟账本及本地 HTML 面板。独立离线风控只处理假设订单；无生产交易接口。历史回填无法制造当时已知的信号或盘口，首次运行通常没有交易。

```sh
# 在项目根目录；全新环境先建立样本，以下均为有限次公开查询
cargo run --locked --bin collect -- backfill 3
python3 research/markets.py --limit 60
python3 research/positions.py --limit 12 --pages 3
python3 research/scores.py > data/scores.jsonl
# 冻结上一步名单，之后积累前向样本；盘口采样应当与信号采集并行进行
python3 research/books.py --limit 3 --rounds 2
python3 research/run.py --sync --strategy consensus --fee-bps 10 --paper-fee 0.005
```

每次运行输出独立的 `data/runs/<时间戳>/`，包括冻结名单、信号、钱包画像、回测与面板。`--sync` 先取元数据再增量追赶最多 20 页；`complete=false` 时后续继续追赶。单次命令不会启动后台服务。固定名单做前向实验，不要每轮重新筛选；独立保留输入数据库、盘口和版本以复现。`--strategy` 支持 `single`、`consensus`、`abnormal`。

`experiment.json` 记录名单、关联标签、关键模块的摘要及费用、份数和持有时长。`data/paper-<experiment_id>.sqlite` 只复用相同实验的模拟账本，不自动迁移旧账本。变更配置或升级代码前，先在原版本下处理未平仓记录；旧账本可用 `paper.py export --db 路径` 查看。示例回测每边 10 bps、模拟每份双边共 $0.005，两种独立假设不可直接比较。省略 `--paper-fee` 不读取或更新模拟账本，已开仓退出依赖后续 tick。报告拒绝属于正常研究结果，不等于命令失败。

| 阶段 | 说明 |
|---|---|
| v0.4 | [市场及结算证据](docs/markets.md) · [平仓汇总和筛选](docs/scores.md) |
| v0.5 | [单钱包、共振和异常买入](docs/signals.md) |
| v0.6 | [盘口采样](docs/books.md) · [分窗及双倍费用评估](docs/replay.md) |
| v0.7–0.8 | [模拟成交](docs/paper.md) · [静态面板](docs/dashboard.md) |
| v1.0 候选 | [独立离线风控与订单状态机](docs/execution.md) |

### 定向跟踪冻结名单

```sh
cargo run --locked --bin collect -- follow data/scores-discovery-01.jsonl
python3 research/run.py --scores data/scores-discovery-01.jsonl --strategy consensus --fee-bps 10
```

用实际冻结的评分文件替换上述路径。每次对至多 50 个不同的入选地址逐一请求 `trades?user=...`，每地址一页至多 100 条，首次只建首页起点；若 `complete=false`，下次执行会继续该地址的游标。返回其他钱包则整页回滚。与全市场采集合并去重，但不改变全市场游标；`progress` 中 `wallet:` 前缀是各地址独立进度。单次请求不保证低延迟。定向补采会过采样候选钱包，合并库不应直接用于推断全市场交易分布；如需无偏对照，请保留独立全市场样本。接收过晚的成交仍不得生成信号。

### Polygon 撮合事件交叉验证（实验性）

```sh
python3 research/polygon.py --blocks 10   # 当前链头向前留 3 块，单次取 1–20 块
python3 research/polygon.py --sync 3 --blocks 4  # 每次最多 3 批，每批最多 4 块，重跑接续
python3 research/polygon.py --compare-only  # 待 API 追赶后离线核对
```

只查询 Polygon 主网单个已观测交易合约和撮合事件主题，不叠加同笔交易的其他成交日志。根据回执推断 `side,token,makerAmount,takerAmount` 布局，方向决定现金与份数，数量按 6 位小数换算。支持 `--end` 指定历史终止块。数据保存在独立的 `data/polygon.sqlite`，不作为策略输入。

`--sync` 首次从距链头 3 块的最近批次开始，不以早期零散采样的最大高度作为连续进度。后续批量获取区块头，按请求 ID 关联后逐块检查父哈希，并核对事件区块哈希与时间。缺失、重复或错误响应均拒绝推进。`--sync` 只输出批次进度，避免每次扫描全历史；另用 `--compare-only` 核对成交。即使没有成交，区块检查点 `verified_blocks` 也与整批日志一起提交；出错不跨过缺口，分叉冲突需人工核对。3 块不是最终性保证；不能自动修复重组、检测节点漏报或证明全历史覆盖。

按交易哈希、钱包、资产、方向连接公开成交；重复组合记作 ambiguous，不计入匹配。份数相同且价格绝对误差 ≤ 1e-10 才记为 matched。未连接不等于不匹配：API 可能尚未覆盖。`rpc_seen_first` 只比较本机两次实际接收时间，受轮询顺序、历史回填和缓存影响，不能当作 RPC 相对速度或跟单优势。暂不支持连续订阅、断档补齐或手续费还原。

## v0.3 钱包行为画像

先用下方采集器建立数据库，再执行（Python 3.10+，仅标准库）：

```sh
python3 research/wallets.py > data/wallets.jsonl
# 按指定时间重算，过滤少于 10 条成交的钱包；替换为自己的 Unix 毫秒截止时间
python3 research/wallets.py --as-of-ms 1797675311165 --min-trades 10 > data/active.jsonl
```

只读打开数据库，按小写钱包地址逐行输出 JSON，标准错误输出截止时间、入选钱包数及其成交条数。默认截止为启动时刻；同时限制成交时间和首次接收时间，不把后补历史引入过去的信号。复现实验请保留数据库快照、截止时间、过滤参数和代码版本。

- `first_ts`、`last_ts`（Unix 秒）、`active_utc_days` 仅描述可见样本。`markets` 按 condition ID 计数，并非独立事件数。
- `turnover_usd` 是价格乘份数的总和；`cash_flow_usd` 是卖出额减买入额。金额和比例为十进制字符串。`top_market_fraction` 是成交额最大市场所占比例。
- `two_way_tokens` 统计既买又卖的资产数，`multi_outcome_markets` 统计交易过多个不同资产的市场数，`net_sold_tokens` 统计卖出份数超过买入份数的资产数。这些是行为特征，不能据此认定做市、套利或盈利。
- 缺少期初持仓、转账、拆合、赎回、费用和未平仓估值，`pnl_usd` 固定为 `null`。本版不输出聪明钱排名。

数据源抽查（2026-12-19）：Polygon 主网公开 RPC（chain ID 137）按 5 笔样本交易哈希查询回执，均成功且日志中能匹配钱包及 token ID。只验证了事后关联，未验证实时订阅、成交解码或延迟优势。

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
- 核对全量资金流水与事件净敞口，改进账户聚类和套利识别；验证真实费率、滑点和成交失败。
- 增加长期独立事件样本、匹配随机对照和滚动重训；当前只做冻结名单分窗回放。没有样本外和前向模拟证据，不发布实盘版。
