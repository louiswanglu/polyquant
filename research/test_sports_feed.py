import json
import sqlite3
import unittest
from unittest.mock import patch

from sports_feed import init, poll


WALLET = "0x" + "a" * 40


def trade(ts, **changes):
    row = dict(timestamp=ts, transaction_hash="0x" + f"{ts:064x}",
               condition_id="0x" + "B" * 64, token_id="7", side="BUY",
               proxy_wallet="0x" + "A" * 40, price=0.4, size=2)
    row.update(changes)
    return row


class SportsFeedTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        init(self.db)

    def observe(self, *data, seen=30000, enrolled=1000, more=False):
        page = dict(data=list(data), pagination=dict(has_more=more, next_cursor="next"))
        with patch("sports_feed.fetch", return_value=(page, seen)):
            return poll(self.db, WALLET, enrolled)

    def test_baseline_then_incremental_and_dedup(self):
        result = self.observe(trade(3), trade(1))
        self.assertTrue(result["baseline"])
        self.assertFalse(result["gap"])
        self.assertEqual(result["rows"], [])
        self.assertEqual(result["late"], [])
        self.assertEqual([r["ts_ms"] for r in result["prior"]], [1000, 3000])
        self.db.commit()
        init(self.db)
        result = self.observe(trade(5), trade(5, size=2.0), trade(4), trade(3), trade(2))
        self.assertEqual(result["count"], 5)
        self.assertEqual(result["prior"], [])
        self.assertEqual([r["ts_ms"] for r in result["rows"]], [4000, 5000])
        row = result["rows"][0]
        self.assertEqual((row["wallet"], row["condition"]), (WALLET, "0x" + "b" * 64))
        self.assertEqual((row["price"], row["size"], row["raw"]), ("0.4", "2", trade(4)))
        self.assertEqual(self.observe(trade(5), trade(4))["rows"], [])

    def test_gap_rebases_without_signals(self):
        self.observe(trade(3))
        gap = self.observe(trade(10), trade(9), more=True)
        self.assertTrue(gap["gap"])
        self.assertFalse(gap["baseline"])
        self.assertEqual(gap["rows"], [])
        self.assertEqual(gap["late"], [])
        self.assertEqual(len(gap["prior"]), 2)
        row, = self.observe(trade(11), trade(10))["rows"]
        self.assertEqual(row["ts_ms"], 11000)
        self.assertEqual(self.db.execute("SELECT gaps FROM feed_heads").fetchone(), (1,))

    def test_late_rows_are_history_only_and_auditable(self):
        self.observe(trade(3), enrolled=2000)
        self.observe(trade(5), trade(3), enrolled=2000)
        batch = (trade(6), trade(5), trade(4, side="SELL"), trade(3), trade(2), trade(1))
        result = self.observe(*batch, enrolled=2000, seen=31000)
        self.assertFalse(result["gap"])
        self.assertEqual(result["prior"], [])
        self.assertEqual([r["ts_ms"] for r in result["rows"]], [6000])
        self.assertEqual([r["ts_ms"] for r in result["late"]], [1000, 2000, 4000])
        self.assertEqual(result["late"][-1]["raw"], trade(4, side="SELL"))
        self.db.commit()
        init(self.db)
        repeat = self.observe(*batch, enrolled=2000, seen=32000)
        self.assertEqual((repeat["rows"], repeat["late"]), ([], []))
        evidence = self.db.execute("""SELECT enrolled_ms,watermark_ms,first_seen_ms,reason,body
                                      FROM feed_late JOIN feed_seen USING(wallet,trade_key)""").fetchall()
        self.assertEqual(len(evidence), 3)
        for enrolled, watermark, seen, reason, body in evidence:
            self.assertEqual((enrolled, watermark, seen), (2000, 5000, 31000))
            row = json.loads(body)
            self.assertIn(row, result["late"])
            self.assertEqual(reason, "at_or_before_enrollment" if row["ts_ms"] <= 2000 else "behind_watermark")

    def test_rollback_restores_late_evidence_and_dedup_key_together(self):
        self.observe(trade(5))
        self.db.commit()
        first = self.observe(trade(5), trade(4))
        self.assertEqual(len(first["late"]), 1)
        self.db.rollback()
        self.assertEqual(self.db.execute("SELECT count(*) FROM feed_late").fetchone(), (0,))
        self.assertEqual(first, self.observe(trade(5), trade(4)))

    def test_rollback_preserves_signal_and_same_second(self):
        self.observe(trade(3))
        self.db.commit()
        batch = (trade(3, side="SELL"), trade(3))
        first = self.observe(*batch)
        self.assertEqual([r["side"] for r in first["rows"]], ["SELL"])
        self.db.rollback()
        self.assertEqual(first, self.observe(*batch))
        self.assertTrue(self.observe(*batch, enrolled=2000)["baseline"])

    def test_empty_baseline_and_enrollment_boundary(self):
        self.assertTrue(self.observe(seen=2000)["baseline"])
        self.assertEqual(self.observe(trade(3), trade(1))["rows"][0]["ts_ms"], 3000)
        self.assertTrue(self.observe()["gap"])
        self.assertTrue(self.observe(trade(28), more=True)["gap"])

    def test_bad_page_does_not_advance_checkpoint(self):
        self.observe(trade(3))
        self.db.commit()
        for bad in [trade(3, proxy_wallet="0x" + "e" * 40), trade(4, price=0),
                    trade(4, size=float("nan")), trade(3, token_id="x"),
                    trade(3, transaction_hash=""), trade(4, side="sell"), trade(6)]:
            with self.assertRaises(ValueError):
                self.observe(trade(5), bad)
        with self.assertRaises(ValueError):
            self.observe(trade(31))
        with self.assertRaises(ValueError):
            self.observe(trade(4), seen=29000)
        self.assertFalse(self.db.in_transaction)
        self.assertEqual(len(self.observe(trade(5), trade(3))["rows"]), 1)
