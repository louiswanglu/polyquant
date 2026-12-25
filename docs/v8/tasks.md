# 任务卡｜严格按编号串行，每次只交一张

本文件是核心层，非完整交付终点。全包执行顺序以 [工作队列](work-items.json) 为准。T02同时建01的多簇表；T13注入07的Seed与Map；T18同时写决策及全部参与簇。T21后实施专册和集成卡。

每张卡依赖全部前卡。范围默认仅指定两个文件，若须改第三个文件先提交依赖说明。执行顺序：读契约和卡→写失败测试→最小实现→隔离环境验证→提交交接记录。T01–09读01和04，T08起读03，T13起加读02。代码路径均为拟建。

## T01 输入单位与信封

- 前置：确认基线；先读根及 research 下 AGENTS.md。仅写 research/v8_types.py 和 research/test_v8_types.py。
- 固定接口：parse(raw_text) → msg（建字典前拒绝任意层重复键）；units(text) → int；validate(msg) → {ok,reason}；make_key(parts) → str。
- 实现顺序：先写单位转换，再做严格键集合和类型校验，最后核对复合键。只接受契约六种 kind；递归拒绝未知字段；空 cluster 只能为 null。
- 先写反例与断言：100.000000001 → 100000000001；100.0000000001、True、1e2、重复键、known<recv 全拒绝；两个含分隔符的不同键不碰撞。
- 仅指定服务器隔离副本根目录：`python3 -B -m unittest discover -s research -p 'test_v8_types.py' -v`。再执行首页全量门禁。
- 停止：本卡反例没有通过，或需要改前卡接口时停止。

## T02 隔离库与幂等写入

- 前置：T01 已验证。仅写 research/v8_store.py 和 research/test_v8_store.py。
- 固定接口：init(db,manifest)；append_batch(db,stream,items) → {inserted,duplicate,conflict}；load_after(db,seq,limit)；commit_results(db,stream,last_seq,watermark_ms,rows)；read_window(db,start_ms,end_ms,asof_ms,cut_id) → 按表名分组的行。 同时暴露不自行提交的 write_in_tx(db,stream,items)，见12。
- 实现顺序：按契约建立表、唯一键、索引与事务。测试用临时新库，输出严格按seq。重复消息保留首见；冲突只记故障并隔离，不更新内容。
- 先写反例与断言：同批两次 1→1；同键改价冲突1；在写事实后推进水位前注入异常，两者都回滚；错误schema拒绝；关闭再打开水位相同。
- 仅指定服务器隔离副本根目录：`python3 -B -m unittest discover -s research -p 'test_v8_store.py' -v`。再执行首页全量门禁。
- 停止：本卡反例没有通过，或需要改前卡接口时停止。

## T03 赛程与事件唯一身份

- 前置：T02 已验证。仅写 research/v8_identity.py 和 research/test_v8_identity.py。
- 固定接口：catalog(messages,at_ms) → {by_condition,rejected}；resolve_trade(msg,catalog) → {ok,event,reason}。
- 实现顺序：取当时已知最新且唯一版本，要求未开赛、开放、两个不同token、规则与时间明确；按赛事ID合并衍生盘口。跨源交易按标准核对。
- 先写反例与断言：同场主盘和衍生盘只计1场；相同队伍第二场不同ID计2场；token错配、同版本改开赛时间、冲突区块、未来版本均不能改变过去判定。
- 仅指定服务器隔离副本根目录：`python3 -B -m unittest discover -s research -p 'test_v8_identity.py' -v`。再执行首页全量门禁。
- 停止：本卡反例没有通过，或需要改前卡接口时停止。

## T04 订阅状态与盘口缓存

