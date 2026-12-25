# 11｜V8 独立只读 Web Dashboard 实施规格

设计待复核，T21 后另建，不改变 T20 静态输出、旧 GUI、运行库或服务。先验证反例：05 一场两侧 101/102 美元，市场成功 **1 场**，正式订单 **0**；研究观察存在不能写“无信号”。页面不产生研究结论。

## 入口和数据边界

仅指定服务器隔离环境；未来另批后独立进程只绑定该机 127.0.0.1，经受控隧道和已认证同源入口访问，禁止公网监听、本机启动、开放跨域或直连绕过鉴权。每次请求先验入口身份、授权运行范围及角色，默认拒绝；不信任客户端角色头。只允许固定静态资源、下列页面和查询 GET；拒绝其他方法 405、未知路由 404。无下载、写入、重跑、交易、调仓、晋级或调参入口。外部文本仅作转义文字；不输出原始地址、交易、token、路径、异常或连接信息，日志仅留路由、状态码、耗时。

T21.synthetic → T19 复算 → T20 批准脱敏摘要 → 新建只读投影 → 内存快照 → 页面。核验来源、版本、水位、冻结清单和授权，不解析展示文本，不读事实库。T08/19 摘要不保证有明细；下列扩展表是**拟议批准输入**，先注入同形假来源，真实接入缺契约即 BLOCKED，不反查原表。研究、正式纸仓分栏，后者未接入显示不可用。

### 快照与查询

- Snapshot={dash_v:1,sid,manifest_alias,watermark_ms,built_ms,expires_ms,meta,audit,tables,reasons}。meta、audit 和汇总表逐键沿用 03B；sid 与别名为运行内不透明短串，时刻为 UTC 整数毫秒。tables 为表名到行数组；未提供区块用 null 加原因，空数组表示确无行。计数为非负整数，开关为布尔，原因和状态为固定枚举；01 的 `_u` 在内部为整数，线上用十进制整数字符串，D=10⁹，比较后才格式化。比例传分子分母，零分母显示“—”。 reasons 为缺表名→原因，支持 not_collected/not_applicable/unverified/forbidden。见 [dashboard-fixture.json](dashboard-fixture.json)，snapshot是投影成品，外层checks仅为测试指令。

- 每张表限定单 run_alias。扩展表粒度与最小列：market(event_alias,side,budget_u,state,cost_u?)；profile(wallet_alias,cluster_alias?,active_days,events,flags,coverage_ok)；intent(signal_alias,event_alias,arm,trigger_ms,horizon_ms,state,reason)；decision(arm,capital_u,event_alias,at_ms,budget_u,cost_u,shares_u,reason) 左连同臂同档同场 settlement(known_ms,pnl_u)；pair(event_alias,matched_u,margin_u,stress_u,reason)。market、intent 分别按前三列、信号×臂×延迟唯一；其余按钱包、臂×本金×场、场唯一。键冲突拒收。另按唯一维度提供资格(wallet_alias,arm,segment,price_bin→n,w,lower_u)、流量(source,hour_ms→buy_n,sell_n,buy_u,sell_u,gap)、风险(arm,capital_u,at_ms→O_u,W_u,S_u,R_u,P_u)、延迟(signal_alias,arm,horizon_ms,budget_u→state,cost_u?,shares_u?)；流量跨源归首个核验来源，风险取同毫秒末状态。 决策、结算、画像、风险及主漏斗仅允许 scenario=baseline、horizon_ms=0；其他执行压力另建sid，不混读或相加。intent及delay专表按显式延迟键查询。资格、流量、风险、延迟表命名 qualification、flow、risk、delay；settlement键包含arm、capital_u、event_alias。

- GET /api/v8/{route}：overview 首次返回授权快照 sid；后续必带 sid。只接收该页声明的 arm、capital_u、utc_day、wallet_alias、reason、horizon_ms、budget_u、source 及 page（从1起，每页50）；未知、重复、越界参数 400。返回 {sid,meta,status,summary,series,rows,total,page,reasons}；先按冻结窗口、臂档和日取整组，再算汇总与序列，最后按主键升序分页。原因只筛明细，标注筛后 total；无匹配返回 200 空页。时间左闭右开，消息按 known_ms、目标按 trigger_ms、决策按 at_ms、结算归决策且截至 asof_ms 可见。局部筛选不改变整轮审计。 budget_u仅markets/pairs取01六档，source仅health/flow取冻结来源别名。概览不允许任意本金替代主档。

- 仅内存缓存，键为权限范围、sid、路由和规范参数；客户端不存盘。完整校验后整批替换并清旧缓存。换版 409 要求重载 overview；来源失败、版本错、水位缺失、now≥min(expires_ms,built_ms+60000) 或未来生成均清屏返回 503，只留不可用和重试。未登录 401、越权 403 清屏且不返回总数。首载骨架；刷新丢弃旧请求迟回，缺区块局部不可用，缺日断线，零值画零，WAIT 与 MISSING 分列。 每次读取及缓存命中重验，不能只在发布时检查。

## 页面清单

路径为 `/` 加短码。V=获授权摘要读者；A=另获明细权限，含 V。服务端按页及字段裁剪，V 不得获取个体别名或明细链接。各页顶栏固定模式、冻结窗、截止、水位与证据状态；以下按首屏→图→下钻顺序。

