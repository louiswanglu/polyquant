"""合成的多来源钱包覆盖测试，不接入采集器。"""
import json
import sqlite3
import unittest

import wallet_coverage as w


NOW = 1800000000000
MODEL = "0x" + "a" * 40
CONTROL = "0x" + "0" * 40


class WalletCoverage(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.db.executescript("""
            CREATE TABLE polls(wallet,stamp,state,decision);
            CREATE TABLE observations(id INTEGER PRIMARY KEY,source,channel,stamp,body);
            CREATE TABLE intent_buys(wallet,token,tx,seen);
            CREATE TABLE samples(wallet,segment,at,reason,audit);
        """)
        self.selection = dict(updated_ms=NOW-1, model={MODEL:{"admitted_ms":NOW-90000}},
                              control={CONTROL:{"admitted_ms":NOW-70000}})
        self.engine = dict(wallets=2,version="v7-paper-8",v5=100,direct=0)

    def run_report(self):
        return w.coverage(self.selection, self.engine, NOW-100000, NOW, NOW,
                          self.db, self.db, self.db)

    def test_distinct_pool_and_clock(self):
        self.db.executemany("INSERT INTO polls VALUES(?,?,?,?)", [
            (MODEL,NOW-1,"continuous",NOW-1), (CONTROL,NOW-3,"gap",NOW-2),
            (CONTROL,NOW-2,"continuous",NOW)])
        body = dict(wallet=MODEL, token="secret", condition="private", tx="x", side="BUY")
        for i, (channel, stamp) in enumerate([("rows",NOW-70001),("rows",NOW-5),
                                              ("rows",NOW-4),("rows",NOW),("late",NOW-2)]):
            self.db.execute("INSERT INTO observations VALUES(?,?,?,?,?)",
                            (i+1,"wallet",channel,stamp,json.dumps(dict(body,tx="x" if i in (1,2) else str(i)))))
        self.db.executemany("INSERT INTO intent_buys VALUES(?,?,?,?)", [(MODEL,"secret","x",NOW-3)]*2)
        self.db.execute("INSERT INTO samples VALUES(?,?,?,?,?)", (CONTROL,"s",NOW-1,"cold_start","{}"))
        r = self.run_report()
        self.assertEqual(r["start_ms"], NOW-70000)
        self.assertEqual(r["model"]["buy_keys"]["wallet"], 1)
        self.assertEqual(r["model"]["intent_keys"], 1)
        self.assertEqual(r["model"]["latest_ok_120s"], 1)
        self.assertEqual(r["control"]["latest_ok_120s"], 0)
        self.assertEqual(r["control"]["gap_wallets"], 1)
        self.assertEqual(r["control"]["main_events"], 1)
        self.assertEqual(r["model"]["main_events"], 0)
        for raw in (MODEL, CONTROL, "secret", "private"):
            self.assertNotIn(raw, json.dumps(r))

    def test_timeliness_and_model_boundaries(self):
        self.selection["model"][MODEL].update(published_ms=NOW-20000,segments={"s":{}})
        for i, age in enumerate((12000,12001,-1)):
            seen = NOW-1
            body = dict(wallet=MODEL,token="t",condition="c",tx=str(i),side="BUY",ts_ms=seen-age)
            self.db.execute("INSERT INTO observations VALUES(?,?,?,?,?)",
                            (i+1,"wallet","rows",seen,json.dumps(body)))
        for segment, age in [("s",1),("x",1),("s",19999)]:
            self.db.execute("INSERT INTO samples VALUES(?,?,?,?,?)",
                            (MODEL,segment,NOW-1,"cold_start",json.dumps(dict(source_ms=age))))
        r = self.run_report()
        self.assertEqual(r["model"]["seen_within_12s"], 1)
        self.assertEqual(r["model_support"], dict(same_segment=1,other_segment=1,unknown=1))

    def test_discovery_new_vs_already_known(self):
        self.db.executescript("""
            CREATE TABLE lane(wallet,reason,last_ms,models);
            CREATE TABLE discovery_seen(wallet,event,stamp);
            CREATE TABLE discovery_queue(wallet,stamp);
            INSERT INTO lane VALUES('w','history_truncated',1,NULL),
                ('x','history_truncated,high_reduction',1,NULL),('y','PRIVATE',NULL,NULL);
            INSERT INTO discovery_queue VALUES('w',1);
        """)
        self.db.executemany("INSERT INTO discovery_seen VALUES(?,?,?)",[
            ("w","e1",NOW-1),("w","e2",NOW-1),("b","e2",NOW-1),("b","e3",NOW-1),
            ("z","future",NOW),("z","old",NOW-7*w.DAY-1)])
        r = w.discovery(self.db,NOW)
        self.assertEqual((r["wallets"],r["repeated"],r["repeated_not_in_lane_now"]),(2,2,1))
        self.assertEqual(r["only_quality_tags"],1)
        self.assertEqual(r["current_tags"]["history_truncated"],2)
        self.assertNotIn("PRIVATE",json.dumps(r))

    def test_identity_summary_keeps_latest_only(self):
        self.db.executescript("""
            CREATE TABLE lane(wallet,reason,last_ms);
            CREATE TABLE history(wallet,stamp,report);
            INSERT INTO lane VALUES('w','invalid_trade_rows',2), ('x','invalid_trade_rows,high_reduction',2);
            INSERT INTO history VALUES('w',1,'{}'), ('x',2,'{}');
        """)
        item = dict(reason="invalid_event_slug", raw=dict(event_slug="",tx="PRIVATE"),
                    invalid_fields=["event_slug", "outcome"])
        self.db.execute("INSERT INTO history VALUES('w',2,?)", (json.dumps(dict(identity=[item,item])),))
        self.assertEqual(w.identity_gaps(self.db),dict(reports=1,empty_slug=1,also_outcome=1,also_index=0))

    def test_post_cutoff_roster_and_later_stale_poll(self):
        with self.assertRaises(ValueError):
            w.roster(self.selection, self.engine, NOW-100000, NOW-2, NOW)
        self.db.executemany("INSERT INTO polls VALUES(?,?,?,?)", [
            (MODEL,NOW-100,"continuous",NOW-100), (MODEL,NOW-10,"stale_page",NOW-10)])
        model = self.run_report()["model"]
        self.assertEqual(model["polled"],1)
        self.assertEqual(model["latest_ok_120s"],0)

    def test_invalid_selection(self):
        for field, bad in [("updated_ms",NOW-900001), ("stale",True),
                           ("control",self.selection["model"]), ("model",{MODEL:{"admitted_ms":NOW+1}})]:
            old = self.selection.copy()
            self.selection[field] = bad
            with self.assertRaises(ValueError):
                self.run_report()
            self.selection = old

    def test_future_cursor_and_missing_polls(self):
        self.engine["v5"] = 0
        self.db.execute("INSERT INTO observations VALUES(1,'chain','rows',?,?)",
                        (NOW-2,json.dumps(dict(wallet=MODEL,token="t",condition="c",tx="x",side="BUY"))))
        r = self.run_report()["model"]
        self.assertEqual(r["buy_keys"]["chain"], 0)
        self.assertEqual(r["polled"], 0)
        self.assertEqual(r["no_observed_rows"], 1)
