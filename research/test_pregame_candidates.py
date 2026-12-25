import sqlite3
import unittest
from collections import Counter
from pathlib import Path
from tempfile import TemporaryDirectory
import pregame_candidates as c
import v4_study
import v7_view

T = 1798000000000
W = "0x"+"a"*40
C = "0x"+"b"*64


class CandidateTests(unittest.TestCase):
    def setUp(self):
        self.raw = dict(event_slug="cs2-a-b",proxy_wallet=W,side="BUY",token_id="1",price=0.81,
                        transaction_hash=C,condition_id=C,timestamp=T//1000,size=4)
        self.market = dict(slug="cs2-a-b",conditionId=C,sportsMarketType="moneyline",
            clobTokenIds=["1","2"],outcomes=["a","b"],events=[dict(slug="cs2-a-b",id=100)],
            gameStartTime="2030-01-01T12:00:00Z",active=True,closed=False,acceptingOrders=True)
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        v4_study.init(self.db)

    def collect(self, raw=None, market=None):
        return c.candidates([raw or self.raw]*2,T,lambda ids,closed: ([market or self.market],T+1))[1]

    def test_metadata_and_direction(self):
        self.assertEqual(self.collect(),{(W,"cs2-a-b")})
        for bad in [dict(side="SELL"),dict(timestamp=T//1000+1),dict(token_id="3"),
                    dict(timestamp=T//1000-121),dict(proxy_wallet=W[:-1]+"1"),dict(event_slug="cs2-other")]:
            self.assertFalse(self.collect(raw={**self.raw,**bad}))
        for bad in [dict(live=True),dict(active=False),dict(closed=True),dict(acceptingOrders=False),
                    dict(events=[dict(slug="cs2-a-b",id=100,live=True)]),dict(gameStartTime="2010-01-01T12:00:00Z")]:
            self.assertFalse(self.collect(market={**self.market,**bad}))
        self.assertFalse(c.candidates([self.raw],T,lambda *_:([self.market]*2,T))[1])

    def test_two_distinct_events_not_fills(self):
        for now,event in [(T,"a"),(T+1,"a"),(T+2,"b")]:
            c.record(self.db,(now,{(W,event)},Counter()),now)
            self.assertEqual(c.stats(self.db,now)["queued"],int(event=="b"))
        self.assertEqual(self.db.execute("select models,attempts from lane").fetchone(),(None,0))
        with TemporaryDirectory() as d:
            s=v4_study.publish(self.db,Path(d),dict(wallets={},events=0,cutoff_ms=T,finished_ms=T))
            self.assertEqual(s["model"],{})
            self.assertIn("赛前钱包发现",v7_view.discovery_panel(s,T+2))

    def test_hourly_cap_existing_and_expiry(self):
        self.db.execute("insert into lane(wallet,priority,origin) values(?,7,'reverse')",(W,))
        hits={(f"0x{i:039x}a",e) for i in range(18) for e in ("a","b")}
        hits.update({(W,"a"),(W,"b")})
        for stamp in (T,T+1):
            c.record(self.db,(stamp,hits,Counter()),stamp)
        self.assertEqual(c.stats(self.db,T+1)["queued"],12)
        self.assertEqual(self.db.execute("select priority from lane where wallet=?",(W,)).fetchone()[0],7)
        with self.assertRaises(ValueError):
            c.record(self.db,(T,hits,Counter()),T+301000)
        c.record(self.db,(T+8*c.DAY,set(),Counter()),T+8*c.DAY)
        self.assertEqual(self.db.execute("select count(*) from discovery_seen").fetchone()[0],0)

