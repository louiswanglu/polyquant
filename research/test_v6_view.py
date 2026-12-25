import unittest

import json

from v6_view import (render, wallet_quality_html, pool_event_compare, pool_event_compare_html,
                     latency_breakdown, latency_breakdown_html,
                     latency_version_compare, latency_version_compare_html,
                     LIVE_JS, PAGES)


class V6ViewTests(unittest.TestCase):


    def test_latency_breakdown_segments_are_median_per_pool(self):
        s = {"accepted_orders": [
            {"pool_actual": "chain", "ts_ms": 1000, "seen_ms": 2000, "ingest_ms": 2100,
             "meta_ms": 2200, "fill_ms": 2300},
            {"pool_actual": "chain", "ts_ms": 1000, "seen_ms": 4000, "ingest_ms": 4100,
             "meta_ms": 4200, "fill_ms": 4400},
            {"pool_actual": "fastest", "ts_ms": 1000, "seen_ms": 1100, "ingest_ms": 16000,
             "meta_ms": 16100, "fill_ms": 16300}]}
        rows = {r["pool"]: r for r in latency_breakdown(s)}
        self.assertEqual(rows["chain"]["n"], 2)
        self.assertEqual(rows["chain"]["report"], 1000)
        self.assertEqual(rows["chain"]["quote"], 100)
        self.assertEqual(rows["chain"]["e2e"], 1300)
        self.assertEqual(rows["fastest"]["ingest"], 14900)
        page = latency_breakdown_html(latency_breakdown(s))
        for part in ("延迟拆解", "报告 ms", "入队 ms", "端到端 ms", "fastest"):
            self.assertIn(part, page)

    def test_latency_version_compare_splits_base_and_opt(self):
        s = {"accepted_orders": [
            {"version": "v6-rust-paper-25", "pool_actual": "chain", "ts_ms": 1000, "seen_ms": 9000,
             "ingest_ms": 9700, "meta_ms": 10000, "fill_ms": 10250, "quote_source": "rest"},
            {"version": "v6-rust-paper-26", "pool_actual": "chain", "ts_ms": 1000, "seen_ms": 6000,
             "ingest_ms": 6100, "meta_ms": 6200, "fill_ms": 6250, "quote_source": "ws"},
            {"version": "v6-rust-paper-26", "pool_actual": "api", "ts_ms": 1000, "seen_ms": 5000,
             "ingest_ms": 5050, "meta_ms": 5100, "fill_ms": 5150, "quote_source": "ws"}]}
        rows = {r["key"]: r for r in latency_version_compare(s)}
        self.assertEqual(rows["base"]["n"], 1)
        self.assertEqual(rows["opt"]["n"], 2)
        self.assertEqual(rows["opt"]["ws"], 2)
        self.assertEqual(rows["opt"]["report"], 4000)   # low median of (4000, 5000)
        self.assertEqual(rows["opt"]["e2e"], 4150)      # low median of (4150, 5250)
        self.assertEqual(rows["base"]["e2e"], 9250)
        page = latency_version_compare_html(latency_version_compare(s))
        for part in ("延迟优化前后对比", "v25 及以前（旧）", "v26 及以后（延迟优化后）", "WS 占比", "Δ 新 − 旧"):
            self.assertIn(part, page)
        # no v26 rows yet -> cohort stays visible with n=0, delta table is
        # replaced by one explainer line (five "—" cells looked like a broken blank table)
        empty = latency_version_compare({"accepted_orders": [s["accepted_orders"][0]]})
        self.assertEqual({r["key"]: r["n"] for r in empty}, {"base": 1, "opt": 0})
        empty_page = latency_version_compare_html(empty)
        self.assertIn("v26 及以后（延迟优化后）", empty_page)
        self.assertIn("Δ 新 − 旧 暂无", empty_page)
        self.assertNotIn("<h3>Δ 新 − 旧", empty_page)

    def test_grid_after_compare_section_has_vertical_margin(self):
        # v27 inserted the compare section just before the account cards grid;
        # .grid had margin-top:0 so the section border and card border touched.
        page = render({}, "home")
        self.assertIn("gap:14px;margin-top:14px}", page)

    def test_pool_event_compare_dedups_events(self):
        s = {"accepted_orders": [
            {"pool_actual": "chain", "event_slug": "ev1", "outcome": "Yes", "status": "won", "net_usd": "15.93",
             "cost_usd": "5", "vwap_u": 229999999, "ts_ms": 1000, "fill_ms": 9000},
            {"pool_actual": "chain", "event_slug": "ev1", "outcome": "Yes", "status": "won", "net_usd": "5",
             "cost_usd": "5", "vwap_u": 229999999, "ts_ms": 1000, "fill_ms": 9000},
            {"pool_actual": "chain", "event_slug": "ev2", "outcome": "Yes", "status": "lost", "net_usd": "-5",
             "cost_usd": "5", "vwap_u": 0.07, "ts_ms": 1000, "fill_ms": 10000},
            {"pool_actual": "fastest", "event_slug": "ev2", "outcome": "Yes", "status": "pending",
             "cost_usd": "5", "vwap_u": 0.07, "ts_ms": 1000, "fill_ms": 8000},
            {"pool_actual": "api", "event_slug": "ev3", "outcome": "Yes", "status": "pending",
             "cost_usd": "5", "vwap_u": 0.5, "ts_ms": 1000, "fill_ms": 11000}]}
        rows = {r["pool"]: r for r in pool_event_compare(s)}
        self.assertEqual(rows["chain"]["events"], 2)
        self.assertEqual(rows["chain"]["won"], 1)
        self.assertEqual(rows["chain"]["lost"], 1)
        self.assertAlmostEqual(rows["chain"]["net_usd"], 10.93, places=2)
        self.assertEqual(rows["chain"]["win_rate_pct"], 50.0)
        self.assertEqual(rows["fastest"]["pending"], 1)
        self.assertIsNone(rows["fastest"]["win_rate_pct"])
        self.assertAlmostEqual(rows["chain"]["avg_vwap"], 0.15, places=3)
        self.assertAlmostEqual(rows["chain"]["avg_latency_s"], 8.5, places=2)

    def test_pool_event_compare_html_is_shown(self):
        page = render({"accepted_orders": [{"pool_actual": "chain", "event_slug": "ev1", "outcome": "Yes",
                                              "status": "won", "net_usd": "15.93", "cost_usd": "5",
                                              "vwap_u": 0.23, "ts_ms": 1000, "fill_ms": 9000}]})
        self.assertIn("按池事件级对比", page)
        self.assertIn("每个池按 (事件, 结果) 去重", page)

    def test_native_switch_on_every_v6_page_and_legacy_refresh(self):
        for key in PAGES:
            page = render({}, key)
            bar = page.split('<header class="pq-bar">', 1)[1].split("</header>", 1)[0]
            self.assertIn('href="/home" aria-current="page"', bar)
            self.assertIn('href="/v7"', bar)
            self.assertNotIn("data-nav", bar)
            self.assertLess(page.index("</header>"), page.index('<div id="pagehead">'))
            self.assertIn('href="/v7"', json.loads(render({}, key, fragment=True))["header"])

    def test_multipage_navigation_and_compact_home(self):
        s = {"version": "v", "now_ms": 1, "pools": [], "overview": {}, "totals": {}}
        home = render(s, "home")
        allp = render(s, "all")
        for part in ("/experiments", "/performance", "/wallets", "/segments", "/health", "/signal", "总览"):
            self.assertIn(part, home)
        self.assertLess(len(home), len(allp))
        self.assertNotIn("名义配对实验", home)

    def test_model_observation_arm_is_labelled(self):
        page = render({"pools": [{"name": "model", "model_arm": True, "statuses": {"pending": 1}}]})
        self.assertIn("model 钱包观察臂", page)

    def test_wallet_quality_page(self):
        wq = {"available": True, "updated_ms": 123, "model": [{"wallet": "0xabc", "segments": [
            {"segment": "cs2:series", "n": 33, "win_rate": 0.909, "holdout_win_rate": 0.9,
             "holdout_roi": 0.169, "trimmed_roi": 0.143, "train_roi": 0.2}],
            "research": {"events": 124, "resolved_events": 122, "gross_roi": "0.0854",
                          "trimmed_gross_roi": "0.066", "reasons": [], "stamp": 5, "complete": True}}],
            "control": []}
        page = wallet_quality_html(wq, {"pools": [{"name": "model", "statuses": {"pending": 0}}]})
        for part in ("钱包历史质量", "0xabc", "cs2:series", "90.9%", "16.9%", "14.3%", "model 观察臂"):
            self.assertIn(part, page)

    def test_wallet_quality_unavailable(self):
        page = wallet_quality_html({"available": False, "error": "boom"})
        self.assertIn("V4 数据不可用", page)

    def test_band_validation_progress_is_shown(self):
        page = render({"band_validation": [{"band": "<0.30", "events": 4, "won": 1, "lost": 3, "remaining": 151, "progress_pct": 2.58, "win_rate_pct": 25.0}],
                       "source_band_validation": [{"band": ">=50", "events": 1, "won": 1, "lost": 0, "remaining": 154, "progress_pct": 0.65, "win_rate_pct": 100.0}],
                       "wallet_validation": [{"wallet": "0xabc", "events": 4, "won": 1, "lost": 3, "remaining": 151, "progress_pct": 2.58, "win_rate_pct": 25.0}]})
        for part in ("分类维度验证进度", "每格目标 155 个独立已结算事件", "价格带", "源金额带", "钱包", "151", "0xabc"):
            self.assertIn(part, page)

    def test_band_and_event_class_stats_are_shown(self):
        page = render({"band_stats": [{"band": "<0.30", "events": 4, "won": 1, "lost": 3, "pending": 0, "net_usd": "-8.13"}],
                       "source_band_stats": [{"band": "5-10", "events": 3, "won": 0, "lost": 3, "pending": 1, "net_usd": "-15.00"}],
                       "event_class_stats": [{"segment": "soccer:moneyline", "vwap_band": "<0.30", "event_slug": "ev",
                                               "pools": "chain,fastest", "won": 1, "lost": 0, "pending": 0, "net_usd": "31.87"}]})
        for part in ("按买入价格带分类", "按源钱包批次金额带分类", "事件级分类明细", "&lt;0.30", "5-10", "soccer:moneyline"):
            self.assertIn(part, page)

    def test_validation_progress_is_shown(self):
        page = render({"validation_progress": {"events": 4, "target": 155, "remaining": 151, "progress_pct": 2.58,
                                                 "win_rate_pct": 25.0, "breakeven_win_rate_pct": 29.5,
                                                 "above_breakeven": False, "note": "粗估目标"}})
        for part in ("验证进度", "已结算独立事件", "151", "低于盈亏平衡", "粗估目标"):
            self.assertIn(part, page)

    def test_stale_status_snapshot_warns(self):
        page = render({"now_ms": 1000})
        self.assertIn("状态快照已", page)
        self.assertIn("未更新", page)

    def test_event_pnl_summary_extended_fields_are_shown(self):
        page = render({"event_pnl_summary": {"events": 4, "won": 1, "lost": 3, "win_rate_pct": 25.0,
                                             "cost_usd": "49.999999", "net_usd": "-8.133595",
                                             "avg_net_usd": "-2.033398", "avg_win_net_usd": "31.866404",
                                             "avg_loss_net_usd": "-13.333333", "profit_factor": 0.7967,
                                             "breakeven_win_rate_pct": 29.5}})
        for part in ("平均赢 $31.87", "Profit factor 0.7967", "盈亏平衡胜率 29.5%"):
            self.assertIn(part, page)

    def test_event_pnl_summary_is_shown(self):
        page = render({"event_pnl_summary": {"events": 4, "won": 1, "lost": 3, "win_rate_pct": 25.0,
                                             "cost_usd": "49.999999", "net_usd": "-8.133595",
                                             "avg_net_usd": "-2.033399"}})
        for part in ("事件级汇总：4 个独立事件", "赢 1 / 输 3", "25.0%", "-8.13"):
            self.assertIn(part, page)

    def test_daily_activity_and_event_pnl_are_shown(self):
        page = render({"daily_activity": [{"date_utc": "2026-12-22", "attempts": 4061, "signals": 1000,
                                            "accepted": 13, "rejected": 4048}],
                       "event_pnl": [{"event_slug": "ev", "pools": "chain,fastest", "orders": 2,
                                      "cost_usd": "9.999999", "net_usd": "31.866404",
                                      "cumulative_net_usd": "31.866404"}]})
        for part in ("每日活动趋势", "4061", "事件级已结算盈亏", "跨池重复订单不重复计", "31.87"):
            self.assertIn(part, page)

    def test_pnl_breakdown_is_shown(self):
        page = render({"pnl_breakdown": {"won_net_usd": "31.866404", "lost_net_usd": "-39.999999",
                                         "avg_win_usd": "15.933202", "avg_loss_usd": "-4.999999",
                                         "settled_principal_usd": "49.999999", "settled_fee_usd": "1.805205",
                                         "fee_share_of_cost_pct": 3.6, "profit_factor": 0.7967,
                                         "breakeven_win_rate_pct": 150.0}})
        for part in ("盈亏分解", "获胜净额", "亏损净额", "31.87", "-40.00",
                     "平均盈利", "平均亏损", "已结算手续费", "Profit factor", "盈亏平衡胜率"):
            self.assertIn(part, page)

    def test_gate_detail_stats_are_shown(self):
        page = render({"gate_detail_stats": [{"pool": "chain_low", "reason": "unsupported_or_inactive",
                                             "gate_detail": "market_closed", "signals": 3}]})
        self.assertIn("拒因细分子原因", page)
        self.assertIn("市场已关闭", page)

    def test_pool_post_gate_reasons_are_shown(self):
        page = render({"pool_post_gate": [{"pool": "chain_low", "reason": "unsupported_or_inactive", "signals": 41}]})
        self.assertIn("按池 · 过源门槛后的拒因", page)
        self.assertIn("非目标市场或市场不可交易", page)
        self.assertIn("41", page)

    def test_equity_curve_pool_funnel_and_aging(self):
        page = render({"equity_curve": [{"ts_ms": 1, "net_u": 1000000000, "cumulative_u": 1000000000, "orders": 1},
                                        {"ts_ms": 2, "net_u": -500000000, "cumulative_u": 500000000, "orders": 1}],
                       "pool_funnels": [{"pool": "chain", "signals": 100, "source_gate_passed": 5, "accepted_signals": 2}],
                       "pending_orders": [{"event_slug": "ev", "outcome": "Yes", "pool_actual": "chain",
                                           "price_vwap": "0.2", "cost_usd": "5", "age_ms": 172800000}]})
        for part in ("已实现净盈亏累计曲线", "<svg", "polyline", "累计", "按池信号漏斗", "chain",
                     "⚠ 逾期", "2.0 天"):
            self.assertIn(part, page)

    def test_alerts_and_health_history_are_shown(self):
        page = render({"alerts": [{"level": "warn", "message": "队列积压 3 条"}],
                       "health_history": [{"ts_ms": 1797996000000, "attempts": 5300, "accepted": 15, "pending": 5,
                                           "won": 2, "lost": 8, "gate_queue": 0, "ws_fresh": 7, "ws_gaps": 0, "ws_bad": 0}]})
        self.assertIn("运行告警", page)
        self.assertIn("队列积压 3 条", page)
        self.assertIn("状态时间序列", page)
        self.assertIn("最近 1 分钟采样", page)

    def test_funnel_daily_wallet_segment_pending_are_shown(self):
        page = render({"signal_funnel": {"signals": 2108, "source_gate_passed": 102, "accepted_signals": 6},
                       "funnel_reasons": [{"reason": "source_usd_below_min", "signals": 2000, "attempts": 5096}],
                       "daily_pnl": [{"date_utc": "2026-12-22", "settled": 10, "won": 2, "lost": 8, "net_usd": "-8.133595"}],
                       "wallet_stats": [{"wallet": "0xabc", "orders": 8, "won": 0, "lost": 8, "pending": 0, "net_usd": "-39.999999"}],
                       "segment_stats": [{"segment": "soccer:moneyline", "orders": 8, "won": 2, "lost": 6, "pending": 0, "net_usd": "1.866404"}],
                       "pending_orders": [{"event_slug": "ev", "outcome": "Yes", "pool_actual": "chain",
                                           "price_vwap": "0.23", "cost_usd": "4.999999", "age_ms": 3600000}]})
        for part in ("信号漏斗", "独立源信号 2108", "源金额门槛淘汰了", "每日已实现盈亏", "-8.13",
                     "按钱包汇总", "0xabc", "按 segment 汇总", "soccer:moneyline", "待结算订单", "1.0 小时"):
            self.assertIn(part, page)

    def test_overview_and_accepted_orders_are_shown(self):
        state = {"overview": {"attempts": 5300, "accepted": 15, "pending": 5, "won": 2, "lost": 8,
                              "rejected": 5285, "win_rate_pct": 20.0,
                              "settled_cost_usd": "49.999999", "realized_net_usd": "-8.133596",
                              "exposure_usd": "24.999999", "reject_reasons": {"source_usd_below_min": 5081}},
                 "accepted_orders": [{"event_slug": "ev", "outcome": "Yes", "pool_actual": "chain",
                                      "status": "won", "source_price": "0.23", "price_vwap": "0.23",
                                      "cost_usd": "4.999999", "shares": "20.93", "fee_usd": "0.18", "net_usd": "15.93"}]}
        page = render(state)
        for part in ("总览", "订单尝试", "5300", "已接受订单", "已结算胜率", "20.0%",
                     "已实现净盈亏", "-8.13", "未结算敞口", "25.00",
                     "源批次金额低于门槛", "已接受订单（共 15 笔）"):
            self.assertIn(part, page)

    def test_escapes_and_empty_state(self):
        page = render({"version": "<v>", "totals": {"attempts": 0}, "pools": [], "recent": [], "errors": []})
        self.assertIn("Rust 执行引擎", page)
        self.assertIn("&lt;v&gt;", page)
        self.assertNotIn("<v>", page)
        self.assertIn("暂无订单尝试", page)

    def test_pool_status_and_latency(self):
        state = {"pools": [{"name": "api", "statuses": {"pending": 1}, "reject_reasons": {"stale_signal": 2},
                            "cash_usd": "295.000000", "exposure_usd": "5.000000", "realized_net_usd": "0.000000",
                            "decision_latency": {"p50_ms": 12, "p95_ms": 30, "max_ms": 40}}]}
        page = render(state)
        for part in ("api", "待结算 1", "stale_signal 2", "P50 12 ms", "$295.00"):
            self.assertIn(part, page)

    def test_pending_mark_only_when_fresh(self):
        state = {"pools": [{"name": "api", "statuses": {"pending": 1}, "marks": {"pending": 1, "valued": 1, "unrealized_usd": "0.253300", "updated_ms": 1}}]}
        page = render(state)
        self.assertIn("未实现盈亏 $0.25", page)
        self.assertIn("仅供诊断", page)
        state["pools"][0]["marks"] = {"pending": 1, "valued": 0, "unrealized_usd": "0.000000"}
        self.assertNotIn('unrealized_usd": "0.253300', render(state))

    def test_ws_book_health_is_shown(self):
        page = render({"ws_books": {"valid": 49, "total": 67, "fresh": 12, "deltas": 6086,
                                   "gaps": 0, "bad_events": 0, "connected_ms": 1,
                                   "last_message_ms": 2}})
        self.assertIn("Rust 实时盘口", page)
        self.assertIn("有效订阅 49 / 67", page)
        self.assertIn("序列缺口 0", page)

    def test_quote_source_ws_watch_and_event_dedup_are_shown(self):
        page = render({"pools": [{"name": "fastest", "quote_source": {"ws": 2, "rest": 1}}],
                       "ws_watch": {"active": 7}, "events": [{"event_slug": "ev", "pools": "chain,fastest", "orders": 2,
                                                                      "won": 1, "lost": 0, "pending": 0,
                                                                      "cost_usd": "10.000000", "net_usd": "5.000000"}]})
        self.assertIn("成交盘口来源：ws 2　rest 1", page)
        self.assertIn("信号 WS 预热 7", page)
        self.assertIn("事件层去重", page)
        self.assertIn("chain,fastest", page)

    def test_low_floor_experiment_arm_is_labelled(self):
        page = render({"pools": [{"name": "chain_low", "experiment": True, "source_floor_usd": "2.500000"}]})
        self.assertIn("低门槛实验臂", page)
        self.assertIn("源门槛 $2.5", page)
        self.assertIn("每笔仍 $5", page)

    def test_notional_pair_table_is_shown(self):
        page = render({"notional_pairs_n": 1,
                       "notional_pairs_summary": {"both_accepted": 0, "big_only": 0, "chain_only": 0, "both_settled": 0, "big_insufficient_depth": 0},
                       "notional_pairs": [{"event_slug": "ev", "chain_status": "rejected", "chain_big_status": "rejected",
                                           "chain_reason": "source_usd_below_min", "chain_big_reason": "source_usd_below_min",
                                           "chain_vwap_u": 0, "chain_big_vwap_u": 0, "chain_net_u": 0, "chain_big_net_u": 0}]})
        self.assertIn("名义配对实验", page)
        self.assertIn("chain $5 vs chain_big $1000", page)
        self.assertIn("共 1 对", page)

    def test_high_notional_arm_is_labelled(self):
        page = render({"pools": [{"name": "chain_big", "experiment": True, "stake_usd": "1000.000000", "capital_usd": "60000.000000"}]})
        self.assertIn("高名义实验臂", page)
        self.assertIn("每笔 $1000", page)
        self.assertIn("本金 $60000", page)

    def test_threshold_pair_table_is_shown(self):
        page = render({"threshold_pairs_n": 2,
                       "threshold_pairs": [{"event_slug": "ev", "chain_status": "rejected", "chain_low_status": "pending",
                                             "chain_low_reason": None, "chain_low_net_u": 0, "chain_net_u": 0}]})
        self.assertIn("门槛配对实验", page)
        self.assertIn("chain $5 vs chain_low $2.4", page)
        self.assertIn("共 2 对", page)
        self.assertIn("ev", page)

    def test_shell_is_fragment_capable_and_no_meta_refresh(self):
        s = {"version": "v", "now_ms": 1, "pools": [], "overview": {}, "totals": {}}
        page = render(s, "home")
        self.assertNotIn('http-equiv="refresh"', page)
        self.assertIn('<div id="content">', page)
        self.assertIn('<div id="pagehead">', page)
        self.assertIn('data-nav="experiments"', page)
        self.assertIn("/api/page/", page)
        self.assertIn("pushState", page)
        for key in PAGES:
            self.assertIn('data-nav="%s"' % key, page)
        frag = json.loads(render(s, "home", fragment=True))
        self.assertTrue(frag["ok"])
        self.assertEqual(frag["page"], "home")
        self.assertIn('id="refresh-chip"', frag["header"])
        self.assertIn("总览", frag["header"])
        self.assertIn("<section", frag["content"])
        # unknown page falls back to all (fragment keeps ok:true)
        self.assertEqual(json.loads(render(s, "nope", fragment=True))["page"], "all")

    def test_live_js_has_polling_and_history_but_no_full_reload(self):
        self.assertIn("15", LIVE_JS)
        self.assertIn("setInterval", LIVE_JS)
        self.assertIn("popstate", LIVE_JS)
        self.assertIn("visibilitychange", LIVE_JS)
        self.assertIn("/api/page/", LIVE_JS)
