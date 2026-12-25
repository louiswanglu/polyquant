# 07｜钱包发现、持仓证据和可复制性

T01–T21 后的离线细化提案，待独立复核。只用合成输入，复用 [01](01-contracts.md) 单位、[02](02-strategies.md) 标签与 [03](03-acceptance.md) 门禁。唯一主问题：同预算换名单，COPY 相对 BASE 能否增加风险后严格大单且保留费后优势？不从盈利排名推断未来资格，不识别账户所有人。

## 1. 五路只产线索

以下大写类型均为字典，复数为列表。逻辑表共用 run、版本，非新增 T01 消息或 T02 写表。ID 为匿名字符串，时间为 UTC 整数毫秒，价格、金额、份额为 D 定点整数，开关为布尔；缺必需证据返回 unknown 和原因。冻结发现窗、分类、快照频次、各路页限和总行限，按 T03 当时已确认赛程映射。

Hit 主键 (channel,source_key,wallet)，另存 known_ms、seq、event?、condition?、evidence_id。只收发现窗内可见记录：

1. 全赛程成交：遍历 T10 已列条件，取开赛前核验 BUY 与 SELL 的 wallet。
2. 持仓截面：按条件双 token 扫描，取赛前快照 qty_u>0 的持有者，不证明买入。
3. 体育榜单：按冻结分类、周期及前 K 名截面取 wallet、rank；缺历史快照不拿今天补。
4. 公开活动：按冻结体育条件扫描已核验拆分、合并、赎回的参与地址，仅作为活动线索。
5. 冻结种子：取发现开始前已审核的匿名基线和研究候选清单，保留各自分区，导入时刻为首次发现下界。

按 (known_ms,seq,channel,source_key) 取每钱包首见，保留全部来源集合；分路报原始行、唯一钱包、独有及交集、钱包赛事对和赛事数，空赛事不造对。五路重合仍一人次地址记录，不算五票。

## 2. 截断不能证明零库存

Page 键 (wallet,stream,snapshot,cursor)，另含 [lo_ms,hi_ms)、next?、terminal、truncated、known_ms、rows。冻结每流快照与请求范围，从约定首游标顺 next 走；核对快照、相邻范围无洞、结束证明覆盖下界和上界。重叠行按稳定键合并，异值冲突封存。重复游标、漂移、空页无结束证明、来源硬截断或耗尽预算未完成均返回 Coverage{complete:false,reason,last_cursor,missing_ranges}；不凭短页停为成功。支持时间切片的假源遇截断按整数中点递归分半，预算共享，两半全证实才合并；同毫秒仍溢出即失败。

发现缺页单列渠道缺失；钱包历史另查双向成交及所有库存变动。只用截止前已知页；晚取得的历史不能生成旧信号。trade 走 T13 merge_trade；未核验、timing_only 不驱动状态。补充 Flow{op_id,wallet,event,condition,kind,token?,qty_u,src_ms,known_ms,seq,verified,ref?}，按 op_id 幂等，成交或操作的派生转账按 ref 排除重复；归属不清即断档。

## 3. 持仓状态机

Seed 键 (wallet,event,anchor_ms)，含 evidence_id、known_ms、verified、全条件列表及每条件两侧余额、历史反向和减仓标志。接受发行起点可证零且全程连续，或核验全量快照加此前行为证明；余额零本身不能抹掉旧平仓。锚点表示该时刻前状态，续接 [anchor_ms,决策时刻] 已可见前缀，含同毫秒截至当前 seq。需证明无漏流、顺序可靠；早于锚点的迟报先核对是否已计，无法确认则冻结。

按 (known_ms,seq) 逐项更新 Position(wallet,event,condition)={q0_u,q1_u,delta0_u,delta1_u,flags,label}，再汇总同簇同场全部风险，不跨地址借库存。缺证只记可见变动，余额 null。按下列优先级处理：

- 非正操作量、超卖、负余额或未知变换 → unknown，不截零。二元完整集 SPLIT(q) 两侧各加 q，MERGE(q) 各减 q，原子校验；转入加、转出减、核验赎回按实际销毁量扣指定侧。均非方向票，该场标记结构变化，后续禁发。例 (3,1) 合并 2 失败，两侧不写。
- SELL 扣已有量记 reduce，减至零仍保留减仓史。BUY 前若有同场反向、减仓、结构变化或其他盘口未排除风险则 mixed；否则全簇两侧原零且首次单向增加记 first_buy，已有同向再增记 add。双边买另记 two_sided。后见卖出不撤票，但取消尚未满足的反向冲突共识。

