# 06｜公开只读来源：从原始页到可用证据

设计，待独立复核。位于 T21 之后；S01–S10 串行，只接注入的假响应和假时钟，不更改 T09、T21 的 synthetic 限制。真实接入默认 **BLOCKED**。下文“官”指官方文档，“仓”只证明旧实现怎样读，并非服务承诺。Polymarket 官网直读超时，官据为 Context7 收录的官方页面；未探测任何数据端点。

## 1. 先把缺口变成可见结果

按 03 冻结 run、版本、授权用途、来源优先级、分类与 UTC 窗 [a,b)、字段/时钟证据、费率、每源及共享出口预算、T12 全部资源界限和复核人。输入 Frame={stream:str,n:int,raw:text,request_ms:int?,recv_ms:int,known_ms:int}，n 是本地到达号。先拒绝递归重复键，十进制保留原词法交 T01（D=10⁹），禁浮点中转。按来源白名单投影，类型漂移隔离。src_ms 为事实发生时刻，recv 为首次收齐，known 为完成全部验证；要求 src≤recv≤known，不能以 HTTP Date、缓存年龄、拉取时间代替源时间。

输出 Batch={messages:list[dict],notices:list[dict],audit:list[dict],blockers:list[str]}。消息只取 01 六类，经 T01 校验、T02 按已知顺序单写；通知走 T11/T04。旁路逻辑表（仅内存，括号前两列合成主键）：page(run,page_id,stream,in_cursor?,out_cursor?,rows,complete)，evidence(run,arrival_id,stream,src_ms?,recv_ms,known_ms,state,reason)，ID/游标/枚举为文本，rows、时间为整数，complete 布尔。旁路不能算成交；来源无时钟不造 health，由本地检测器以检测时刻记 gap。需要持久化旁路与来源游标时，须先获存储契约同事务扩展，否则重启必断档。报告只送 T19 脱敏计数和原因。

## 2. 枚举赛事，不从有成交的盘反推

