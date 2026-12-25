# 03｜验收与停机手册

## A. 每卡工程验收（本次只写方案，没有执行这些命令）

本机只编辑和审阅。工作区基线 HEAD 16fd7e5，不含大量未跟踪模块，不能仅检出该提交当作当前工作树。先核对 git status --short、现有同名文件、上次交接及差异；本机无可用远端就停止，不在本机跑脚本。遵循 AGENTS.md、docs/remote.md，核验所有者已确认的主机密钥、用户、时间、磁盘、隔离目录和锁；禁止复制密钥或转发代理。只同步明确核准的源文件与测试清单，不打包整个脏工作树、账本、配置或服务。记录隔离基线、文件版本、测试数量、返回码和跳过原因。

在指定服务器隔离副本根目录，先执行任务卡单测，后执行以下两条。每条都必须检查退出码；新套件0个测试视为失败。先跑基线确认旧故障；新卡测试应先因预期缺失行为而失败，再最小实现，禁止靠跳过通过。

```sh
python3 -B -m unittest discover -s research -p 'test_v8_*.py' -v
sh tools/ai/verify.sh
```

统一门禁不能代替V8新测试。首版不改共享代码；一旦需改V6解析、V7或现有采集、视图、评分，停卡，另开影响分析和V6/V7关联回归。纯离线demo在T09后才可运行，DEMO_DIR由负责人提供并核对为全新空隔离目录。

```sh
python3 -B research/v8_cli.py demo --out "${DEMO_DIR:?}"
python3 -B research/v8_cli.py inspect-demo --out "${DEMO_DIR:?}"
```

回退：停止本卡新增工作，保留失败样例与证据，撤回仅本次受控差异或弃用隔离副本；不删除旧账本、不重置水位、不覆盖他人文件。验收只输出报告，不自动部署。

## B. 分母与报告键（T08先实现market，未实现区块返回null并解释）

|区块|必填键和口径|
|---|---|
|meta|schema_v,run_alias,window_start_ms,window_end_ms,asof_ms,mode,coverage_status,blocked_reasons；只展示脱敏别名|
|universe|scheduled_events,verified_events,missing_pages,identity_rejected,eligible_events；按event去重|
|books|targets,due,pending,missing,zero,partial,full,reason_counts；以每目标5000档计一次；截止未到单列|
|capacity|events,known_events,gt100,unknown_events,lower_count,upper_count,both_gt100,by_budget；分开市场、跟单、资格、风险、正式纸仓|
|timing|source,seen_n,paired_n,only_left,only_right,conflict,missing_identity,p50_ms,p90_ms,p95_ms,p99_ms；按升序第ceil(p×n)个|
|wallets|eligible_clusters,active_wallets,events,top_share,without_top_events；模型和对照分开|
|portfolio|arm,capital_u,opened,settled,pending,hit,lower_u,roi,realized_drawdown_u,open_cost_u,worst_pending_pnl_u|
|daily|utc_day,complete,events_gt100,turnover_gt100_u,hit_target,missing,all_turnover_u；一臂一档一日一行|
|audit|integrity_ok,insufficient_reasons,comparisons,evidence_status；不提供自动启用字段|

按事件折叠：已知任一侧>100记成功，另一侧缺测不影响“至少一侧”；两侧都已测且均≤100才记确定失败；其余未知。both_gt100只取两侧均>100。known_events=成功+确定失败；lower_count=成功；upper_count=成功+未知，仅限已列举母集，不代表全市场。若完整母集upper_count<101，按本策略每日一场一次的双百目标当日不可达；下界≥101也只说明盘口有容量，不是成交。

断言：已完成目标数=missing+zero+partial+full；每个目标只记一个最终主因，附加标志不相加。累计计数不能除窗口分母，意向键、日志、钱包×赛事、赛事和成交各自列分母。缺测占比、有效零、观察未满分别报告。金额按原始整数判断，不四舍五入计门槛。0/0为null。报表不输出原始交易、钱包、token、账本位置、连接信息或异常全文。

