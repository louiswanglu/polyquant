# PolyQuant AI 工作台

目标：让每次研究都有可复查的问题、执行边界、证据和反例。模型负责解释和质疑，程序负责算账，所有者决定授权。

## 在会话里直接使用

**跨工具使用**：能发现项目技能时直接按名称调用；只支持仓库指令时，从 [AGENTS.md](../../AGENTS.md) 进入并按表读一个技能；两者都不支持时，把该入口和所选技能路径明确给助手。普通文档不依赖宿主自动扫描，不复制多份指令。

直接说「用 pq-diagnose 解释 V7 无成交，先不读运行数据」或「用 pq-challenge 反驳我的假设」。技能放在 `.agents/skills/pq-*/SKILL.md`；若宿主不发现项目技能，按下表手动读对应文件。不是 `/pq:…` 插件，也不依赖全局配置。

| 技能 | 任务 | 负责人 → 复核 |
|---|---|---|
| [pq-onboard](../../.agents/skills/pq-onboard/SKILL.md) | 接手项目、辨认工作树与运行版本 | 架构与接手 → 按需 |
| [pq-impact](../../.agents/skills/pq-impact/SKILL.md) | 评估代码变更影响或实现跨模块功能 | 架构与接手 → 独立评审 |
| [pq-research](../../.agents/skills/pq-research/SKILL.md) | 设计可证伪的策略研究和样本外实验 | 研究负责人 → 统计反证 |
| [pq-wallets](../../.agents/skills/pq-wallets/SKILL.md) | 分析赛前钱包、身份与样本独立性 | 研究负责人 → 独立评审 |
| [pq-signals](../../.agents/skills/pq-signals/SKILL.md) | 诊断信号缺失、延迟、去重及数据完整性 | 数据核对 → 独立评审 |
| [pq-capacity](../../.agents/skills/pq-capacity/SKILL.md) | 检查盘口执行、可成交容量和多本金压力 | 模拟执行 → 独立评审 |
| [pq-diagnose](../../.agents/skills/pq-diagnose/SKILL.md) | 只读诊断 V7 为什么没有成交、收益或有效证据 | 数据核对 → 独立评审 |
| [pq-compare](../../.agents/skills/pq-compare/SKILL.md) | 比较两项实验的冻结条件与可比性 | 研究负责人 → 统计反证 |
| [pq-challenge](../../.agents/skills/pq-challenge/SKILL.md) | 独立反驳策略结论、检查偏差和未来信息 | 统计反证 → 独立评审 |
| [pq-acceptance](../../.agents/skills/pq-acceptance/SKILL.md) | 复核 V7 纸仓阶段验收、风险和慢单压力 | 风险复核 → 独立评审 |
| [pq-verify](../../.agents/skills/pq-verify/SKILL.md) | 远端隔离回归、发布前检查与回退设计 | 验证负责人 → 独立评审 |
| [pq-handoff](../../.agents/skills/pq-handoff/SKILL.md) | 交接任务、记录决策与失败教训 | 架构与接手 → 按需 |

## 研究者和复核者怎么配合

1. 选择一条路径，不重复读：宿主已有根规则时，直接用匹配技能，按需定位到符号与反例；要完整执行工作流时按技能中的路径加载必读规则与角色。已有任务包就只补缺的目录规则和业务证据。不要再读整份清单或所有源码。
2. 仅解释术语、查位置或复述已有事实无需另开评审。实质变更、研究判断、验收与发布交给非作者，只发问题、冻结口径、必要差异和脱敏证据，不转发整段会话或作者答案。同一变更集统一复核一次；证据或差异变化时重审受影响项。无独立复核则标「待复核」。
3. 角色是任务说明而非权限隔离机制。不得扩大当前权限或自动委派运行账户。交接写入 [记忆模板](templates/handoff.md)，业务不变量看 [研究手册](../ai-review.md)。

## 可执行入口（只在指定服务器、项目根目录）

先按 [远端清单](../remote.md) 确认身份、精确文件集与隔离目录。使用 Python 3.10+，不联网安装模型组件。

