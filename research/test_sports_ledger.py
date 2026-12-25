import json
from decimal import Decimal as D
import unittest

from sports_ledger import simulate


class SportsLedgerTest(unittest.TestCase):
    def setUp(self):
        self.s = dict(wallet="w", event="e", condition="c", token="t", price="0.5",
                      ts_ms=100, seen_ms=200, start_ms=100000, fee_rate="0")
        self.b = dict(condition="c", token="t", ts_ms=1200, asks=[["0.5", "10"]])
        self.r = dict(event="e", condition="c", token="t", payout="1", resolved_ms=110000)

    def test_outcomes_and_identity(self):
        rows = simulate([self.s], [self.b], [dict(self.r, event="other")])
        self.assertEqual(rows[0]["status"], "pending")
        self.assertIsNone(rows[0]["net_usd"])
        for payout, status, net in [("1", "won", 5), ("0", "lost", -5)]:
            row, = simulate([self.s], [self.b], [dict(self.r, payout=payout)])
            json.dumps(row)
            self.assertEqual(row["status"], status)
            self.assertEqual(D(row["net_usd"]), net)
        row, = simulate([self.s], [self.b], [self.r, dict(self.r, payout="0")])
        self.assertEqual(row["status"], "pending")
        row, = simulate([self.s], [self.b], [dict(self.r, resolved_ms=1200)])
        self.assertEqual(row["reason"], "already_resolved")

    def test_depth_and_fee_per_level(self):
        book = dict(self.b, asks=[["0.52", "20"], ["0.5", "4"]])
        row, = simulate([dict(self.s, fee_rate="0.1")], [book], [])
        q = D(row["shares"]) - 4
        self.assertGreater(q, 0)
        self.assertEqual(D(row["fee_usd"]), D("0.1") + q * D("0.02496"))
        self.assertTrue(D("4.999999") < D(row["cost_usd"]) <= 5)

    def test_first_signal_and_first_eligible_book_only(self):
        books = [dict(self.b, ts_ms=1300), dict(self.b, ts_ms=1199),
                 dict(self.b, asks=[["0.5", "9"], ["0.53", "1"]])]
        rows = simulate([dict(self.s, seen_ms=201, wallet="x"), self.s], books, [])
        self.assertEqual([r["reason"] for r in rows], ["price_chase", "duplicate_event"])
        self.assertNotIn("status", self.s)

    def test_rejections(self):
        for signal, book, reason in [
            (dict(start_ms=None), {}, "unknown_start"),
            (dict(start_ms=1500), dict(ts_ms=1500), "not_prematch"),
            (dict(fee_rate=None), {}, "unknown_fee"),
            (dict(seen_ms=99), {}, "stale_signal"),
            (dict(seen_ms=60101), {}, "stale_signal"),
            ({}, dict(ts_ms=60101), "stale_book"),
            ({}, dict(token="other"), "no_book"),
            ({}, dict(ts_ms=1199), "no_book"),
            ({}, dict(asks=[["0.5", "9"]]), "insufficient_depth"),
            ({}, dict(asks=[["NaN", "10"]]), "invalid_book"),
        ]:
            with self.subTest(reason=reason):
                row, = simulate([dict(self.s, **signal)], [dict(self.b, **book)], [])
                self.assertEqual((row["status"], row["reason"]), ("rejected", reason))

    def test_capital_not_released_before_resolution(self):
        signals = [dict(self.s, event=str(i), token=str(i), start_ms=2000) for i in range(60)]
        books = [dict(self.b, token=str(i)) for i in range(60)]
        signals.append(dict(self.s, seen_ms=5000, ts_ms=4900))
        books.append(dict(self.b, ts_ms=6000))
        result = dict(self.r, event="0", token="0", resolved_ms=6001)
        self.assertEqual(simulate(signals, books, [result])[-1]["reason"], "budget")
        result["resolved_ms"] = 5999
        self.assertEqual(simulate(signals, books, [result])[-1]["status"], "pending")
        result["payout"] = "0"
        self.assertEqual(simulate(signals, books, [result])[-1]["reason"], "budget")