- 前置：T03 已验证。仅写 research/v8_book.py 和 research/test_v8_book.py。
- 固定接口：step(state,msg) → state；inspect_book(state,target,now_ms) → {status,reason,flags,book_seq_ref,age_ms}。
- 实现顺序：按condition和token隔离。先校验是否应订阅，再区分是否确有记录，再检查epoch、连续性、盘口和时钟。缓存只留最新完整版本及失效状态；未知不能退到旧快照。
- 先写反例与断言：合法年龄1500ms可用、1501拒绝；确认前1ms拒绝；断序后旧簿不可用，重新同步全量才能恢复；空卖盘与无快照不同。
- 仅指定服务器隔离副本根目录：`python3 -B -m unittest discover -s research -p 'test_v8_book.py' -v`。再执行首页全量门禁。
- 停止：本卡反例没有通过，或需要改前卡接口时停止。

## T05 固定精度深度

- 前置：T04 已验证。仅写 research/v8_depth.py 和 research/test_v8_depth.py。
- 固定接口：fill(asks,ref_u,rate_u,min_u,budget_u,lower_u=None) → {state,reason,cost_u,fee_u,shares_u,worst_u}。
- 实现顺序：逐行实现契约第5节；整数二分，不用浮点；区分错误数据与有效零；无成交时worst_u=null。读 src/bin/v7/depth.rs 作对照，不调用运行引擎。
- 先写反例与断言：必须逐条跑 04-fixtures.json 的 depth 数组；另测最高价恰好在cap、超过1单位、坏尾档、可用量不足最小量、含费预算绝不超。
- 仅指定服务器隔离副本根目录：`python3 -B -m unittest discover -s research -p 'test_v8_depth.py' -v`。再执行首页全量门禁。
- 停止：本卡反例没有通过，或需要改前卡接口时停止。

## T06 创建目标与有界时间窗

- 前置：T05 已验证。仅写 research/v8_targets.py 和 research/test_v8_targets.py。
- 固定接口：plan(lane,market,signal,ref_u) → targets；advance(target,state,now_ms) → WAIT 或终态。
- 实现顺序：按契约第4节生成目标；赛程档0，跟单五档。按(due,target)稳定排序；每个目标锁定首个合格簿；过期写最终缺测原因，未满窗保持WAIT。
- 先写反例与断言：5秒档在4999ms没有报价，5000ms可取；6500ms到达太迟；较晚更便宜的簿不能替换。开赛前恰好60秒拒绝。
- 仅指定服务器隔离副本根目录：`python3 -B -m unittest discover -s research -p 'test_v8_targets.py' -v`。再执行首页全量门禁。
- 停止：本卡反例没有通过，或需要改前卡接口时停止。

## T07 首个离线端到端闭环

- 前置：T06 已验证。仅写 research/v8_replay.py 和 research/test_v8_replay.py。
- 固定接口：run(messages,manifest,db) → {targets,quotes,fills,faults}。
- 实现顺序：只接收已解析合成消息，合并定时器与消息推进：到stop先超时，同毫秒先消费已排定消息的seq再处理due；等待中的目标每条消息后检查。将目标、终态和六档结果同事务落库；未到期不强行结算。 直接读取05标准输入，按 manifest.subscriptions 的三个时刻推进订阅状态，禁止一开始就视为已确认。 支持manifest.lane=market或copy；copy仅用调用者传入的已筛选trade，T07不自行挑钱包。
- 先写反例与断言：按04中的walkthrough构造一场两侧，核对每档和事件数；乱序旧消息不回填，进程重启结果一致。
- 仅指定服务器隔离副本根目录：`python3 -B -m unittest discover -s research -p 'test_v8_replay.py' -v`。再执行首页全量门禁。
- 停止：没有合成闭环前不得编写外部连接或引入钱包评分。

## T08 首份容量与缺测报告

- 前置：T07 已验证。仅写 research/v8_report.py 和 research/test_v8_report.py。
- 固定接口：summarize(db,start_ms,end_ms,asof_ms,cut_id) → dict；render(summary) → str。
- 实现顺序：按03的分母字典输出版本、窗口、完整性、失败漏斗、两侧深度、覆盖上下界；只允许白名单字段，禁止透出token、原始错误、钱包、路径。
- 先写反例与断言：105条：102缺测、1零、2超过100，覆盖3/105，上下界2到104；无母集时比例null。合成标识哨兵不能出现在输出。
- 仅指定服务器隔离副本根目录：`python3 -B -m unittest discover -s research -p 'test_v8_report.py' -v`。再执行首页全量门禁。
- 停止：本卡反例没有通过，或需要改前卡接口时停止。

