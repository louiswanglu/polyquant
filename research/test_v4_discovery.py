import json
import sqlite3
import unittest

import markets
from v4_discovery import discover, event_count


A = "0x" + "a" * 40
B = "0x" + "b" * 40
CUTOFF = 200_000_000


class DiscoveryTests(unittest.TestCase):
    def setUp(self):
        self.t = sqlite3.connect(":memory:")
        self.m = sqlite3.connect(":memory:")
        self.addCleanup(self.t.close)
        self.addCleanup(self.m.close)
        markets.init(self.m)
        self.t.execute("CREATE TABLE trades(wallet, token TEXT, ts, first_seen_ms, side, raw)")
        self.t.execute("CREATE INDEX by_token ON trades(token)")

    def market(self, c="c", token="1", event="A", at=1000, payout=None, **changes):
        m = dict(tags=[dict(slug="soccer")], events=[dict(slug=event)], active=True,
                 closed=payout is not None, gameStartTime="1970-01-02T12:00:00Z")
        m.update(changes)
        self.m.execute("INSERT INTO markets VALUES(?,?,?,?,?,?,?,?)",
                       (c,token,at,"sports",event,payout,"side",json.dumps(m)))

    def trade(self, token="1", wallet=A, side="BUY", ts=2, seen=2500, c="C", slug=None):
        self.t.execute("INSERT INTO trades VALUES(?,?,?,?,?,?)",
                       (wallet,token,ts,seen,side,json.dumps(dict(condition_id=c,event_slug=slug))))

    def test_aggregate_both_directions_without_reading_winner(self):
        self.market()
        self.market(token="2")
        self.market(at=CUTOFF, payout="0")
        self.market(c="x",token="3")
        self.market(c="x",token="3",at=CUTOFF,payout="1")
        self.trade()
        self.trade(token="2", wallet=A.upper(), side="SELL")
        self.trade(token="3", c="x", ts=86401, seen=86402000)
        self.trade(token="2", wallet=B, side="SELL")
        self.assertEqual(discover(self.t,self.m,CUTOFF-1), [])
        rows = discover(self.t,self.m,CUTOFF)
        a,b = rows
        self.assertEqual((a["wallet"],a["events"],a["buys"],a["sells"]), (A,1,2,1))
        self.assertEqual((a["day_ids"],a["active_days"],a["event_ids"]), ([0,1],2,["A"]))
        self.assertEqual((b["wallet"],b["buys"],b["sells"]), (B,0,1))
        self.m.execute("UPDATE markets SET payout='1' WHERE payout='0'")
        self.assertEqual(discover(self.t,self.m,CUTOFF), rows)
        self.assertFalse(a["history_verified"])
        json.dumps(rows)

    def test_no_hindsight_or_reuse_after_market_suspension(self):
        self.market(at=2501)
        self.market(at=3000,acceptingOrders=False)
        self.market(at=4000,events=[dict(live=True)])
        self.market(at=5000,gameStartTime="1970-01-02 12:00:00")
        self.market(at=6000,gameStartTime="1970-01-01T00:00:10Z")
        self.market(at=12000,payout="1")
        for seen in (2500,3000,4000,5000,10000,13000,CUTOFF+1):
            self.trade(seen=seen)
        self.trade(seen=2600,c="x")
        self.trade(seen=2600,slug="mismatch")
        self.trade(ts=3,seen=2600)
        self.trade(wallet="invalid",seen=2600)
        self.assertFalse(discover(self.t,self.m,CUTOFF))
        self.trade(seen=2501)
        self.assertEqual(discover(self.t,self.m,CUTOFF)[0]["buys"], 1)
        self.market(at=7500,event="conflict")
        self.assertFalse(discover(self.t,self.m,CUTOFF))

    def test_read_only_event_pages_and_empty_batch(self):
        for c, token, event, tag in (("c","1","A","nba"), ("x","2","B","esports")):
            self.market(c,token,event,tags=[dict(slug=tag)])
            self.market(c,token,event,at=CUTOFF,payout="0")
            self.trade(token,c=c)
        for db in (self.t,self.m):
            db.commit()
            db.execute("PRAGMA query_only=ON")
        self.assertEqual(event_count(self.m,CUTOFF),2)
        self.assertFalse(discover(self.t,self.m,CUTOFF,1,0))
        self.assertEqual(discover(self.t,self.m,CUTOFF,1,1)[0]["event_ids"],["B"])
        self.assertFalse(discover(self.t,self.m,CUTOFF,1,2))

    def test_chunk_seek_and_no_accidental_table_scan(self):
        self.market()
        self.market(at=CUTOFF,payout="0")
        for _ in range(1025):
            self.trade()
        self.assertEqual(discover(self.t,self.m,CUTOFF)[0]["buys"],1025)
        for count,offset in ((0,0), (101,0), (1,-1)):
            with self.assertRaises(ValueError):
                discover(self.t,self.m,CUTOFF,count,offset)
        self.t.execute("DROP INDEX by_token")
        with self.assertRaises(sqlite3.OperationalError):
            discover(self.t,self.m,CUTOFF)