## 4. 簇、档案与冻结

Map(version,wallet)={review_group,partition,known_ms,approved}，只认冻结前核准的风险分组。组内合并，跨组须有显式独立审核对；未列、冲突、疑似同步但未复核均不作独立票。同步标志按冻结回看窗内同条件同向首买相隔≤1秒的不同赛事数≥3生成，仅供复核，不推断控制关系。簇合并取留出优先；拆簇不得解除继承留出。变更开新版本，不改旧票；发现分区污染停止验收。AGREE 按 T15 在 120000ms 内取独立第二票时价。

Profile(wallet,t) 复用 T13 的 [t−28日,t) 全字段及 broad、fast、large_signal 标签；另按 (arm,capital_u,wallet,segment,ask_bucket) 输出 CopyStats：首买场数、首个可执行占场数、missing/zero/partial/full、风险后 >100D 场数、已结成本与净损益、未结成本。取 T06/07 目标、T18 决策结算按键关联，缺测不记零；ROI 分母为已结成本，零分母 null。COPY30 对 COPY0 单独配对，满额同预算才报单位成本差；源买 $800、跟随仅 $100 不算大单。

Lifecycle(wallet,version,at_ms,from,to,reason) 只追加。发现28日→审核观察180日→T14 末28日整组合逐时净增重放→人工冻结→各臂空库预热180日→盲测30日→等结14日归档。留出永不参与；缺证隔离，冻结后不补位。首个可执行即占场；180日同组已知结算 n=99 尚缺1场，n≥100 仍须 L≥0.75。分臂报各阶段地址、簇、赛事及去最大贡献簇结果；主本金10万美元，逐日101场、相对增量及质量压力均按03，不足不延窗。

N 行、P 页、A 地址、E 同场候选票对、K 名额：排序扫描时间 O(P+N log N+E)，热门场 E 可达平方级；缓存排序后贪心最多 K×A 次线性重放。空间 O(P+N+A+E)，逐次释放试算账本。冻结页、行、票对和重放上限；超限输出 incomplete，不取前缀排名。T19/20 仅接收脱敏汇总。

## 5. 串行子卡（仅假来源）

W01 | 五路归并 | research/v8_wallet_discovery.py | discover(hits,window)→list[Candidate] | 验窗去重，留首见与渠道集合 | A五路各1条且榜单重复1条→1候选五渠道
W02 | 历史覆盖 | research/v8_wallet_pages.py | cover(pages,window,limits)→Coverage | 沿游标查范围，截断二分，共享预算 | 一毫秒窗仍截断→complete=false
W03 | 流水归一 | research/v8_wallet_flows.py | normalize(messages,flows)→list[Flow] | 调T13合成交，按引用排除派生行 | 同笔买3跨源两次附转入3→仅买3
W04 | 初始证据 | research/v8_wallet_seed.py | seed(snapshot,coverage,t)→Seed | 检查锚点可见性、两侧和历史标志 | t=10快照11才可用→unknown
W05 | 库存操作 | research/v8_wallet_inventory.py | apply_pair(position,flow)→Position | 校验双腿后原子写入并标结构变化 | (0,0)拆5再合2→(3,3)零票
W06 | 独立分组 | research/v8_wallet_clusters.py | group(mapping,pairs,t)→Groups | 按版本并组，继承留出，查独立对 | A与B同组且B留出→全组留出
W07 | 方向判定 | research/v8_wallet_direction.py | step(state,flow,groups)→Position | 先查簇风险再更新余额和历史标志 | 已证零买3卖3再买1→first_buy、reduce、mixed
W08 | 复制档案 | research/v8_wallet_copy.py | describe(history,targets,ledger,t)→CopyStats | 关联T13画像与T18成本，分臂计场 | 两场成本100D和100D+1→严格大单1场
W09 | 冻结迁移 | research/v8_wallet_lifecycle.py | transition(state,facts,t)→Lifecycle | 校验阶段边界与审核，追加隔离原因 | 冻结2席后1席断档→隔离1补位0
W10 | 样本审计 | research/v8_wallet_audit.py | summarize(stats,limits)→dict | 核预算，按臂按日折叠赛事，输出缺口 | 同日101笔严格大单含1场重复且其余独立→100场差1
