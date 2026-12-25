import json
from decimal import Decimal as D
import sqlite3
import unittest
from unittest.mock import patch

import sports_probe as probe


def book(at=2100, ask="0.53", size="15") -> dict:
    return dict(condition="c", token="7", request_ms=at, received_ms=at+100,
                payload=dict(market="c", asset_id="7", timestamp=str(at), min_order_size="5",
                             bids=[dict(price="0.49", size="10")], asks=[dict(price=ask, size=size)]))


class ProbeTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.db.execute("CREATE TABLE orders(id INTEGER PRIMARY KEY, status, body, book, slug)")
        probe.init(self.db)
        self.quote = self.mock("books.fetch")
        self.fetch = self.mock("markets.fetch")
        self.mock("time.sleep")
        self.market: dict = dict(conditionId="c", events=[dict(id=42, slug="cup")], clobTokenIds=["7","8"],
                                 outcomes=["Over","Under"], outcomePrices=["1","0"],
                                 resolutionStatus="resolved", closed=True)
        self.fetch.return_value = ([self.market], 600000)
        self.quote.return_value = book(61100)

    def mock(self, name):
        p = patch("sports_probe." + name)
        self.addCleanup(p.stop)
        return p.start()

    def add(self, quote=None, status="rejected", **changes):
        r: dict = dict(event="42", token="7", condition="c", side="BUY", price="0.50",
                       seen_ms=1000, ts_ms=900, meta_ms=1100, start_ms=500000, fee_rate="0.05",
                       request_ms=2100, received_ms=2200)
        r.update(changes)
        with self.db:
            self.db.execute("INSERT INTO orders(status,body,book,slug) VALUES(?,?,?,?)",
                            (status,json.dumps(r),json.dumps(quote) if quote else None,"cup"))

    def test_rejects_and_fills_are_isolated(self):
        self.add(book())
        self.add(status="pending", fill_ms=2200)
        self.add(event="cup")  # rejected before numeric market resolution
        original = self.db.execute("SELECT * FROM orders").fetchall()
        result = probe.tick(self.db, 600000)
        self.assertEqual((result["rejected"],result["resolved"],result["wins"]), (2,2,2))
        self.assertEqual(result["hypothetical_n"], 1)
        net = D(result["hypothetical_net"])
        self.assertTrue(D("4.20") < net < D("4.23"))
        self.assertEqual(result["missing"], 9)
        self.quote.assert_not_called()
        self.fetch.assert_called_once_with(["c"], True)
        probe.init(self.db)
        self.assertEqual(probe.tick(self.db, 999999), result)
        self.assertEqual(self.db.execute("SELECT * FROM orders").fetchall(), original)
        json.dumps(result)

    def test_no_execution_without_valid_original_depth_fee_and_time(self):
        self.add()
        self.add(book(), fee_rate=None)
        self.add(book(size="8"))
        self.add(book(ask="0.54"))
        self.add(book(1999))
        self.add(book(), meta_ms=3100)
        self.add(dict(book(), token="8"))
        self.market["outcomePrices"] = ["0", "1"]
        result = probe.tick(self.db,600000)
        self.assertEqual((result["resolved"],result["wins"]), (7,0))
        self.assertEqual(result["hypothetical_n"],0)
        self.assertIsNone(result["hypothetical_net"])

    def test_ambiguous_or_mismatched_not_paid_and_retry_throttled(self):
        self.add(book())
        self.fetch.return_value = ([self.market,self.market],600000)
        self.assertEqual(probe.tick(self.db,600000)["resolved"],0)
        self.fetch.return_value = ([dict(self.market, events=[dict(id=43)])],900000)
        probe.tick(self.db,615000)
        self.assertEqual(self.fetch.call_count,1)
        self.assertEqual(probe.tick(self.db,900000)["resolved"],0)
        self.fetch.return_value = ([dict(self.market,resolutionStatus="disputed")],1200000)
        self.assertEqual(probe.tick(self.db,1200000)["resolved"],0)
        self.fetch.return_value = ([dict(self.market,outcomePrices=["0","1"])],1500000)
        self.assertLess(D(probe.tick(self.db,1500000)["hypothetical_net"]),0)

    def test_mark_times_are_real_and_never_backfilled(self):
        self.add()
        self.add(status="pending")
        self.assertEqual(probe.tick(self.db,60999)["markouts"],0)
        self.assertEqual(probe.tick(self.db,61000)["markouts"],2)
        self.quote.assert_called_once_with("7", "c")
        self.assertEqual(self.db.execute("SELECT mid FROM probe_marks WHERE point='1m'").fetchone()[0],"0.51")
        old = book(301100)
        old["payload"]["timestamp"] = "280000"
        self.quote.return_value = old
        self.assertEqual(probe.tick(self.db,301000)["mark_states"]["stale"],2)
        self.quote.return_value = book(440100)
        result = probe.tick(self.db,440000)
        self.assertEqual((result["markouts"], result["missing"]), (4,2))
        self.fetch.assert_not_called()

    def test_book_limit_and_failures(self):
        for i in range(5):
            self.add(token=str(i), start_ms=None)
        self.quote.side_effect = TimeoutError()
        self.fetch.side_effect = TimeoutError()
        result = probe.tick(self.db,61000)
        self.assertEqual(self.quote.call_count,probe.BOOK_LIMIT)
        self.assertEqual(result["missing"],5+probe.BOOK_LIMIT)
        self.assertEqual(probe.tick(self.db,92000)["mark_states"]["expired"],5-probe.BOOK_LIMIT)
