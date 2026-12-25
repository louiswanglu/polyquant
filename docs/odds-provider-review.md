# 体育赔率数据源选型｜赛前与滚球影子研究

## 建议：先做小样本比对，不自动开通

赛前先用 The Odds API 的免费额度验证赛事、赛制和结算规则映射。需要看滚球时，优先索取 Odds-API.io 两家独立上游的样本和带时间戳的推送试用；如需逐次更新及断点恢复，再向 OddsPapi 询价。下列信息是官网标价及供应商描述，不是采购报价、实测延迟或交易授权。未注册、购买或配置付费凭据。

| 数据源 | 公开成本 | 适合的验证与限制 |
|---|---|---|
| [The Odds API](https://the-odds-api.com/) | 免费 500 credits/月，$30 / 2万，$59 / 10万，$119 / 500万，$249 / 1500万 | [主要赛前/滚球约 60/40 秒，交易所 20/10 秒](https://the-odds-api.com/sports-odds-data/update-intervals.html)。优先做基准，不适合作为秒级滚球时钟。[信用计费](https://the-odds-api.com/liveapi/guides/v4/)通常按市场及地区。 |
| [Odds-API.io](https://odds-api.io/pricing) | 含 WS 的页面显示 2/5/10/15 家约 $130/$258/$478/$598 每月；付款前确认币种及项目 | [电竞覆盖](https://odds-api.io/esports-odds-api)含 CS2、LoL、Dota 2 等。推送频率不等于源端更新频率，更不等于本机端到端延迟。须确认同一比赛同线是否有两组真实独立上游。 |
| [OddsPapi](https://oddspapi.io/) | 免费仅赛前 REST 250 次/月；[v5 WS](https://oddspapi.io/docs/websocket-api) 需联系报价 | [服务商给出分段延迟](https://docs.oddspapi.io/guides/low-latency.md)，不能作为端到端 SLA。试用时核实重连恢复、停盘及[电竞分项](https://oddspapi.io/sports/esports)。 |
| [Sportmonks](https://www.sportmonks.com/football-api/pricing/) | 足球套餐月付起 €29 / €99 / €249（5 / 30 / 120 联赛） | [FAQ](https://docs.sportmonks.com/v3/api-faq.md) 赛中更新通常 2–10 秒；[滚球文档](https://docs.sportmonks.com/v3/tutorials-and-guides/tutorials/odds-and-predictions/live-inplay-odds.md) 列明单一来源 bet365，需复核现状，单独不能满足两个独立集团要求。 |

## 费用测算与采购门槛

假设 30 天连续监控单项联赛，每次非空响应，单地区单市场每 40 秒轮询，约 64,800 credits。若仅每天 4 小时、两联赛、三区分盘口（胜负 / 让分 / 大小）、一个地区，每 40 秒约 64,800 credits；全日则 388,800。额外接口、分页、历史回放、地区或盘口另计。免费 500 次只能做少量定时采样；更频繁拉取不能使上游更新加速。

开通前要求对方书面确认：支持内部纸面交易研究、模型训练、历史落盘和保留时长、赛事数据展示范围及未来自动化使用；能否提供原始赔率变更时间、暂停/恢复、比分来源时间及状态、集团归属、盘口线和加时规则。核对 [The Odds API 条款](https://the-odds-api.com/terms-and-conditions.html)、[Odds-API.io 条款](https://odds-api.io/terms)、[OddsPapi 条款](https://oddspapi.io/us/legal/terms)、[Sportmonks 条款](https://www.sportmonks.com/terms-of-service/)。尤其后者存储需书面同意，试用条款可能要求银行卡；不要默认开通。

## 可推翻的试验

同一赛事、同一盘口、同线、同一结算规则逐笔比较；记录供应商源时、接收时、市场停盘和报价覆盖率。足球三项盘不能直接输入二元模型。按时段、联赛、盘口报告缺测及延迟 P50/P95，不把同集团多品牌当作多票。若两个独立集团的有效覆盖率不足，或提升只来自单场、旧价或盘口错配，不升级为定价信号。只有实际取得获准数据并完成前向对照后才能判断供应商是否值得购买。

公开比分协议见 [Polymarket Sports Channel](https://docs.polymarket.com/asyncapi-sports.json)。这是平台赛事状态输入，不是外部独立赔率。仅有本机接收时间的比分不产生严格滚球影子报价。