## T09 可重复运行的离线入口

- 前置：T08 已验证。仅写 research/v8_cli.py 和 research/test_v8_cli.py。
- 固定接口：main(argv) → exit_code；仅支持 demo 和 inspect-demo。
- 实现顺序：demo只读内置合成样例，在指定空临时目录建库；inspect-demo只读验证同一demo库并重算。未知选项拒绝，不接受URL、运行目录或任意SQL；报告输出按键排序。
- 先写反例与断言：新目录demo成功，inspect-demo重算相同；非空目录demo、错误版本、缺必填项返回非0。重复两次不得新增记录。
- 仅指定服务器隔离副本根目录：`python3 -B -m unittest discover -s research -p 'test_v8_cli.py' -v`。再执行首页全量门禁。
- 停止：到此交付M0。未取得非作者审阅与远端验证，停在此处。

## T10 全赛程母集与来源接口

- 前置：T09 已验证。仅写 research/v8_universe.py 和 research/test_v8_universe.py。
- 固定接口：page(items,cursor,seen) → {events,next,complete,rejected}；schedule(events,asof_ms) → targets。
- 实现顺序：先做离线分页模拟器，核对体育分类、固定窗口、开赛时间、二元主盘、赛程ID；登记所有不合格原因；缺页不补零。参考 research/v7_ladder.py 的市场解析及边界，不以成交页充当全市场。
- 先写反例与断言：两页重复赛事、循环游标、漏页、延期、主盘缺失、同赛衍生盘口；任何覆盖断档日标unknown。
- 仅指定服务器隔离副本根目录：`python3 -B -m unittest discover -s research -p 'test_v8_universe.py' -v`。再执行首页全量门禁。
- 停止：本卡反例没有通过，或需要改前卡接口时停止。

## T11 公开行情适配与可观测性

- 前置：T10 已验证。仅写 research/v8_feed.py 和 research/test_v8_feed.py。
- 固定接口：normalize(raw,received_ms) → messages；reduce_subscription(state,notice) → state。
- 实现顺序：先仅接受合成原始样例，做订阅计划、申请、确认、首帧、断序、失效和重新同步。记录请求预算、排队、被丢弃数；WS与REST分开，不合并伪帧。参考 research/pregame_breadth.py 的 ws_snapshot/evaluate_depth。
- 先写反例与断言：缺确认、旧首帧、重连、超限、错误身份、乱序、重复帧；每项均产生唯一原因。
- 仅指定服务器隔离副本根目录：`python3 -B -m unittest discover -s research -p 'test_v8_feed.py' -v`。再执行首页全量门禁。
- 停止：真实接口文档、字段映射、授权、限频和资源清单未冻结则仅交付模拟适配器；不得猜URL、参数或启动订阅。

## T12 公开只读试采的保护逻辑

- 前置：T11 已验证。仅写 research/v8_pilot.py 和 research/test_v8_pilot.py。
- 固定接口：preflight(manifest,environment) → blockers；consume(source,limits,clock) → summary。
- 实现顺序：先实现不可联网的假来源和可控时钟；默认禁用。明确最大赛事、订阅、请求、时长、队列、磁盘下限；任一未写拒绝。触顶停止新增，保留故障与水位。
- 先写反例与断言：模拟429、断流、低磁盘、上游身份变更及超时均停止；假来源记录调用次数，拒绝时必须为0。
- 仅指定服务器隔离副本根目录：`python3 -B -m unittest discover -s research -p 'test_v8_pilot.py' -v`。再执行首页全量门禁。
- 停止：M1工程完成≠授权启动；真实适配与单次远端试采必须单独列差异、锁版本、核验环境并复核。

## T13 交易去重与行为档案

