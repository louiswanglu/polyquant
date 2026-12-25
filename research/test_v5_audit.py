import json
import sqlite3
import unittest

from v5_audit import audit


class AuditTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.db.executescript("""
            CREATE TABLE source(id INTEGER PRIMARY KEY, seen INTEGER, decision TEXT, body TEXT);
            CREATE TABLE orders(id INTEGER PRIMARY KEY, source_id INTEGER, body TEXT);
        """)

    def add(self, seen, ts, kind="gap", wallet="secret_a", **fields):
        r = dict(wallet=wallet, seen_ms=seen, ts_ms=ts, tx=f"trade_{ts}", condition="c",
                 token="t", price="0.5", size="10", side="BUY")
        r.update(fields)
        self.db.execute("INSERT INTO source(seen,decision,body) VALUES(?,?,?)",
                        (seen, kind, json.dumps(r)))

    def order(self, ref, seen, **fields):
        r = dict(wallet="secret_a", seen_ms=seen, ts_ms=1000)
        r.update(fields)
        self.db.execute("INSERT INTO orders(source_id,body) VALUES(?,?)", (ref,json.dumps(r)))

    def test_gap_identity_and_head_rollback(self):
        self.add(5000,4000,"baseline")
        self.add(6000,2000)
        self.add(6000,3000)
        self.add(6000,3000,wallet="secret_b")
        self.add(7000,3000,price="0.50")
        self.add(7000,2000)
        self.add(8000,3000,tx="other")
        self.add(9000,1000,"late")
        self.add(10000,5000,"queued")
        self.add(11000,6000,"prior_activity")
        report = audit(self.db)
        source = report["source"]
        self.assertEqual((source["gap_rows"],source["gap_pages"]), (6,4))
        self.assertEqual((source["repeated_gap_pages"],source["distinct_gap_pages"]), (1,3))
        self.assertEqual(source["head_regressions"],1)
        self.assertEqual(source["incremental_rows"],2)
        self.assertEqual(source["late_rows"],1)
        self.assertEqual(len(source["wallets"]),2)
        self.assertNotIn("secret_",json.dumps(report))
        self.assertNotIn("trade_",json.dumps(report))

    def test_stage_counts_and_unknown_market(self):
        self.order(1,62000,reason="stale_signal",raw={"slug":"cs2-x"})
        self.order(2,61000,reason="stale_signal")
        self.order(3,500,reason="stale_signal")
        self.order(4,1300,reason="unsupported_or_inactive",meta_ms=1600,segment=None)
        for i in range(2):
            self.order(5,1200,meta_ms=1500,request_ms=2200,received_ms=2400,segment="soccer:totals")
        self.order(6,1400,meta_ms=1550,reason="market_mismatch")
        orders = audit(self.db)["orders"]
        self.assertEqual(orders["stale"], dict(at_seen=1,after_seen=1,unknown=1))
        self.assertEqual(orders["targets"], dict(target=2,non_target=1,unknown=4))
        self.assertEqual(orders["unique_sources"],6)
        self.assertEqual(orders["unique_source_age_ms"]["n"],5)
        self.assertEqual(orders["latency_ms"]["source_to_seen"]["p95"],61000)
        self.assertEqual(orders["latency_ms"]["meta_to_request"]["p50"],700)
        self.assertEqual(orders["latency_ms"]["request_to_received"]["p99"],200)
        self.assertIsNone(orders["latency_ms"]["source_to_fill"]["max"])

    def test_truncation_omits_split_and_preserves_transaction(self):
        self.add(6000,2000)
        self.add(6000,3000)
        self.add(7000,4000)
        self.order(1,1500)
        self.order(2,1600)
        self.db.execute("PRAGMA query_only=ON")
        result = audit(self.db, source_limit=2,order_limit=1)
        self.assertTrue(result["source"]["truncated"])
        self.assertEqual(result["source"]["omitted_boundary_rows"],1)
        self.assertEqual(result["source"]["gap_pages"],1)
        self.assertTrue(result["orders"]["truncated"])
        self.assertTrue(self.db.in_transaction)
        self.db.rollback()
        self.assertEqual(audit(self.db)["orders"]["attempts"],0)
        self.assertFalse(self.db.in_transaction)

    def test_unknown_identity_is_not_proof_of_repeat(self):
        self.add(6000,2000,tx=None)
        self.add(7000,2000,tx=None)
        self.db.execute("INSERT INTO source(seen,decision,body) VALUES(?,?,?)",(9000,"gap","bad"))
        source = audit(self.db)["source"]
        self.assertEqual((source["invalid_rows"], source["unverified_gap_pages"]), (1,2))
        self.assertEqual(source["repeated_gap_pages"],0)
        for bad in (-1,True,0,50001):
            with self.assertRaises(ValueError):
                audit(self.db, source_limit=bad)
