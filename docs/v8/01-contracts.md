# 01｜共同契约 v1 · 任务卡不能自行改口径

状态：设计草案，适用于离线合成测试。文中常量是研究提案，不是已批准配置。冲突处理：安全规则 > 本契约 > 任务卡 > 例子；若出现矛盾，记录 BLOCKED，不自行选最宽松解释。

## 1. 唯一实现路线

V8 首版为隔离的 Python 研究流水线，沿用仓库 research/ 下扁平 v8_*.py 和 test_v8_*.py。函数参数用普通字典/列表/整数；核心纯函数不读网络、时钟、环境、全局可变状态或数据库。时钟由调用者传入。仅存储模块访问独立 SQLite。每个模块一个配套测试文件，测试只用合成数据和临时库。不加依赖、不改 Cargo、不把 Python 研究原型当低延迟执行引擎。

数据流：来源适配 → 标准消息 → 去重持久化 → 身份/时钟 → 日程或钱包触发 → 取当时已知的盘口 → 逐档成本 → 观察结果 → 独立策略与预算 → 核验结算 → 脱敏报告。源不可得时只能运行合成路径。禁止从最终盈亏反推选择、从 V7 成交样本推全市场，或用 timing_only 触发交易。

## 2. 消息格式与键

所有字段必填，? 表示键仍须存在但值可为 null。时间一律 UTC 整数毫秒；金额、价格、份额、概率、费率均按 D=1_000_000_000 的整数保存。美元100写作100000000000。外部十进制字符串最多9位小数，拒绝布尔、浮点、科学计数、负数、重复键、溢出、静默截断；单值存库前查有符号64位范围，乘法用宽整数。除时间与数值，标识符都是非空字符串；合成标识不仿造真实地址。

标准信封 = {v:1, run, kind, source, key, src_ms, recv_ms, known_ms, body}；src_ms 是源时间，recv_ms 首次接收，known_ms 是完成解析且可用时刻。三者非递减，来源时钟缺失或异常拒绝。输入顺序由单写者分配递增 seq；按 (known_ms,seq) 推进，不按源时间重排。迟到不能改已发出的决策。

|kind|body 字段（字段名固定）|key 的逻辑组成|
|---|---|---|
|market|event, condition, tokens:[t0,t1], segment, start_ms, confirmed_ms, open, rules, min_u, rate_u, revision|condition + revision|
|trade|event, condition, token, wallet, cluster?, side:BUY/SELL, price_u, qty_u, chain, block_hash, height, tx, log_index, verified, timing_only|chain + tx + log_index|
|book|condition, token, epoch, book_seq, exchange_ms, asks:[[price_u,size_u]], bids:[[price_u,size_u]], complete|condition + token + epoch + book_seq|
|odds|event, condition, rules, group, decimal_u:[o0,o1], tokens:[t0,t1]|group + condition + src_ms|
|resolve|event, condition, rules, tokens:[t0,t1], payout_u:[p0,p1], closed, verified|condition + revision（revision 取信封 src_ms）|
|health|stream, state:up/gap/down, since_ms, reason|stream + since_ms + state|

复合键不是直接拼字符串；用有序数组的紧凑 JSON 文本，按字段表顺序编码，不含空白。事件 event 是经过赛程交叉核验的同一场比赛的稳定ID，不能仅凭队名合并；同赛衍生盘、-more-markets 映射到一个 event。condition 是结算条件；token 是结果资产。输入 market 的 tokens 顺序一经核验不可交换。规则、队伍、加时、盘口线、开赛时间或唯一性存疑→identity_unknown，暂停该事件；变更只追加，不覆写历史。

信封唯一键 (run,source,kind,key)。同键同源时刻同内容重发保留最早接收，不比较重收时刻；同键不同内容→conflict，隔离该键及相关事件。跨源 trade 按 chain/tx/log_index 合并，要求区块哈希、高度、钱包、条件、资产、方向、数量、价格、源时间全部一致，保留首个已核验可用版本和各路时刻。缺日志序号只能做旁路统计。后见冲突不删原决策，追加污染事件，阻断该轮验收。

