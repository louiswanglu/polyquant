import json
import sqlite3
import unittest
from unittest.mock import patch

import v5_feed as feed


W = "0x" + "b" * 40


def trade(t, **changes):
    value = dict(timestamp=t, transaction_hash="0x" + f"{t:064x}", proxy_wallet=W,
                 condition_id="0x" + "1" * 64, token_id="42", price=0.5, size=5, side="BUY")
    value.update(changes)
    return value


def response(at, *rows, cursor=None):
    page = dict(data=[trade(r) if isinstance(r, int) else r for r in rows],
                pagination=dict(has_more=cursor is not None, next_cursor=cursor))
    return dict(page=page, request_ms=at-1, seen_ms=at, age_s=3)


def stamps(result, channel):
    return [r["ts_ms"] for r in result[channel]]


class FeedV5Tests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        feed.init(self.db)

    def observe(self, at, *rows, cursor=None, enrolled=1000):
        with self.db:
            return feed.poll(self.db, W, enrolled, response(at, *rows, cursor=cursor))

    def test_replay_and_empty_do_not_replace_anchor(self):
        start = self.observe(6000, 5, 3)
        self.assertEqual(start["state"], "baseline")
        self.assertEqual(stamps(start, "prior"), [3000,5000])
        with patch("v5_feed.fetch") as network:
            old = self.observe(7000, 4, 3, cursor="old")
            self.assertEqual((old["state"], old["watermark_ms"]), ("stale_page",5000))
            self.assertEqual(stamps(old, "late"), [4000])
            self.assertFalse(self.observe(8000, 4, 3)["late"])
            self.assertEqual(self.observe(9000)["state"], "stale_page")
            network.assert_not_called()
        feed.init(self.db)
        result = self.observe(10000, 9, 5, 4)
        self.assertEqual((result["state"],result["gap"]), ("continuous",False))
        self.assertEqual(stamps(result,"rows"), [9000])

    def test_recovery_never_promotes_backfilled_records(self):
        self.observe(4000, 3)
        pages = iter([response(13000, 8, 7, cursor="b"), response(15000, 6, 3)])
        def fetch(wallet, cursor):
            self.assertFalse(self.db.in_transaction)
            self.assertEqual(wallet, W)
            return next(pages)
        with patch("v5_feed.fetch", side_effect=fetch):
            r = self.observe(12000, 11, 10, cursor="a")
        self.assertEqual((r["state"], r["pages"], r["backfilled"]), ("recovered",3,3))
        self.assertEqual(stamps(r, "rows"), [10000,11000])
        self.assertEqual(stamps(r, "prior"), [6000,7000,8000])
        self.assertEqual((r["seen_ms"],r["decision_ms"],r["rows"][0]["seen_ms"]), (12000,15000,15000))
        self.assertEqual((r["age_s"],r["count"]), (3,2))
        self.assertFalse(self.observe(16000,11,10,8,7,6,3)["rows"])

    def test_age_limit_includes_recovery(self):
        self.observe(3000,2)
        with patch("v5_feed.fetch",return_value=response(70001,2)):
            r = self.observe(13000,11,10,cursor="more")
        self.assertEqual(stamps(r,"rows"),[11000])
        self.assertEqual(stamps(r,"prior"),[10000])
        self.assertEqual(stamps(self.observe(72000,12,11),"rows"),[12000])

    def test_gap_rebases_once_at_bounded_depth(self):
        self.observe(3000, 2)
        with patch("v5_feed.fetch",side_effect=[response(13000,8,cursor="b"),
                                               response(14000,7,cursor="c")]) as network:
            gap = self.observe(12000,11,cursor="a")
            self.assertEqual(network.call_count, 2)
        self.assertTrue(gap["gap"])
        self.assertEqual(gap["state"], "gap")
        self.assertFalse(gap["rows"])
        self.assertEqual(stamps(gap, "prior"),[7000,8000,11000])
        self.assertEqual(stamps(self.observe(16000,14,11),"rows"), [14000])
        self.assertEqual(self.db.execute("SELECT gaps FROM v5f_heads").fetchone(),(1,))

    def test_same_second_dedup_late_and_rollback(self):
        self.observe(7000,5)
        follow = response(8000,trade(5, side="SELL"),5,trade(5,size=5.0),4)
        first = feed.poll(self.db,W,1000,follow)
        self.assertEqual(first["rows"][0]["side"],"SELL")
        self.assertEqual(stamps(first,"late"),[4000])
        self.db.rollback()
        self.assertEqual(feed.poll(self.db,W,1000,follow),first)
        self.db.commit()
        self.assertEqual(len(self.observe(9000,trade(5, side="SELL"),5,4)["rows"]),0)
        self.assertTrue(self.observe(11000,10,5,enrolled=9500)["baseline"])

    def test_invalid_or_overlapping_page_is_atomic(self):
        self.observe(5000,4)
        for page in [response(12000,trade(9,proxy_wallet="0x"+"f"*40),4),
                     response(12000,8,9),response(12000,11,4),response(12000,10,4),
                     response(12000,8,cursor="x"),response(11000,8),response(12000)]:
            with self.subTest(page=page), patch("v5_feed.fetch",return_value=page):
                with self.assertRaises(ValueError):
                    self.observe(11000,10,cursor="x")
                self.assertEqual(self.db.execute("SELECT count(*) FROM v5f_seen").fetchone(),(1,))
        self.assertEqual(stamps(self.observe(16000,10,4),"rows"),[10000])

    def test_empty_baseline_and_invalid_clock(self):
        self.observe(4000)
        self.assertEqual(stamps(self.observe(6000,5,3),"rows"),[5000])
        with self.assertRaises(ValueError):
            self.observe(5000,4)
        with self.assertRaises(ValueError):
            self.observe(8000,9)
        with self.assertRaises(ValueError):
            self.observe(8000,trade(6,size=0),5)
        self.assertEqual(stamps(self.observe(9000,6,5),"rows"),[6000])

    def test_fetch_clock_and_cache_age(self):
        with patch("v5_feed.urlopen") as send, patch("v5_feed.time.time_ns",side_effect=[1000000,5000000]):
            stream = send.return_value.__enter__.return_value
            stream.headers = {"Age":"7"}
            stream.read.return_value = json.dumps(response(1)["page"]).encode()
            result = feed.fetch(W,"a+b")
            self.assertEqual((result["request_ms"],result["seen_ms"],result["age_s"]), (1,5,7))
            self.assertIn("cursor=a%2Bb",send.call_args.args[0].full_url)

