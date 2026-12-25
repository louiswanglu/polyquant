from contextlib import closing
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import sports_paths as paths


W = "0x" + "1" * 40
NOW = 1_800_000_000_000
TS = NOW // 1000 - 1000


def trade(i, seconds=0, **kw):
    row = dict(proxy_wallet=W, condition_id="0x" + f"{i:064x}", token_id=str(2*i),
               transaction_hash="0x" + f"{i:064x}", event_slug=f"epl-{i}",
               timestamp=TS + seconds, price=0.5, size=10, side="BUY")
    row.update(kw)
    return row


def page(rows, cursor=None):
    return dict(data=rows, pagination=dict(has_more=bool(cursor), next_cursor=cursor)), NOW


def market(i, **kw):
    m = dict(conditionId=trade(i)["condition_id"], clobTokenIds=[str(2*i), str(2*i+1)],
             events=[dict(id=i, slug=f"epl-{i}")], tags=[dict(slug="soccer")],
             sportsMarketType="moneyline", outcomes=["Yes", "No"], closed=True,
             outcomePrices=["0", "1"], resolutionStatus="resolved",
             gameStartTime="2027-01-15 07:55:00+00:00")
    m.update(kw)
    return m


class PathTests(unittest.TestCase):
    def setUp(self):
        self.history = self.mock("sports_paths._page")
        self.gamma = self.mock("sports_paths.markets.fetch")
        self.mock("sports_paths._now").return_value = NOW
        self.mock("sports_paths.time.sleep")
        self.gamma.side_effect = lambda ids, closed: ([market(int(c, 16)) for c in ids], NOW)

    def mock(self, key):
        p = patch(key)
        self.addCleanup(p.stop)
        return p.start()

    def test_cursor_limit_and_batching(self):
        self.history.return_value = page([trade(i) for i in range(1, 101)], "more")
        result = paths.analyze(W, pages=1)
        self.assertFalse(result["complete"])
        self.assertIn("history_truncated", result["reasons"])
        self.assertIn("low_metadata_coverage", result["reasons"])
        self.assertEqual(result["coverage"], 0.6)
        self.assertEqual(self.gamma.call_count, 4)
        self.assertTrue(all(len(c.args[0]) == 15 for c in self.gamma.call_args_list))
        json.dumps(result, allow_nan=False)

    def test_boundary_and_confirmed_vwap_loss(self):
        self.history.side_effect = [page([trade(1, 5, price=0.4)], "a"),
                                    page([trade(1, price=0.2), trade(2, -90*86400)], "b")]
        result = paths.analyze(W)
        self.assertTrue(result["complete"])
        self.assertEqual(result["trade_count"], 2)
        self.assertEqual(self.history.call_args.args, (W, "a"))
        group = result["segments"]["soccer:moneyline"]
        self.assertEqual(group["samples"], [dict(event="1", price="0.3", payout="0", ts_ms=TS*1000,
                                                 source_usd="6.0")])
        self.assertEqual(group["profile"]["decisions"], 1)
        self.assertEqual(group["profile"]["gross_roi"], "-1")

    def test_empty_no_gamma_and_broken_page(self):
        self.history.side_effect = [page([]), page([trade(1, proxy_wallet="other")]), TimeoutError()]
        self.assertIn("no_trades", paths.analyze(W)["reasons"])
        for _ in range(2):
            result = paths.analyze(W)
            self.assertFalse(result["complete"])
            self.assertIn("trade_page_error", result["reasons"])
        self.gamma.assert_not_called()

    def test_cursor_loop_and_duplicate_page(self):
        for second in (page([trade(1)]), page([trade(2, -1)], "loop")):
            self.history.side_effect = [page([trade(1)], "loop"), second]
            self.assertIn("pagination_error", paths.analyze(W)["reasons"])

    def test_unconfirmed_missing_time_and_market_failure(self):
        self.history.return_value = page([trade(1), trade(2)])
        self.gamma.side_effect = [([market(1, resolutionStatus="disputed"),
                                    market(2, gameStartTime="2027-01-15 07:55:00")], NOW), TimeoutError()]
        group = paths.analyze(W)["segments"]["soccer:moneyline"]
        self.assertEqual(group["samples"], [])
        self.assertEqual(group["profile"]["events"], 1)
        self.assertIn("market_error", paths.analyze(W)["reasons"])

    def test_global_risk_and_same_event_multiple_markets(self):
        self.history.return_value = page([trade(2, 70, event_slug="epl-1"), trade(1, 60, token_id="3"),
                                          trade(1, 30, side="SELL", size=5), trade(1)])
        self.gamma.side_effect = [([market(1), market(2, events=[dict(id=1, slug="epl-1")])], NOW)]
        result = paths.analyze(W)
        self.assertEqual(result["behavior"]["events"], 1)
        self.assertTrue({"high_overlap", "high_reverse", "high_early_sell", "high_reduction",
                         "high_cross_market"}.issubset(result["reasons"]))

    def test_partial_row_quarantine_preserves_valid_trades(self):
        short = "0x" + "a" * 62
        invalid = [trade(i, condition_id=short, notes="do-not-store") for i in range(3, 15)]
        self.history.side_effect = [page([trade(1)] + invalid, "a"), page([trade(2)])]
        r = paths.analyze(W)
        self.assertFalse(r["complete"])
        self.assertEqual((r["anomaly_count"], r["trade_count"]), (12, 2))
        self.assertEqual(len(r["anomalies"]), 8)
        self.assertEqual(r["anomalies"][0]["field"], "condition_id")
        self.assertEqual(r["anomalies"][0]["condition"], short)
        self.assertNotIn("do-not-store", json.dumps(r))
        self.assertIn("invalid_trade_rows", r["reasons"])
        self.assertNotIn("trade_page_error", r["reasons"])
        self.assertEqual(r["mapped_conditions"], 2)
        self.assertEqual(len(r["segments"]["soccer:moneyline"]["samples"]), 2)

    def test_all_bad_page_keeps_cursor_without_admission(self):
        self.history.side_effect = [page([trade(3, transaction_hash="private text")], "a"), page([trade(1)])]
        r = paths.analyze(W)
        self.assertEqual(r["trade_count"], 1)
        self.assertFalse(r["complete"])
        self.assertIn("trade_page_error", r["reasons"])
        self.assertNotIn("private text", json.dumps(r))

    def test_resolved_only_and_opposite_token_cache(self):
        self.history.return_value = page([trade(1), trade(2)])
        self.gamma.side_effect = [([market(1), market(2, resolutionStatus="disputed")], NOW),
                                  ([market(2)], NOW)]
        with TemporaryDirectory() as folder:
            cache = Path(folder) / "markets.sqlite"
            self.assertEqual(paths.analyze(W, cache_path=cache)["cache_hits"], 0)
            self.history.return_value = page([trade(1, token_id="3"), trade(2)])
            report = paths.analyze(W, cache_path=cache)
            self.assertEqual(report["cache_hits"], 1)
            self.assertEqual(self.gamma.call_args.args, ([trade(2)["condition_id"]], True))
            self.assertEqual(paths.analyze(W, cache_path=cache)["cache_hits"], 2)
            self.assertEqual(self.gamma.call_count, 2)
            samples = report["segments"]["soccer:moneyline"]["samples"]
            self.assertEqual({s["event"]: s["payout"] for s in samples}, {"1": "1", "2": "0"})

    def test_cache_identity_and_time_guard(self):
        self.history.return_value = page([trade(1)])
        with TemporaryDirectory() as folder:
            cache = Path(folder) / "markets.sqlite"
            paths.analyze(W, cache_path=cache)
            for changed in (trade(1, token_id="999"), trade(1, event_slug="other")):
                self.history.return_value = page([changed])
                r = paths.analyze(W, cache_path=cache)
                self.assertEqual(r["cache_hits"], 0)
                self.assertIn("cache_mismatch", r["reasons"])
            self.history.return_value = page([trade(1)])
            with closing(sqlite3.connect(cache)) as db, db:
                db.execute("UPDATE sports_resolved_v1 SET observed_ms=?", (NOW+1,))
            r = paths.analyze(W, cache_path=cache)
            self.assertEqual(r["cache_hits"], 0)
            self.assertIn("cache_mismatch", r["reasons"])
