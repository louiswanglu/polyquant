# 12｜跨模块装配与生产研究验收 · design-2

适用：隔离研究、独立前向观察及其只读看板。不是生产就绪声明。旧任务 T21 是离线内核终点，不是系统交付终点。06–11 是增量插件，R01–R19 负责实际串联。总顺序以 work-items.json 为准；禁止用说明性示例替代真实证据。

## 1. 先确定哪些东西可以连接

```text
公开来源的合成帧 → S01–10 → 输入唯一写者 T02 + 来源证据 R02
                               ↓ 已提交 seq 与 cut
赛程 T10 → 事件身份 T03 → 订阅 T04 → 窗口 T06 → 深度 T05 → 容量 T08
库存证据 W → 画像 T13 → 名单 T14 → T15/T16 → 资格 → 逐档 → T18/E（独立账）
                           └→ P 探索预测、T17 互补对（禁止反写资格）
每个结果库只读切片 → T19+E09 → 汇总 T20 → R13 白名单 → D01–10 → 研究台
O01–10 独立监督，失效时先切断输入/发布，不让看板回读事实库。
```

一个版本只允许一个 mode。demo 沿用05固定样例；synthetic 只读人工构造流；offline_replay 仅允许已批准的隔离副本且不标前向；forward_observe 只在独立来源验收和授权后可规划。T09/T21 不增加任何联网开关。R层不得通过更改一个布尔值升级权限，必须由另一独立审批后的入口消费批准清单。禁止密钥、签署、真实账户和交易。

数值优先级：01–03 的主实验不由插件覆盖。第08章 P0 是探索预测的卖一基线；正式冷启动对照只叫 BASE。第09章 MIX、流动性减半、去卖一、执行延迟均单独分库，不取最好结果回填。市场容量、观察、影子、模拟、正式纸仓隔离。官方版本不符须新实验。

## 2. 字段边界和落库规则（T01/T02就要读）

schema_v=1为首次待建库。01为主表定义，附加来源证据用独立命名空间，不往T01塞第七种消息。所有 *_ms、*_u、seq、代次、序号是精确整数，非负，唯有损益、增量可为负；枚举按分册，布尔存0/1，禁止把布尔当数量。market.revision正整数，log_index允许0，height和book_seq正，epoch为非空文本。key用UTF-8紧凑有序数组；比较消息内容先递归按对象键排序，列表保持原序。未知字段拒绝，不把错误原文放报表。

附加持久记录：使用 T02 输入库同连接、同事务建立下列 ext_ 表，不依赖跨库原子提交。R02 为唯一附加写者，T02先暴露 write_in_tx(db,stream,items) 执行不自行提交的内部版本；append_batch 仍是原事务包装。T02建表时包含 decision_clusters。写前先校验01及版本，外键启用；同 run 内检查引用。

```text
ext_pages(run,stream,page_id,cut_seq,in_cursor?,out_cursor?,row_count,complete,known_ms, PK(run,stream,page_id))
ext_evidence(run,stream,frame_no,cut_seq,source_ms?,recv_ms,known_ms,state,reason, PK(run,stream,frame_no))
ext_notices(run,condition,token,epoch,ordinal,stage,at_ms,cut_seq, PK(run,condition,token,epoch,ordinal))
ext_records(run,namespace,object_key,revision,cut_seq,known_ms,body_json, PK(run,namespace,object_key,revision))
ext_cuts(run,cut_id,input_seq,asof_ms,generation,versions_json,state, PK(run,cut_id))
```

列类型按01规则：ID/别名、stream、游标、stage、epoch、状态、object_key、namespace、版本清单和JSON为文本；计数/时间/代次/布尔整数。?之外非空。source_ms=06.src_ms，frame_no=06.n，row_count=06.rows，cut_seq为当前输入已提交最大seq（无消息则0）。同一cut_seq可有多个无消息帧，另用(stream,frame_no)推进来源，cut必须同时记录所有来源frame_no与结果cursor。记录主键不能因重连复用，来源重启追加新代stream。

ext_records 的 namespace 固定为 07 的 Hit/Page/Seed/Flow/Map/Position/Profile/Lifecycle、08 的 cohort/sample/pred/label/probe、09 的 attempt/position/flow/mark/summary、10 的 Release/Lease/Sample/Cut/Incident；加前缀 W/P/E/O 区分同名；object_key=相应分册逻辑主键紧凑数组，revision从1递增，不覆写过往。W/P/E结果写各自独立结果库同形表，与该臂水位同事务；O写独立控制库。Lease实际写权必须在目标写库同事务校验，控制库副本仅审计。输入写者只写来源、库存证据等输入。缺少键定义一律阻塞，禁止任意对象透传。索引(run,known_ms,cut_seq)、(run,namespace,object_key,known_ms)，按场、簇和价桶维护滑窗，禁止逐笔扫描全部历史。