- 前置：T12 已验证。仅写 research/v8_wallet.py 和 research/test_v8_wallet.py。
- 固定接口：merge_trade(state,msg)；profile(history,cutoff_ms) → features。
- 实现顺序：仅用截止前已见且已核验消息，按簇、赛事和两结果分别累积可见买卖份额；按02规则输出频率、反向、减仓和覆盖标志。
- 先写反例与断言：跨源重复成交一次；同交易不同log分开；缺起始库存不能断言净持仓；未来卖出不剔除过去信号。
- 仅指定服务器隔离副本根目录：`python3 -B -m unittest discover -s research -p 'test_v8_wallet.py' -v`。再执行首页全量门禁。
- 停止：本卡反例没有通过，或需要改前卡接口时停止。

## T14 独立资格与钱包组合

- 前置：T13 已验证。仅写 research/v8_selection.py 和 research/test_v8_selection.py。
- 固定接口：eligible(history,candidate,at_ms) → {n,w,lower_u,reason}；rank(candidates,events,limit) → ranked。
- 实现顺序：实现02的Wilson与逐时组合净增，不读终局排名。常数与研究清单比对，按臂重建占场。
- 先写反例与断言：99胜/99仍冷启动；100胜/100通过下界；同毫秒结算不可用；新增独有1但抢占10应为−9，不能入选。
- 仅指定服务器隔离副本根目录：`python3 -B -m unittest discover -s research -p 'test_v8_selection.py' -v`。再执行首页全量门禁。
- 停止：本卡反例没有通过，或需要改前卡接口时停止。

## T15 慢衰减和独立共识

- 前置：T14 已验证。仅写 research/v8_signals.py 和 research/test_v8_signals.py。
- 固定接口：emit(state,msg,arm) → []或信号；pair(rows,left,right) → summary。
- 实现顺序：按02的单钱包、共识和高频规则，信号冻结在首次满足时；不同延迟使用独立目标。配对报告同时列缺测、左右独有和剔除最大簇。
- 先写反例与断言：同簇多钱包只一票；反向不算；超过窗口不追认；同场第二票晚到不能使用首票价格；相同数量/成本不满足时不报优势。
- 仅指定服务器隔离副本根目录：`python3 -B -m unittest discover -s research -p 'test_v8_signals.py' -v`。再执行首页全量门禁。
- 停止：本卡反例没有通过，或需要改前卡接口时停止。

## T16 外部定价与基线

- 前置：T15 已验证。仅写 research/v8_pricing.py 和 research/test_v8_pricing.py。
- 固定接口：fair(market,quotes,at_ms) → {p_u,groups,reason}；score(predictions) → {n,brier,baseline}。
- 实现顺序：按02去水与对齐，模拟两家独立来源；先输出校准研究，不产生资格。参考 src/bin/v7/odds.rs 的规则验证。
- 先写反例与断言：2.00/2.00为0.5；同上游多品牌仅1组；交换主客、加时不一致、过期、时间穿越全部拒绝。
- 仅指定服务器隔离副本根目录：`python3 -B -m unittest discover -s research -p 'test_v8_pricing.py' -v`。再执行首页全量门禁。
- 停止：本卡反例没有通过，或需要改前卡接口时停止。

## T17 结构性价差研究

- 前置：T16 已验证。仅写 research/v8_pairs.py 和 research/test_v8_pairs.py。
- 固定接口：check_pair(a,b,rules,budget_u) → {matched_u,margin_u,stress_u,reason}。
- 实现顺序：首版仅同条件互补两腿；按相同份额计算费用、深度和压力。不同场、相邻线和跨平台组合一律不支持。
- 先写反例与断言：0.48+0.49，零费100份、容量足够、预算充足时缓冲后2.50美元；一腿缺测不可配对；一腿仅50份时不可按100份算。
- 仅指定服务器隔离副本根目录：`python3 -B -m unittest discover -s research -p 'test_v8_pairs.py' -v`。再执行首页全量门禁。
- 停止：本卡反例没有通过，或需要改前卡接口时停止。

## T18 四档独立预算与结算