## 3. 账本结构（逻辑列，非线上迁移）

每个 run 独立目录与新库；每个策略臂×本金独立结果库，公共输入只读，不共享仓位或资格。下列列中标识、原因、枚举和 *_json 为文本，其余数值为整数。复合主键括号内按顺序；主键非空。所有时间窗口左闭右开。

```text
runs(run PK, schema_v, phase, manifest_json, created_ms)
messages(seq INTEGER PK, run, source, kind, key, src_ms, recv_ms, known_ms, body_json, UNIQUE(run,source,kind,key))
faults(run, seq, reason, event?, detail_code, PK(run,seq,reason))
cursor(run, stream, last_seq, watermark_ms, PK(run,stream))
targets(run, target PK, lane, event, condition, token, signal?, trigger_ms, due_ms, stop_ms, horizon_ms, ref_u?, segment)
quotes(target PK, status, reason, book_seq_ref?, check_ms, age_ms?, coverage_ok)
fills(target, budget_u, policy, state, cost_u?, fee_u?, shares_u?, worst_u?, reason, PK(target,budget_u,policy))
decisions(run, arm, capital_u, event, target, at_ms, cluster, segment, budget_u, cost_u, shares_u, reason, PK(run,arm,capital_u,event))
decision_clusters(run, arm, capital_u, event, cluster, is_trigger, PK(run,arm,capital_u,event,cluster))
settlements(run, arm, capital_u, event, known_ms, payout_u, pnl_u, PK(run,arm,capital_u,event))
```

book_seq_ref 指 messages.seq，不是交易所序号。signal 是源消息 seq，纯赛程为 null。target = [run,lane,event,condition,token,signal,horizon_ms,trigger_ms]。必要索引 messages(run,kind,known_ms,seq)、targets(run,due_ms)、decisions(run,arm,capital_u,at_ms)。试验小规模可从消息构建内存索引，禁止每笔全表扫描。每库只允许一个写者；结果库内 target 关联冻结输入清单和对应快照副本，不指向可变运行库。

decisions.cluster 只存触发簇用于归因；decision_clusters 保存所有参与簇，外键指向同决策，至少一条且恰有一个 is_trigger=1 并与主行一致，单簇也写。多簇逐簇全额计风险；总账只从主行求和。targets.ref_u 仅市场空簿或不可观测可空；有效金额计算必须非空。原型尚无已部署旧库，此定义为新建库初版，禁止原地升级。

每个输入批次先验证→写入/冲突隔离→推进对应 cursor，同一事务提交；错误全回滚，重复输入不增加事实。结果与消费水位同事务，崩溃后重放已持久化研究消息必须完全幂等。实时重启记录 gap，从新水位开始，离线回放不能冒充实时。schema_v 或 manifest 不同拒绝打开，不自动迁移；无可写空间、锁冲突、权限不明、来源断档均显式失败。

T02附加约定：rows 是白名单表名→行字典列表，目标、报价、各档、决策与结算按主键校验幂等；同键内容不同整批失败。read_window 按目标 trigger_ms 关联报价及深度、决策按 at_ms 取同窗、结算按关联决策且截至 asof_ms 可见；消息按 known_ms。T01 parse/units 非法值抛 ValueError，validate 对象返回 {ok:false,reason:稳定代码} 或 {ok:true,reason:null}。T04 step 额外接受内部订阅通知 {condition,token,stage,at_ms}，stage=planned/requested/ack，非第七种持久化消息；demo按05的manifest重建。T07的run只接收标准消息和manifest，T09从05解析后传入。 T02与T08必须显传相同 (start_ms,end_ms,asof_ms,cut_id)，end_ms≤asof_ms，cut 必须存在且对应冻结版本，过滤结算 known_ms≤asof_ms 和该 cut 水位。相同窗口等结后用新 cut，不改旧报告。T02/T09 demo 默认 cut_id=demo-cut-1，水位由实际提交末seq产生。

