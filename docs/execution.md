# v1.0 离线执行边界（不具备实盘能力）

`research/execution.py` 仅实现本地 SQLite 的 BUY 限价模拟。没有网络、私钥、签名、真实订单或可注入的外部执行 adapter。`fill` 是外部回放提供的**假设成交**，不证明可成交性；盘口及滑点模拟由上游负责。一个独立数据库仅对应一套不可变的策略和风控参数；单写者使用，不与其他研究进程共用账本。

## 凭据与准入

从 `execution` 导入 `Limits, OfflineBroker, Denied`（`PYTHONPATH=research`）。构造 `Limits(strategy, report_sha256, cash, max_order, max_market, max_total, max_open, max_age_ms, fee_per_share, valid_from_ms, expires_ms, strategy_version, max_report_age_ms)`，再构造 `OfflineBroker(path, limits, report=report_path)`。所有金额为整数微美元，份数为正整数，时间为 Unix 毫秒，时钟为调用方显式提供的离线模拟时间。审批区间左闭右开，须在样本外验证结束后开始。每次新增风险或成交都重新检查：

- `report_sha256` 必须是独立审阅通过的样本外报告原始文件字节 SHA-256 小写十六进制，绑定策略和配置。不得运行时从未审阅的候选文件自动计算并批准。缺文件、摘要变化、过期、时钟回退、未来或过旧信号均拒绝。
- JSON `schema_version="polyquant.replay.v1"`、`passed=true`、`oos_passed=true`、`stress_passed=true`、`reasons=[]`，顶层 `strategy`、`strategy_version` 必须与审批参数匹配。`as_of_ms` 不晚于审批起点，距当前模拟时间不能超过 `max_report_age_ms`。`summary` 要求整数 `signals=filled`、`rejected=0`、`filled>=events>=30`、`windows>=3`，以及三个有限正十进制字符串 `net_usd`、`stress_net_usd`、`event_mean_usd`。不能只传一个通过标志。
- 这是**本地信任边界**：调用者负责独立审核报告来源、策略对应关系、样本切分、时间和 token/market 标识。摘要固定防止替换，不是签名，不能证明报告生成者诚实；没有验收报告时不生成占位凭据。测试夹具不构成策略验收。

## 接口与恢复

- `submit(oid, market, token, qty, price, signal_ms, now)`：限价为每份 1 至 999999 微美元，预留 `qty × (price + fee_per_share)`，同时检查现金、单笔、市场、组合额度及活动订单数。已成交成本继续占用风险限额，不按浮盈释放。一个 token 不能改绑市场。
- `fill(oid, fill_id, qty, price, now)`：只接受不高于限价且不超剩余量的成交。`OPEN → PARTIAL → FILLED`，可直接全成。价差立即释放。固定每份正费用只是一种成本假设。`cancel(oid)` 可在暂停、过期或未对账时撤销未成交部分，释放相应预留，保留已成交仓位。过期订单不自动撤销。重复同内容订单/成交返回当前订单，不重复扣款；冲突 ID 拒绝。每次更新在 SQLite 写事务中完成。
- `snapshot()` 返回 `spent, reserved, available, positions, markets, pending, halt, ready`。重启后先 `reconcile(spent=..., reserved=..., positions={token: filled_qty}, pending={oid: remaining_qty})`。输入必须来自独立模拟对账单，不得把自身快照直接回传。缺对账禁止新订单和成交。对账不符或 `halt(reason)` 触发持久熔断，无法通过重启、重新对账解除。`ready` 仅指进程恢复状态，不表示有交易权限；同时看 `halt`。无 SELL、赎回、提款、盈亏结算或自动解锁。
- 参数、状态或准入失败抛出 `Denied`。调用完毕 `close()`。持久化路径放在本地 `data/` 下；不要把账本或审批材料提交到仓库。

验证：`python3 -m unittest discover -s research -p test_execution.py -v`。