输入提交→消费臂逐一提交→监督者核对同一屏障及未结摘要→独立复算→最后发布cut。任意臂未到齐禁止发布；恢复先读最后完整cut，后续消息按重放ID幂等追到屏障，不能把离线重放填回实时漏窗。早于已提交known水位的新增材料只记当前获知时点与late原因；若已用于更早决定则INVALID。

## 3. 单步执行顺序（不得并行改变先后）

1. 按来源时钟和已知顺序校验。缺日志、未知库存、无独立簇、外部价过期分别标未知；只有相关臂拒绝，不能把缺赔率当否定全部COPY。
2. 先处理stop超时，再按seq处理同毫秒可见输入及订阅通知。每条输入后优先推进已在等待的目标；同刻计划到期再按(due,target)推进。t时点候选统计只看截至该条的前缀，结算释放严格<t。
3. 首个物理可行占场的顺序键是(check_ms,已处理seq,target)，不是源时间、最便宜价格或收益。T14按信号先后回放调度器，按实际检查完成顺序占场。即使同刻也不重开；同毫秒预算按01/02决策排序键重新串行。
4. COPY0 为 BASE 对 COPY 主比较的统一0秒档；30秒仅为独立衰减比较的主延迟。0/5/15/30/60秒不能混样。先产生物理5000档，再看资格、含费门槛和预算，再做独立执行压力。所有占场失败保留原因。
5. 先核验结算，结算记录 settlement.payout_u 为该仓实际回款总额，不是每份结果比例。无成交资格观察另由verified resolve联结，不能用0仓位制造胜负。按03分别输出全体和大单及压力指标。
6. 只有T19独立核验过的不可变同cut摘要可进入D；R13只复制已批准的11表字段，使用每run独立匿名映射，不带原始身份。无访问范围返回403；允许的区块缺失只在该区显示原因。

## 4. 快速验证与长期研究不混用

|独立里程碑|输入及停止|能回答 / 不能回答|
|---|---|---|
|L0 合成|05、04及下表全部测试|程序算得对，不证明有市场|
|L1 首24h|批准的只读小样，按来源统计订阅、缺测、时钟、额度|一条身份冲突即隔离；不拿24h当完整UTC日|
|L2 连续7完整日|预登记时刻与母集，按03给每日可判覆盖和上下界|已知上界<101可否定该采样规则的当日目标，不能外推所有时段|
|L3 14日|另开探索账，仅完整双侧计算30秒对0秒等额成本|共同事件不足100或去最大簇无样本→不足；不挑最优档|
|L4 30日、L5 90日|独立探索队列，分周看覆盖、延迟、容量和漂移|只产问题清单；不得提前查看冻结盲测或挪作资格|
|L6 正式研究|03的28+180+180+30+14=432日，单独冻结|任何加速、重选或改费率开新编号；不将探索样本移入|

L1小样上限100场，本身不能验证101场。L2不能复用小样限额，需独立审批完整母集计划；日量预算、预订阅和磁盘无法覆盖则先停。按日配对重采样固定生成器：预先登记10,000行×30列、每值0..29的有放回索引表，封存版本和摘要，所有实现读取同表；seed仅辅助追溯，不同算法不视为同表。未提供时不得发表区间。

## 5. 一次验收必须留存的反例

|注入|必要断言|
|---|---|
|同事务合法消息一条加坏消息一条|全部回滚，来源游标未变；重复合法批无新事实|
|时间相同、身份确认晚一条seq|前条不能借后条身份；在新时刻重新评估而非回填|
|某簇未结1900，双簇共识再花100|新单非大单，两簇各加100，总额只加100；重启一致|
|既有一场先亏后见到好钱包|保留原选择；不得覆写或只取赢家|
|历史99胜，当前结果同毫秒可见|仍冷启动，探索P2不可改变COPY|
|已结净赚50、未知成本100|最坏−50，不能通过；删除亏单独立复算失败|
|100大单+1笔恰100美元|只计100；任一日未达不能称30日持续通过|
|01/02两个快照请求乱序、过期、权限降级|不混读、不沿用旧明细、不泄露缓存计数|
|所有合成用例通过，外部时钟无官方证据|只可发设计及测试报告，禁止真实试采|

## 6. R组：逐张实现，不通过不得继续

