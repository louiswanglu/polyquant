# 经验 · 没拿到快照不等于盘口旧

适用：[V4 宽度探针](../ai/README.md) / [breadth-ws-v1](../experiments/breadth-ws-v1.json)。这是已观察到的链路事实，不是有效性结论。

发布计时观测后，前 4 个事件的 12 次尝试都是 WS `no_snapshot`、REST 失败、再次 WS `no_snapshot`。V6 WS 的 `read_assets` 目前只合并 `v5b_targets` 的未开始目标、`pending` 订单和 `ws_watch`，没有 V4 宽度候选的订阅来源。因此 `no_snapshot` 不足以区分“已订阅但没新盘口”和“根本没有订阅”，不能直接当作盘口旧或服务质量差的证据。

后续已为计时表增加 token 和 WS 状态列：首批 4 次 WS 为 `absent`，另 2 次为 `rejected`。其中一个 `rejected` token 在 V5 `v5b_targets` 中，该行有有效快照但盘口时间比确认时间早约 35 秒，随后 V6 又更新到有效新快照。因此「有行」不等于「宽度预订阅生效」，必须核对订阅来源；没有对照来源时不能把 `rejected` 算作预订阅收益。

复查：先核对 token 是否在订阅集合，再区分未订阅、已订阅但快照缺失和已订阅但盘口过期。计时表旧行没有 token 或状态，不能回填推断；若要验证预订阅，按独立赛事配对带冻结的前向提案，不改当前阈值、名单或运行订阅。