官：[发现市场](https://docs.polymarket.com/market-data/discover-markets)、[分页](https://docs.polymarket.com/api-reference/events/list-events-keyset-pagination)。Gamma GET `https://gamma-api.polymarket.com/events/keyset`，冻结 version（v1、v2 分清，不默认兼容）、limit=20 与全部筛选。首请求无游标，读 events，next_cursor 原样传 after_cursor，禁 offset；假源约定末页省略游标。循环、空串、空页仍有下一页、截断或预算到顶且未结束→unknown；短页不能证明结束。仓 `research/v7_scan.py:77,257` 的体育标签、只取未关、流动性排序及五页上限不可证明母集。

按版本遍历所有页，再按冻结体育分类和带时区 gameStartTime 转 UTC ms 归窗。以 gameId 对独立赛程的联赛、双方、场次、时间，核准后取稳定 event；按 game_id 再查同赛衍生盘。先查重复冲突，后过滤；同场不同 condition 只计一场。延期追加版本，缺主盘仍留分母。**BLOCKED**：须取得独立全赛程、终页及跨页一致性证明、分类覆盖和日界对账；否则仅报已发现集合，不能声称全市场。

仓 `research/v7_scan.py:32–73`、`research/test_v7_ladder.py:128`：conditionId→condition，clobTokenIds 与 outcomes 解数组或 JSON 文本，按索引绑定两不同资产；只取互补全场 moneyline，三路拆盘不算。segment、rules 取核验映射。事件与盘 active 且未 closed，盘 acceptingOrders 和 enableOrderBook 才 open。feesEnabled=false 且无矛盾才取零；true 要 feeSchedule.takerOnly=true、exponent=1、rate∈(0,1] 转 rate_u。两边 min_order_size 份数一致且正才转 min_u。确认完成记 confirmed_ms，T03 认定后 T10 在开赛前30分钟选最小 condition。**BLOCKED**：补齐官方变更时钟、单调 revision、规则及费用舍入与 01 一致的版本证据；缺费不估零。

## 3. 公开成交不等于可跟信号

仓 `research/v5_feed.py:28–92`、`sports_feed.py:40`、`test_v5_feed.py:11`：GET `https://data-api.polymarket.com/v2/trades`，冻结 user、limit=100，读 data，pagination.has_more 为真则 next_cursor→cursor。首轮仅建基线；以后沿页追至上轮锚点，旧流为空须到末页；补页只证连续性，追完才可知。逆序页内时间不得回升；找不到旧锚、循环或页头倒退记 gap。proxy_wallet 须匹配 user；condition_id/token_id/transaction_hash→condition/token/tx，timestamp 秒×1000，side 原枚举，price 美元每份、size 份分别乘 D。

旧样例缺 log_index，不能填0或按 tx 合并。仓 `src/bin/v6_direct.rs:138–145` 以区块秒转毫秒、logIndex/blockNumber 转整数，份额原量除10⁶、价为现金原量除份额原量。**BLOCKED**：核准接口版本与限额、公开链来源、合约事件及方向精度、区块终局与重组政策；不可精确表示则拒绝。只有 chain/tx/log_index 唯一且区块、时间、钱包、资产、方向、量价一致才 verified，交 T13；否则仅旁路。核验迟到12001ms 不补跟单。

## 4. 完整盘口与停机

官：[盘口](https://docs.polymarket.com/api-reference/market-data/get-order-book)、[推送](https://docs.polymarket.com/api-reference/wss/market)、[限频](https://docs.polymarket.com/api-reference/rate-limits)。仓 `research/v7_scan.py:265` 以 token_id 列表请求 `https://clob.polymarket.com/books`，按 market/asset_id 配对 condition/token，不依数组位置。`research/test_sports_probe.py:12` 的 timestamp 为毫秒文本→exchange_ms=src_ms；asks/bids 的 price、size 同成交单位，全档按 01 校验。REST 独立诊断，不拼 WS。

仓 `src/bin/v6_ws.rs:13,73,134`：`wss://ws-subscriptions-clob.polymarket.com/ws/market`，type=market，assets_ids 列表；逐资产记计划、发送、确认、首帧和首合格帧。仅收完整 book，epoch/seq→epoch/book_seq。跳号、换代、撤订、断流、丢帧或仅有 price_change 均失效，不沿用旧簿。心跳不刷新。T12 当轮停止；新批准轮次重订、重新确认并收新世代全簿才恢复。**BLOCKED**：需官方明确时间单位、序号作用域、确认语义、全量性与心跳/订阅限额；本地计数和 hash 不能替代序号。

官列每10秒 `/events` 500、`/markets` 300、`/book` 1500、`/books` 500。不能外推到 keyset 或 v2/trades。所有适用滑窗 (t−窗口,t] 先计共享消耗再预占，取官方和批准上限较严者；未知禁发。超限、429、超时、低磁盘停止，记录水位与冷却证据，不自动重试。

## 5. 结算和独立赔率

仓 `src/bin/v6.rs:445,821`：Gamma GET `/markets?condition_ids=…&closed=true` 唯一匹配，复核 event、rules、tokens 顺序与 closed；resolutionStatus/umaResolutionStatus 至少一个存在且均 resolved，outcomePrices 仅接受 1/0 或 0/1→payout_u。**BLOCKED**：须有官方终局支付及源时刻证明，才用 src_ms 作版本发 verified resolve；争议、各半仍未结，矛盾封存。T18 仅在 known_ms 严格早于决策时释放。

官：[The Odds API v4](https://the-odds-api.com/liveapi/guides/v4/)，GET `https://api.the-odds-api.com/v4/sports/{sport}/odds/`，固定 regions、markets=h2h、oddsFormat=decimal。id、commence_time、home_team/away_team 核对赛程；bookmakers[].key 查独立 group，last_update 带时区转毫秒，markets[].outcomes 按 name 对齐 tokens 后 price×D→decimal_u。参照 `src/bin/v7/odds.rs:1` 拒绝三路、加时不明。T16 要两独立组，年龄≤60秒、组差≤30秒。**BLOCKED**：需授权额度与限频、完整性、逐盘时间、独立血缘和赛制证明；需凭据的源不属匿名公开接入，本组仅假源。

## 6. 子卡（仅合成）

S01 | 输入守卫 | research/v8_sources_frame.py | decode(frame)→dict | 检查重复键、时钟、原词法再转单位 | 数量0.000000001→1，1e-9→拒绝
S02 | 请求预算 | research/v8_sources_limits.py | reserve(state,t,limits)→dict | 汇总共享窗口再预占，缺限额停 | 10秒限2，0和1已发，9999再发→停止
S03 | 全页扫描 | research/v8_sources_pages.py | scan(pages,limits)→dict | 固定版本追游标并登记每页 | 两页均返游标a→unknown
S04 | 赛事映射 | research/v8_sources_market.py | markets(rows,schedule,proof)→Batch | 先对场次再核规则费用，送T10 | 同场主盘和衍生盘各1→分母1
S05 | 锚点追溯 | research/v8_sources_trades.py | poll(pages,anchor)→dict | 校验钱包与秒序，补页只找锚 | 首页秒12，次页旧锚秒10→候选仅12000ms
S06 | 成交核验 | research/v8_sources_verify.py | verify(rows,logs)→Batch | 逐日志核身份量价与终局，按T13去重 | 同tx两条已证日志索引2和3→2笔，缺索引→0笔
S07 | 盘口同步 | research/v8_sources_book.py | reduce(state,frame)→Batch | 按资产消费确认和全簿，断序通知T04失效 | 同代序号7到9→gap且旧簿不可用
S08 | 结算核验 | research/v8_sources_result.py | resolve(market,row,proof)→Batch | 对顺序、终局与支付，送T18 | 已关且支付0.5和0.5→0条结算
S09 | 赔率对齐 | research/v8_sources_odds.py | align(market,rows,groups)→Batch | 按名称配两侧并交T16查组 | 两品牌同组均2.00和2.00→odds_unknown
S10 | 假源串接 | research/v8_sources_replay.py | replay(source,manifest,clock)→dict | 先T12再逐帧汇集前卡批次，验证T01并报缺口 | 缺磁盘下限→0次调用，首请求429→1次即停