## C. 真实研究的四道门（设计值，须事先登记）

1. 工程：T01–09 离线合成通过，T10–12 证明断流、过期、身份失败、资源上限均能停；未给真实来源契约不能启动。
2. 供给：单独登记7个连续完整UTC日。先冻结支持的赛程分类、主盘、请求上限、缺测标准与独立账本，逐日给出上下界。任何缺页/中断均标不完整；首版要求每日可判事件覆盖率≥90%且母集完整才进入容量解释。若已知上界不足目标，报告该日失败；未知仍可能改变结论则证据不足。不能以延期补齐坏日。
3. 选择：独立发现28日→候选观察180日→按末28日净增选名单→各臂从空研究库同步预热180日→盲测30个完整UTC日→固定等14日。各段左闭右开，明确日历起止后才可冻结。预热与盲测跨界同场不再计；训练期间入选回放不是前向证据。没有足够新样本不降门槛。完整验证并非几天可完成。
4. 评价：主臂COPY，主本金10万美元，25/50/100万美元分别列，不能择优替代主臂。严格大单=按决策UTC日、风险后含费成本>100D、独立赛事；每天至少101场且对应周转>10100D。报告30日逐日明细，只有30/30完整且全满足才称持续达标。理论探针、对照、套利腿、拆单、跨档不能补数。

质量另判：至少100场大单已核验；全部非零成交（含小单）按事件等权Wilson下界≥75%，总净ROI=总已实现净损益/对应已结算含费成本>0。另列大单子集。未结按全损加入成本和负样本重算，去掉最大正贡献簇后仍须净正（空集证据不足）。多簇以触发簇归因，不重复计。实现净值=初始本金+累计已结损益；实现回撤=此前峰值−当前实现净值的最大值，另列未结全损压力。

增量另判：同窗COPY比BASE严格大单场数增加≥25%，BASE为0只报绝对差，不能称相对提升。两臂按共同UTC决策日配对，包含完整零单日；以日为整块，有放回抽30日，重复10000次，预登记固定抽样器版本与种子81001。统计场次差和COPY净损益，各排序取第250与9750项，两个下界均须>0；压力口径同验。日期相关性或样本不足标限制，不能称保证。其他臂探索性，不抵消主比较失败。

结果状态只有 INVALID（污染/复算错误）、INSUFFICIENT（资料不足）、NOT_MET（有效证据未达标）、OBSERVED_PASS（仅这轮研究达标）。按先校验完整性、再按每项独立判断输出全部原因；没有自动晋级。

## D. 单独冻结清单

参照 docs/ai/templates/experiment.json，每实验独立ID与版本，逐项写 owner、假设、可推翻条件、唯一变化、代码与依赖版本、数据授权、市场分类、来源时间语义、身份规则、费率、名额、匿名名单摘要、簇映射版本、固定留出、订阅和请求预算、磁盘界限、窗口、时钟、风险、停止条件、未结算压力、复核人。缺任何必填值→BLOCKED，不生成虚假freeze。

真实源适配附录必须有：官方文档版本、真实字段→01字段的逐项映射与单位、分页终点、限流、断序/重连语义、可公开的合成响应和错误样例。不能确认就不要写连接代码。保留既有 breadth-ws-v1 约定，不复用其留出数据作调参。

## E. 交接模板

```text
任务ID / 状态（NOT_STARTED、RED、GREEN、REVIEWED、BLOCKED）：
隔离基线 / 本卡准确差异 / 未动文件：
先失败的测试与预期原因：
单测 / V8全量 / 统一门禁：命令、退出码、测试数、跳过：
合成样例期望 vs 实际 / 独立复核人及结论：
尚未知 / 未获授权 / 回退方式：
下一个唯一任务 / 若阻塞需负责人回答的一件事：
```