## 4. 三条不同的时钟

1. 赛程容量 lane=market：每场在开赛前30分钟取一次，限定赛前二元胜负主盘；只在该时刻已确认且开放的市场中按 condition 字典序选首个，两端分列。没找到也保留母集分母和原因。ref_u 取在决策窗口内首次合格盘口的卖一（仅用于估计该快照的深度），窗内无合格簿或无卖盘时 ref_u 为 null，前者 MISSING、后者 ZERO；此路径不代表跟单。
2. 跟单 lane=copy：仅已核验 BUY，非 timing_only，源至首次可见≤12000ms，已有身份；trigger_ms=max(信号known_ms,该版本confirmed_ms,市场known_ms)。基本档0和5/15/30/60秒分别建 target，30秒为慢衰减主研究档。入队时从源到 trigger 仍须≤12秒。延迟档是独立反事实，不拿30秒数据走V7的12秒实时门槛。ref_u=源成交价。
3. 决策：due=trigger+horizon；stop=min(due+1500,start−60000)。只允许 [due,stop) 内实际检查，且 check_ms+60000<start_ms；提前失效记 too_close。取 due 时已知的最新完整盘口；若不合格，只能随新消息顺序等到第一份合格盘口，不能在窗内挑最低价。每次检查同时要求 confirmed_ms≤exchange_ms≤recv_ms≤known_ms≤check_ms，跟单档 exchange_ms≥trigger_ms（赛程档已有预订阅可使用确认后且满足新鲜度的触发前快照），0≤check_ms−exchange_ms≤1500。记录计划与实际检查差；逾期不能回填。为避免同一时刻看到未来，已处理 seq 才可见。

同一资产按已验证的来源优先序、epoch、序号维护有效快照；断序、重连、撤订或 gap 立即失效，必须收到重新确认的完整快照；不能将心跳当作盘口更新。首版仅接受完整簿，不自行合成增量；生产适配必须证明完整性。记录计划订阅、申请、确认、收到首帧、首个合格帧的时刻，缺一步为 null。

拒绝优先级：identity_unknown → clock → gap → too_close → not_requested → pending_ack → absent → invalid_book → before_confirmation → stale → late_check。按事实保留其余标志；无订阅证据用 subscription_unknown，不凭无行推断未订阅。过期、坏簿、缺费率或缺最小量是 MISSING，金额全 null；已核验有效簿无卖盘、超过追价、深度或最小量不足为 ZERO，金额为0。有效成交 PARTIAL/FULL 记实际金额。满额比较容差≤0.01美元；严格大单按未格式化 cost_u>100D，绝不以100美元封顶档测此项。

## 5. 精确逐档算法（与 V7 对照，不复制运行数据）

输入 asks 严格升序、不重复，bids 严格降序，买一<卖一；价格在(0,D)，数量>0，0≤rate≤D，最小份额>0。先全量校验，坏尾档也拒绝。ceil(a,b)=(a+b−1)//b，全部非负整数。

```text
cap = ref + min(D//50, ref*3//100)
逐档 (p,size)，p>cap 时停止；每档可取 size//4
f = ceil(rate*p*(D-p), D*D)                       # 每份费率成本
若 lower 非空且 (lower-D//200)*100 < (p+f)*103，停止
cost(q) = ceil(q*p,D) + ceil(q*f,D)
二分 [0,size//4] 取最大 q 使 cost(q) ≤ 剩余预算；q=0 跳过
若 lower 非空且 (lower-D//200)*q*100 < cost(q)*D*103，停止
累计 q、cost(q)、ceil(q*f,D)、最差价；结束后总份额<min_u 整笔 ZERO
```

物理层 lower=null；策略层不得用 null 绕过资格；预算层重新逐档计算，不能线性缩放。深度档100/200/500/1000/2500/5000美元；评估物理>$100用5000档。赛程双边只报告任一边和两边都可达的事件数，不能相加，也不能当成两腿同步成交。若费率模型不匹配已冻结版本，停止而非套用默认费率。