|路由·权限|布局、口径、交互与特例|
|---|---|
|overview V|COPY 10万主卡：达标日/预登记30日；日历格点日进 capital。完整零单与不完整日分别标零、未知，不按可见天数缩分母。|
|markets V|MKT 母集卡、两侧六预算堆条；切预算看独立场已判/已列及上下界。任侧>100即成功，两侧都已知且≤100才失败，否则未知；缺页不外推。|
|wallets V|活跃钱包、合格簇分卡；按臂画触发簇独立场占比，分母为已归因独立场；切去头部对照，未知簇另列。A 可选匿名钱包。|
|wallet A|必传 wallet_alias；截止前28天活跃日历、买卖变动与组资格表；切臂看180天同组 w/n、lower_u。99/99仍冷启动，库存未知不报净仓。|
|flow V|来源×时段热图、买卖份额双条；切日看已核验去重日志中 BUY 占比，跨源同日志一次，timing_only 排除。断流留白。|
|signals A|按臂和延迟列触发→到期→终态漏斗；5000档每目标一次，缺测率分母为已终态；点主因看意向，附加标志不累加。|
|orders A|单臂单档决策表、拒绝原因条；非零成交/全部决策，点行看预算与含费成本，部分成交保留，恰100非大单。|
|positions A|按臂档展示截至快照的未结成本、账龄柱及赛事表；未结/全部非零开仓。展开核验状态，争议仍占款，未结损益为空。|
|strategies V|冻结臂矩阵、共同完整日差值图；选比较看 COPY−BASE 场差和区间，BASE=0仅绝对差；PRICE 同场核验不足100不报改善。|
|capital V|选臂，四档分列日周转线与独立场表，点日看严格大单；每日≥101场且对应周转>10100美元才达标，缺日阻断持续达标，不合并本金。|
|pairs V|分签：COPY30/0 同信号全集列独有和缺测，仅双满额算单位成本差；PAIR 共同份额散点，1秒存活/初始正差场。切换看单腿压力，缺腿未知。|
|health V|来源水位、订阅阶段条和延迟分位线；切来源看 paired_n/seen_n 及断档，分位仅用有效配对，未确认不算零延迟。|
|risk V|选臂档，O/C、W/C、S/C、R/C 条与实现回撤线；展开02预算最小约束、未结全损压力，P≤−C/10标停开，不提供解除。|
|experiments V|冻结窗口轴、版本差异表；选择已授权比较看共同完整日/计划日、阻断原因及03四态。不可比禁叠图，OBSERVED_PASS不晋级。|

### 批准投影（T19→T20→R13→D）

T19以只读同切点输入和冻结版本独立计算每张表的键集合、来源水位、行数、金额与空值分布，验证逐行值及去重。输出 proofs[table]={cut_id,schema_v,manifest_alias,input_seq,asof_ms,rows,content_digest,verified}；摘要采用冻结的标准化序列化和项目批准的校验方式，未指定则生产禁止发布。T20仅转交批准字段与独立证据引用。R13按表重核键序、行数、版本与摘要；缺证区块输出null+unverified，若是meta/audit或存在冲突、串切点、非法字段，整版拒绝。proofs仅供内部校验，不回传。R18必须用真实复算生成证据；D单测用合成已投影成品。V权限只接收聚合计数和图表，响应不得含个人或单场别名。

### 交付检查

≥1024px 左导航双列，以下折叠导航单列，360px 表内横滚并固定首列。键盘可完成筛选、翻页、展开和返回，返回恢复焦点；图配同值表、文字状态和纹理，更新由读屏播报。逐页核对空、零、缺测、权限、过期、窄屏与键盘路径；跨页同 sid 同口径对账。按03A仅远端隔离验证，非作者复核前不发布；回退撤独立入口，保留原报告与水位。

## 子卡（T21 后串行，仅合成输入）

D01 | 快照校验 | research/v8_dash_schema.py | validate(snapshot,now_ms)→dict | 核版本、白名单、时钟与唯一键 | now=expires=9000→过期拒收
D02 | 批准投影 | research/v8_dash_project.py | project(summary,extra)→dict | 映射03区块并隔离缺表 | profile缺失→不可用而非0钱包
D03 | 窗口查询 | research/v8_dash_query.py | query(rows,params)→dict | 校窗、稳定排序、汇总后分页 | 51行取第2页→1行且total=51
D04 | 权限入口 | research/v8_dash_access.py | authorize(identity,route,scope)→int | 先验范围再查角色和字段 | V访问wallet→403无明细
D05 | 原子缓存 | research/v8_dash_cache.py | lookup(state,key,now_ms)→dict | 分权限缓存、换代清理、失败封闭 | 新版校验失败→503无旧值
D06 | 查询分派 | research/v8_dash_api.py | handle(request,source)→dict | 注入假来源并串接鉴权和分页 | 重复page=1与2→400
D07 | 页面骨架 | research/v8_dash_shell.py | shell(route,response)→str | 生成导航、状态、焦点及表格替代 | 360px且503→单列仅错误和重试正文
D08 | 供给观察 | research/v8_dash_supply.py | supply(route,data)→str | 实现前六页，按场折叠并核漏斗 | 102未知1失败2成功→覆盖3/105上下界2至104
D09 | 组合比较 | research/v8_dash_portfolio.py | portfolio(route,data)→str | 实现orders至pairs，隔离臂档和配对 | 四档各101美元→四列101无404总额
D10 | 诊断联验 | research/v8_dash_review.py | review(route,data)→str | 补末三页并以假入口串验14页 | 10万本金P为负1万→停开；旧sid换代→409