- 前置：T17 已验证。仅写 research/v8_portfolio.py 和 research/test_v8_portfolio.py。
- 固定接口：budget(state,signal,capital_u,at_ms) → int；settle(state,result) → delta。
- 实现顺序：只做合成或隔离反事实。按02第5节逐事件复算；记录部分成交、拒绝、现金和可见结算，保持每档独立。
- 先写反例与断言：10万本金单场≤500；亏损停机边界、并发双信号、未结算占用、重复结算、同毫秒不释放、错误结果隔离。
- 仅指定服务器隔离副本根目录：`python3 -B -m unittest discover -s research -p 'test_v8_portfolio.py' -v`。再执行首页全量门禁。
- 停止：本卡反例没有通过，或需要改前卡接口时停止。

## T19 独立复算与阶段报告

- 前置：T18 已验证。仅写 research/v8_audit.py 和 research/test_v8_audit.py。
- 固定接口：audit(inputs,results,manifest) → {ok,blockers,metrics,proofs}。
- 实现顺序：独立重算去重、费用、资金守恒、命中率及核心指标；不得直接调用生产评分函数作为第二份证据。输出03报告和反例差异，拒绝过期、版本错配和缺少水位。 T19另输出逐表证据 proofs（见11批准投影），无单表证明不得交付该明细。
- 先写反例与断言：伪造多1笔、改1单位费用、同赛事重复、未来结算、全损压力转负、零分母和缺1日均不得给出通过。
- 仅指定服务器隔离副本根目录：`python3 -B -m unittest discover -s research -p 'test_v8_audit.py' -v`。再执行首页全量门禁。
- 停止：本卡反例没有通过，或需要改前卡接口时停止。

## T20 只读研究面板投影

- 前置：T19 已验证。仅写 research/v8_view.py 和 research/test_v8_view.py。
- 固定接口：project(approved_summary) → sections；render_text(sections) → str。
- 实现顺序：只消费已验证的脱敏报告，按03栏目构建静态文本。研究和正式纸仓分列，标明时区、缺测与过期；不改现有GUI、不启动服务。
- 先写反例与断言：快照失败只显示不可用；模型0成交但有观察时不得显示无信号；四档金额不能相加；不泄露ID。
- 仅指定服务器隔离副本根目录：`python3 -B -m unittest discover -s research -p 'test_v8_view.py' -v`。再执行首页全量门禁。
- 停止：M2–M4交付只到研究报告；不得把任何分数连接到下单、晋级或自动调参。
## T21 全链路集成与最终交接

- 前置：T20已复核。仅写 research/v8_pipeline.py 和 research/test_v8_pipeline.py。T09继续只跑基础demo。
- 固定接口：simulate(manifest,streams,db_factory) → {market,arms,audit,view,blockers}。只允许 synthetic；db_factory为测试传入的隔离库工厂。 合成初始库存、关联簇映射及审核分区由streams旁表传入，见07；不依赖未来W卡代码。
- 顺序：T12保护→T10/11标准化→T01/02入库→T03/04身份盘口→T13画像→T14仅用训练段选名单并锁定→T15/16/17分臂→T06/07目标及T05逐档→T18预算和结算→T08/19汇总复算→T20只读投影。逐时推进，不预读未来。T07只接收该臂已筛选的触发信号和公用行情，T19合并各臂输出。
- 合成验收：A组无历史→cold_start；B组独立生成100场已在信号前核验、同组全胜、预热零未结的可执行观察，再送一次合格BUY、于触发和30秒各提供05左侧同价同量快照、报价合规且距开赛足够。运行前冻结合成名单；新事件四档均只能花101美元、202份，胜时各自净收益101美元。两个固定500美元档均部分成交，价差必须null。另设一例同价0.50、展示4000份、零费，两侧各按500美元买满1000份时单位成本差0，不能跨档相加。移除30秒快照，慢侧MISSING；把第100场结算改到信号同毫秒则冷启动；伪造一笔收益必须INVALID。测试只验证机械逻辑，不是策略通过。
- 远端隔离：`python3 -B -m unittest discover -s research -p 'test_v8_pipeline.py' -v`，随后跑03全量门禁。缺接口停卡报阻塞，不能硬编码结果。
