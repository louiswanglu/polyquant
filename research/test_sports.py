import json
import sqlite3
import unittest

from markets import init
from sports import archive, discover, forward, segment, simulate, snapshots


class SportsTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        init(self.db)
        self.db.execute("CREATE TABLE trades(wallet,ts,first_seen_ms,side,price,size,token,raw,tx)")
        self.db.execute("INSERT INTO trades VALUES(?,?,?,?,?,?,?,?,?)",
                        ("W", 2, 2200, "BUY", "0.5", "10", "t", json.dumps(dict(condition_id="C")), "x"))
        self.market = dict(tags=[dict(slug="soccer")], sportsMarketType="totals",
                           gameStartTime="1970-01-01 00:00:10+00:00", feesEnabled=False,
                           active=True, closed=False)
        self.frozen = dict(cutoff_ms=1000, training_events=[], profiles=[
            dict(wallet="w", segment="soccer:totals", candidate=True)])

    def metadata(self, at, payout=None):
        self.db.execute("INSERT INTO markets VALUES(?,?,?,?,?,?,?,?)",
                        ("c", "t", at, "sports", "e", payout, "Over", json.dumps(self.market)))

    def test_forward_settlement(self):
        self.metadata(1500)
        self.metadata(11000, "0")
        paths, outcomes, _ = archive(self.db, self.db, 12000)
        signal, = forward(paths, self.frozen, self.db)
        self.assertNotIn("payout", signal)
        raw = dict(condition="c", token="t", request_ms=3200, received_ms=3300,
                   payload=dict(asset_id="t", market="c", timestamp="3250",
                                asks=[dict(price="0.5", size="10")]))
        book, = snapshots([json.dumps(raw)], {"t"}, 12000)
        row, = simulate([signal], [book], outcomes)
        self.assertEqual(row["status"], "lost")
        self.assertEqual(float(row["net_usd"]), -5)
        for changes, reason in [(dict(request_ms=2199), "premature_request"),
                                (dict(exchange_ms=3400), "stale_exchange_book")]:
            row, = simulate([signal], [dict(book, **changes)], outcomes)
            self.assertEqual(row["reason"], reason)
        self.frozen["training_events"] = ["e"]
        self.assertFalse(list(forward(paths, self.frozen, self.db)))

    def test_metadata_must_be_known(self):
        self.metadata(2300)
        paths, _, coverage = archive(self.db, self.db, 3000)
        self.assertEqual(coverage["missing_prior_metadata"], 1)
        self.assertEqual(discover(paths, 3000)["profiles"], [])
        self.assertFalse(list(forward(paths, self.frozen, self.db)))

    def test_unknown_start_and_same_batch_reversal(self):
        self.market["gameStartTime"] = "1970-01-01 10:00:00"
        self.metadata(1500)
        paths, _, _ = archive(self.db, self.db, 3000)
        self.assertFalse(list(forward(paths, self.frozen, self.db)))
        self.market["gameStartTime"] += "+00:00"
        self.metadata(1700)
        self.db.execute("INSERT INTO trades SELECT wallet,ts,first_seen_ms,'SELL',price,size,token,raw,tx FROM trades")
        paths, _, _ = archive(self.db, self.db, 3000)
        self.assertFalse(list(forward(paths, self.frozen, self.db)))

    def test_segments(self):
        self.assertEqual(segment(dict(slug="cs2-x", sportsMarketType="child_moneyline")), "cs2:map")
        self.assertEqual(segment(dict(slug="dota2-x", sportsMarketType="moneyline")), "dota2:series")
        self.assertIsNone(segment(dict(slug="nba-x", sportsMarketType="moneyline")))
