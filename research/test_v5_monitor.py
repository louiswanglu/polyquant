import json
import sqlite3
import unittest
from unittest.mock import patch

import v5_monitor as m
from test_v5_feed import W, response


class MonitorTests(unittest.TestCase):
    def setUp(self):
        self.db, self.chain, self.meta = [sqlite3.connect(":memory:") for _ in range(3)]
        for db in (self.db,self.chain,self.meta):
            self.addCleanup(db.close)
        m.init(self.db)
        self.chain.executescript("""CREATE TABLE verified_blocks(height INTEGER PRIMARY KEY,hash,seen_ms);
            CREATE TABLE matches(height,block_hash,wallet,tx,idx,token,side,ts,size,price,seen_ms);
            CREATE INDEX matches_height ON matches(height);
            INSERT INTO verified_blocks VALUES(1,'a',1100);""")
        self.meta.execute("CREATE TABLE markets(token,condition,observed_ms)")
        self.step()

    def step(self):
        with patch("v5_monitor.now_ms",return_value=6000):
            m.advance(self.db,self.chain,self.meta,{W},1000)

    def add(self, block="b"):
        self.chain.execute("INSERT INTO verified_blocks VALUES(2,'b',5200)")
        self.chain.execute("INSERT INTO matches VALUES(2,?,?,?,1,'42','BUY',5,'5','0.50',5100)",
                           (block,W,"0x"+f"{5:064x}"))

    def test_clock_and_non_replay(self):
        self.add()
        self.meta.execute("INSERT INTO markets VALUES('42','c',5001)")
        self.step()
        self.step()
        self.assertEqual(self.db.execute("SELECT count(*),age FROM observations").fetchone(),(1,1000))
        body = json.loads(self.db.execute("SELECT body FROM observations").fetchone()[0])
        self.assertEqual((body["height"],body["block_hash"],body["seen_ms"]),(2,"b",6000))
        self.assertEqual(m.ingest(self.db,W,1000,response(3000,2)),"baseline")
        m.ingest(self.db,W,1000,response(9100,5,2))
        result=m.live_pairs(self.db,1000)
        self.assertEqual(result["matched"],1)
        self.assertEqual(result["wallet_minus_chain"]["p50"],3100)
        self.assertEqual(result["earliest"]["p50"],1000)

    def test_block_mismatch_does_not_advance(self):
        self.add("bad")
        with self.assertRaises(ValueError):
            self.step()
        self.assertEqual(self.db.execute("SELECT height FROM run").fetchone()[0],1)
        self.assertEqual(self.db.execute("SELECT count(*) FROM observations").fetchone()[0],0)

    def test_no_future_mapping(self):
        self.meta.execute("INSERT INTO markets VALUES('42','future',6100)")
        self.add()
        self.step()
        self.assertEqual(self.db.execute("SELECT channel FROM observations").fetchone()[0],"unmapped")

    def test_later_resolution_not_backdated(self):
        self.add()
        self.step()
        data = dict(conditionId="0x"+"a"*64,question="<unsafe>",clobTokenIds=["42","43"],
                    outcomes=["Yes","No"],events=[dict(slug="event")])
        with patch("v4_identity._lookup",return_value=[data]),patch("v5_monitor.now_ms",return_value=7000):
            m.resolve(self.db)
        state = m.snapshot(self.db,[W],1000,{})
        self.assertEqual(state["recent"][0]["channel"],"unmapped")
        self.assertEqual(state["recent"][0]["title"],"事后核实 · <unsafe>")
        from v5_view import render
        page = render(state)
        self.assertNotIn("<unsafe>",page)
        self.assertIn("&lt;unsafe&gt;",page)

    def test_timeout_and_replay(self):
        m.ingest(self.db,W,1000,response(3000,2))
        m.ingest(self.db,W,1000,response(70000,5,2))
        m.ingest(self.db,W,1000,response(72000,2))
        status=m.snapshot(self.db,[W],1000,{})
        self.assertEqual(status["sources"]["wallet"]["channels"],{"timeout":1})
        self.assertEqual(status["polls"]["states"]["stale_page"],1)
        self.assertNotIn(W,json.dumps(status))

    def test_telemetry_failure_rolls_back_anchor(self):
        with patch("v5_monitor.record",side_effect=ValueError):
            with self.assertRaises(ValueError):
                m.ingest(self.db,W,1000,response(3000,2))
        self.assertEqual(m.ingest(self.db,W,1000,response(3100,2)),"baseline")
