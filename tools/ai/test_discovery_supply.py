"""Synthetic discovery and breadth window coverage tests."""
import json
import sqlite3
import unittest

import discovery_supply as d


NOW = 1800000000000


class Supply(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.db.executescript("""
            CREATE TABLE discovery_runs(stamp,rows,requested,unverified,added);
            CREATE TABLE discovery_seen(wallet,event,stamp);
            CREATE TABLE discovery_queue(wallet,stamp);
            CREATE TABLE breadth_runs(stamp,requested,nonpregame,invalid,pairs);
            CREATE TABLE breadth_seen(wallet,event,segment,stamp,token);
            CREATE TABLE breadth_probes(event,segment,stamp,cents);
            CREATE TABLE breadth_probe_detail(event,stamp,source,reason);
            CREATE TABLE breadth_forward(event,segment,stamp,won,resolved);
            CREATE TABLE breadth_probe_timing(event,stamp,attempt,source,reason,cents,confirmed_ms,trade_ms,trade_seen_ms,request_ms,received_ms,checked_ms,exchange_ms);
            CREATE TABLE lane(wallet,last_ms,models);
        """)
        self.db.executemany("INSERT INTO discovery_runs VALUES(?,?,?,?,?)", [
            (NOW-1, 1000, 3, 0, 2), (NOW-100, 1000, 0, 0, 0), (NOW-86400000-1, 1000, 9, 0, 9)])
        self.db.executemany("INSERT INTO discovery_seen VALUES(?,?,?)", [
            ("a","e1",NOW-1), ("a","e2",NOW-2), ("b","e2",NOW-3), ("c","e3",NOW-4), ("z","old",NOW-9*86400000)])
        self.db.executemany("INSERT INTO discovery_queue VALUES(?,?)", [("a",NOW-100),("x",NOW-1)])
        self.db.executemany("INSERT INTO lane VALUES(?,?,?)", [("a",NOW-2,"{}"),("b",None,None)])
        self.db.executemany("INSERT INTO breadth_runs VALUES(?,?,?,?,?)", [(NOW-1,30,12,3,8)])
        self.db.executemany("INSERT INTO breadth_seen(wallet,event,segment,stamp) VALUES(?,?,?,?)", [
            ("w1","x1","nba:totals",NOW-1),("w1","x2","nba:totals",NOW-2),("w2","x1","nba:totals",NOW-3)])
        self.db.executemany("INSERT INTO breadth_probes VALUES(?,?,?,?)", [
            ("x1","nba:totals",NOW-1,60000), ("x2","nba:totals",NOW-2,0), ("x3","nba:totals",NOW-3,None)])
        self.db.executemany("INSERT INTO breadth_probe_detail VALUES(?,?,?,?)", [
            ("x1",NOW-1,"rest","ok"), ("x2",NOW-2,"rest","chase"), ("x3",NOW-3,"rest","unlisted")])
        self.db.executemany("INSERT INTO breadth_forward VALUES(?,?,?,?,?)", [
            ("x1","nba:totals",NOW-1,1,NOW-1), ("x2","nba:totals",NOW-2,None,None),
            ("later","nba:totals",NOW-3,1,NOW+1), ("old","nba:totals",NOW-d.DAY-1,1,NOW-2)])

    def report(self):
        return d.summarize(self.db, NOW, NOW-d.DAY)

    def test_window_sums_and_distinct_units(self):
        r = self.report()
        self.assertEqual(r["window"], {"start_ms": NOW-d.DAY, "end_ms": NOW})
        self.assertEqual(r["discovery"]["runs"], 2)
        self.assertEqual(r["discovery"]["rows_seen"], 2000)
        self.assertEqual(r["discovery"]["condition_queries"], 3)
        self.assertEqual(r["discovery"]["unverified"], 0)
        self.assertEqual(r["discovery"]["added_pairs"], 2)
        self.assertEqual(r["discovery"]["lookup_runs"], 1)
        self.assertEqual(r["discovery"]["seen"], {"pairs":4,"wallets":3,"events":3,"repeat_wallets":1,
                                                  "repeat_in_lane":1,"repeat_not_in_lane":0})
        self.assertEqual(r["discovery"]["queue"], {"queued":2,"studied":1,"with_model":1})
        self.assertEqual(r["breadth"]["runs"], 1)
        self.assertEqual(r["breadth"]["condition_queries"], 30)
        self.assertEqual(r["breadth"]["disabled_reasons"], {"nonpregame":12,"invalid":3})
        self.assertEqual(r["breadth"]["added_pairs"], 8)
        self.assertEqual(r["breadth"]["seen"]["pairs"], 3)
        self.assertEqual(r["breadth"]["seen"]["wallets"], 2)
        self.assertEqual(r["breadth"]["seen"]["events"], 2)
        self.assertEqual(r["breadth"]["probes"], {"events":3,"with_cents":2,"zero_cents":1,
                                                   "medium":1,"large":0,
                                                   "quality":[{"source":"rest","reason":"chase","n":1},
                                                              {"source":"rest","reason":"ok","n":1},
                                                              {"source":"rest","reason":"other","n":1}]})
        self.assertEqual(r["breadth"]["forward"], {"events":3,"settled":1,"wins":1})
        self.assertEqual(r["breadth"]["timing"]["rows"], 0)


    def test_queue_is_cumulative_snapshot_not_window_new(self):
        # Older queue entries remain in the snapshot even outside the report window.
        self.db.execute("INSERT INTO discovery_queue VALUES(?,?)", ("oldq", NOW-3*d.DAY))
        self.db.execute("INSERT INTO lane VALUES(?,?,?)", ("oldq", None, None))
        r = self.report()
        self.assertEqual(r["discovery"]["queue"], {"queued":3,"studied":1,"with_model":1})
        second = d.summarize(self.db, NOW+1, NOW+1-d.DAY)
        self.assertEqual(second["discovery"]["queue"]["queued"], 3)

    def test_reject_window_and_bad_values(self):
        with self.assertRaises(ValueError):
            d.summarize(self.db, NOW, NOW)
        with self.assertRaises(ValueError):
            d.summarize(self.db, NOW, NOW+1)
        self.db.execute("UPDATE discovery_runs SET requested=-1 WHERE stamp=?", (NOW-1,))
        with self.assertRaises(ValueError):
            self.report()