```sh
python3 -B tools/ai/pq.py list
python3 -B tools/ai/pq.py plan diagnose
python3 -B tools/ai/pq.py plan diagnose --full  # 新会话无目录规则或兼容旧调用方
python3 -B tools/ai/pq.py check
sh tools/ai/verify.sh
```

`plan` 不运行模型。默认要求已加载根规则，保留子目录规则原文，技能去除重复索引；新会话或旧调用方用 `--full` 保留根规则和完整技能。两者保留相同的规则、角色、复核与证据索引。不把任务包当授权。

`check` 检查引用、分工、实验和题库。`verify.sh` 另跑工具及 V7 Python 回归，成功时只报汇总，失败保留详情；不替代相关业务回归。SSH 环境检查不验证主机。未安装本地钩子或自动部署。

回归预算：根规则 ≤750 字符，单份默认任务包 ≤2100 字符（紧凑 JSON，不含换行）。这是可重复的体积代理，不是模型计费 token；超限先移除重复内容，不能删安全条件。

### 示例：钱包没交易，还是没有被观察到？

跨版本读取须另行授权。仅在指定服务器隔离副本执行 `python3 -B tools/ai/wallet_coverage.py "${SPORTS_ROOT:?}"`。只读 V4 名单和研究库、V5 轮询和来源、V6 直连、V7 纸仓与快照。身份、时效或复算异常时停止推断。

- `model` 和 `control` 分开统计。比较起点取 V7 研究起点、最近 24 小时、当前成员最晚入选时刻的最大值。现行名单按入选时间裁剪，人数一致不证明历史名单完全一致；四库各自只读，不是跨库原子快照。
- `latest_ok_120s` 要求截止前最新一次已完成轮询在 120 秒内且状态连续或已恢复，不能证明无漏采；`no_observed_rows` 是水位以内没有有效通道行，不等于没交易。钱包、链上、直连三路按钱包 × 标的 × 交易合并；12 秒以内只表示至少一路首次可见时间符合必要条件，不证明可报价。
- `model_support` 只核对主区事件在源成交前是否已发布相应分类，发布不够早标未知；对照事件不能算模型有效性证据。`main_events` 按首次入库事件归属，不能直接比较两组盈利。
- 发现表使用最近七天尚存记录，队列累计至截止，审核原因和名单是读取时状态。否决标签可重叠；`invalid_rows_only` 只查唯一标签为无效交易行的最新关联报告，每份只计一次，不据此补全身份或扩名单。
- `supply_window` 是同一 V4 研究库的窗口摘要，窗口从 V7 研究起点与截止前 24 小时的较晚者开始，右端不含。区分发现运行次数、读取行数、有请求的运行数、核对条件数、发现事件对、重复事件钱包、入队累计和宽度探针：运行计数不能当作独立机会，探针没有 cents 也不等于零容量。队列为截至读取时的累计状态。
- `supply_window.breadth.timing` 只汇总 `breadth_probe_timing` 的观测值；旧库无表为 null，不能当作零。新列 `token` 仅作只读关联；`ws_states` 按 WS 尝试记录 `absent`（表无该 token 行）、`invalid`（行存在但失效，含 unsubscribed）、`present`（有效快照被读取）、`rejected`（序列或时间校验失败）和 `unknown`。旧结构没有状态列时为 null，旧行不会被回填；`ws_tokens` 只计数有 token 的窗口内行。`absent` 不能单凭一行表证明确认从未订阅，仍须看订阅源。`stale.already_old_at_request` 指示请求时盘口已超过 1500ms，`aged_during_request` 指示请求时仍新但读数时超过阈值；`before_confirmation` 是盘口时间早于确认时间。`stale.before_confirmation_masked_by_stale` 是已知原判 stale 中盘口早于确认的遮罩项，不归作请求前旧盘口。`coverage` 与 `missing_timing_by_reason` 汇总所有原因的缺测，时钟矛盾单列；不用猜测补齐。每个事件只保留首个来源路径中的逐次尝试，后续报价不覆盖首个结果。

### 示例：为什么 V7 没有成交？