R01 | 版本与参数加载 | research/v8_release_config.py | load(policy,run_manifest) | 校验schema、整数范围、未知键和冻结副本；模板的null不能授予权限 | network=true或缺primary→拒绝，不创建目录
R02 | 分片与持久化 | research/v8_release_archive.py | write_batch(namespace,records,barrier) | 建独立副库、唯一键与只追加版本，按12规定事务及故障处理 | 同键重复2次计1；主库已提交副库崩溃→全局切点不前移
R03 | 采集输入边界 | research/v8_release_ingress.py | ingest(frame,adapter,clock,quota) | 接S组、O05和T02；先计费再解析，验完写入；单源超限不绕到其他来源 | 缺任何批准项→请求0；虚拟第6个同秒请求被挡
R04 | 赛程覆盖对账 | research/v8_release_census.py | reconcile(schedule,feed,window) | 分开采样范围与已核验母集，事件按身份表合并；分日标记缺页 | 72与125重叠71→126；缺最后页时不得称全市场
R05 | 身份和初始库存接线 | research/v8_release_evidence.py | build_context(snapshot,flows,mapping,t) | 串联W01–07，按最早可证时刻供给T13，不用当前归属回填 | 晚到零库存不能追认首次买入；同簇两票只计一票
R06 | 样本投影防穿越 | research/v8_release_prefix.py | asof(stream,t,seq) | 按可见时间和seq截断，给选择、定价和执行各自的只读前缀 | 同毫秒seq=9的信号不得看seq=10，新结算不能释放本毫秒预算
R07 | 训练与名单封存 | research/v8_release_freeze.py | seal_roster(cohort,events,budget) | 重算候选净增，输出匿名排序、冻结时间和留出隔离，禁止回写名单 | 最大净增0→空推荐；退出不补席；留出混入→INVALID
R08 | 全臂调度 | research/v8_release_orchestrator.py | tick(manifest,inputs,barrier) | 先做BASE/COPY，再AGREE/FAST/FUSION；隔离MKT、PRICE、PAIR和P组，按水位推进 | 相同一场在两个研究臂各可记1次，主臂日计数仍为1
R09 | 执行与组合分库 | research/v8_release_scenarios.py | apply(targets,scenario,capital) | T18和E全流程按本金、臂、情景、horizon完全隔离，MIX只用原信号 | 500ms竞价消失→仅该情景减少；2秒压力档超时且不计有效零
R10 | 结算与冲正隔离 | research/v8_release_close.py | post(resolutions,cut) | T18、E08与E09串联，保存冲突证据，不删除原结算或原成交 | 重复兑付只入账一次，矛盾结果→封存、无新报告
R11 | 统计验证 | research/v8_release_stats.py | evaluate(cohorts,cuts,draws) | 实现03与08分块评价，报告每项缺口、失败与不可比；随机序列作为冻结输入 | BASE为0不报相对增幅；29日达标加1日缺失→不可判持续通过
R12 | 快速反证 | research/v8_release_gates.py | screen(window,quality,supply) | 按12里程碑输出诊断，不解盲研究结局、不复用数据 | 100场均大单仍少1；100已知加1未知不作失败上限断言
R13 | 审批投影与脱敏 | research/v8_release_projection.py | publish(cut,summary,extras,scope) | 仅收T19核过数据；D01/02逐表白名单，O07验新鲜度，原子切换 | 嵌套原始token或身份哨兵→拒绝整版，不能回退展示过期值
R14 | 研究台进程接口 | research/v8_release_server.py | serve_once(request,identity,clock,snapshots) | 在模拟请求上串D04→D05→D06→D07–10；HTML与API共用授权边界 | 未认证401；V读orders为403且无total；过期503；旧sid为409
R15 | 看板验收驱动 | research/v8_release_ui_checks.py | check_pages(rendered,expected) | 按路由×角色×状态矩阵验证DOM与数字；另留真实浏览器证据位 | 合成1场双侧可达只显示1场；桌面和360px需人工核对，未检查标未验证
R16 | 故障注入 | research/v8_release_chaos.py | simulate_fault(plan,event) | 进程中断、磁盘、乱序、恢复和O08–10联验；在独立副本重放 | 切点90，结果91→不可发布；旧代写入被挡；重建未结无重复
R17 | 负载与资源验收 | research/v8_release_load.py | benchmark(samples,limits) | 只用合成事件，逐阶段采集接收/排队/提交/发布延迟，三轮取最差 | p99=251ms不能通过；O03预算不足时不开始负载
R18 | 全链路合成演练 | research/v8_release_e2e.py | run_case(scenario,clock) | 只串真实实现不替换计费和审计，按12验收矩阵回放，输出独立证据索引 | 同一输入在故障前后金额和状态一致，错误快照不得进入Dashboard
R19 | 发布候选证据包 | research/v8_release_handoff.py | assess(proofs,approvals) | 逐项校验合同、执行版本、独立复核、限额、恢复及剩余风险；只生成放行建议，不执行操作 | 全部合成通过但无真实来源核验→REAL_BLOCKED，网络调用仍0