- `pq-diagnose` 首先确认版本、截止和访问范围。无运行授权，就只列所需字段。经明确授权才在指定服务器运行 `python3 -B tools/ai/evidence.py "${AUTHORIZED_LEDGER:?}" --brief`。工具读取同名 `.status.json` 和对应账本，调用方负责路径授权。
- `--brief` 适合首轮定位，保留两阶段失败项；去掉该选项看完整指标。`no_entry` 只统计同窗口主区未入仓原因。`outside_shadow` 只计非目标旁路报价（排除补映射），可能与主区重叠；不是额外收益。
- `snapshot_skips_all` 是全期跳过次数，非独立赛事；`snapshot_cohort_180d` 是快照时最大同组结算数和门槛，不代表某信号当时的历史。两者来自快照而非独立复算。未知原因归入 `other`，无数据源为 null。
- `ok=false` 或非零退出：停止推断，不展示部分数据。`ok=true` 仅说明复算成功。逐个窗口读 `funnel.observations → paper → settled`；例如 20 → 3 → 0 表示有开仓、无可计结算，不能说「没交易」。窗口可重叠。不能从入库观察反推上游全部信号。
- `pq-signals` 检查上游缺失，`pq-capacity` 检查报价约束，`pq-acceptance` 复查分阶段门槛。`live_authorized` 固定为 false。
- 需要解释冷启动时，将 `--brief` 换为 `--supply`（仅 v7-paper-8，门槛 100）。[供给审计](../../tools/ai/supply.py) 复用同一快照和只读事务，不输出身份。
  - `recent` 从研究起点与最近 24 小时的较晚者开始，截止不含右端。按钱包、标的和交易合并留存意向；用三键精确匹配同窗主区赛事，并要求该键窗内首见不晚于入库。首位按键数排名，平手全算。异步遗漏、跨窗和过期清理可能使配对不全；未配对不等于无信号，不能将两个单位相除算转化率。
  - `frozen_max_n` 是当时已知的最大同组结算数，缺失另计。`outside_only` 为非目标旁路赛事中截至此时主区从未记录的事件数，不计正式账本。事件键去重不证明统计独立。
  - `rolling_180d` 按入库时间统计历史（可含研究起点前记录），按钱包、分类、价格桶分组。`max_settled` 与 `max_events` 各取最大值，未必同组。乐观缺口假设所有待定都结算且旧数据不滚出。去掉价格桶或钱包后的最大值只度量分散度，不是候选收益或新规则。
  - 下一检查点：首个完整 24 小时后，再按固定 UTC 时刻复查独立事件键、头部贡献和最大组增量。意向只保留约一天，漏测不回填。未满 180 天不凭短期速率否定可行性。

### 示例：直连更早是否意味着价格更好？

先在指定服务器项目根执行 `python3 -B tools/ai/memory.py search 直连 费用`。同一文档需命中全部关键词；“费用”也匹配含费、费率、手续费。按实验、教训、决策、交接和体育版文档的顺序，最多给五条定位与短摘要。可用实验 ID 收窄。命中不代表支持假设，未命中也不证明没人做过；仍需按同义词及版本复核。

从 [尚未冻结的提案](../experiments/pair-quote-v1.json) 开始。它提出固定份数的新对照，不是现有配对金额统计的测量结果。按 [实验生命周期](templates/experiment.md) 登记，比较前先用 `memory.py compare` 查两组口径。摘要防误改，不能证明历史、身份和证据真实。记录 [决策](../decisions/001-research-boundary.md)、[教训](../lessons/paired-quote.md) 和 [交接](../handoffs/pair-quote-v1.md)。

### 更换模型或更新提示词

分别用 [业务盲测](../../evals/README.md) 和 [V7 复算题](../ai-review.md#v7-eval)。只传题面和必要依据，在无工具的新会话取首次回答；评分表与生成代码同仓，不能把仓库访问权一起交给被测方。自动回归测评分程序，不等于模型盲测。

## 增加一条能力

创建单层技能目录并写明触发条件、输入、停止条件和输出；在清单注册 owner、flow 和 context，复用规则和角色。同步本表、新增反例，确认宿主能加载，再跑远端门禁。变更已有门槛时，独立复核题目语义；文件存在或文本锚点未变不代表规则没变。
