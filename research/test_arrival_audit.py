import json
import sqlite3
import unittest
import arrival_audit as a
import v7_view
from unittest.mock import patch

T=1800000000000


def row(feed,delta,**changes):
    v=dict(ts_ms=T,seen_ms=T+delta,tx="0xAB",idx=2,token="a",wallet="0xW",side="BUY",
           block_hash="0xHASH",height=123,condition="0xC",size="10",price="0.75",timing_resolved_ms=T-1)
    v.update(changes)
    return feed,T+delta,json.dumps(v)


class Arrival(unittest.TestCase):
    def test_unique_pair(self):
        r=a.compare([row("chain",6100),row("cache",4200),row("cache",4600),
            row("wallet",13000,idx=None),row("chain",3000,side="SELL")],T,T+60000)
        self.assertEqual(r["pairs"]["cache"],dict(n=1,ahead=1,saved_ms=1900,mismatch=0,missing=0))
        self.assertEqual(r["delays"]["wallet"]["late"],1)
        self.assertIsNone(r["delays"]["direct"]["p50"])

    def test_old_header_not_imputed(self):
        result=a.compare([row("chain",6000,block_hash=None),row("cache",2000)],T,T+60000)
        self.assertEqual(result["pairs"]["cache"],dict(n=0,ahead=0,saved_ms=None,mismatch=0,missing=1))

    def test_time_and_identity(self):
        for changes in [dict(price="0.71"),dict(height=122),dict(token="b"),dict(size="11"),dict(block_hash="bad")]:
            r=a.compare([row("chain",6000),row("cache",4100,**changes)],T,T+60000)
            self.assertEqual(r["pairs"]["cache"]["mismatch"],1)
        for when in (T,T+1,T-86400001):
            r=a.compare([row("cache",3000,timing_resolved_ms=when)],T,T+61000)
            self.assertEqual(r["invalid"],1)
        self.assertEqual(a.compare([row("chain",5000)],T,T+59999)["delays"]["chain"]["n"],0)

    def test_conflict_and_negative_delta(self):
        r=a.compare([row("chain",7000),row("cache",7500),row("direct",2000),row("direct",2600,size="3")],T,T+90000)
        self.assertEqual(r["conflicts"],1)
        self.assertEqual(r["pairs"]["direct"]["n"],0)
        self.assertEqual(r["pairs"]["cache"]["saved_ms"],-500)

    def test_price_missing_is_not_free_profit(self):
        self.assertEqual(v7_view.quote_panel({}),"")
        p=dict(matched=1,both=0,chain_only=0,cache_only=1,full=0,better=0,faster_ms=None,
               saved_cents=None,reasons={"chain":{"limited":1},"cache":{"quoted":1}})
        html=v7_view.quote_panel({"quote_pairs":p})
        self.assertIn("平均节省 —",html)
        self.assertIn("频率限制 1",html)

    def test_single_wallet_and_market_equal_weights(self):
        rows=[("a","one",1,3000)]*10+[("a","two",2,200),("a","three",3,-500)]
        d=a.sensitivity(rows)
        self.assertEqual((d["wallets"],d["conditions"],d["blocks"]),(1,3,3))
        self.assertEqual(d["market_p50"],200)
        self.assertEqual(d["outside_n"],0)
        self.assertIsNone(d["outside_p50"])
        self.assertEqual(d["top_share"],1)
        self.assertNotIn('"one"',json.dumps(d))

    def test_exclusion_and_missing_evidence(self):
        r=a.sensitivity([("a","x",1,1),("a","y",2,2),("b","z",3,-300)])
        self.assertEqual((r["outside_n"],r["outside_p50"]),(1,-300))
        tied=a.sensitivity([("a","x",1,1),("b","y",1,2)])
        self.assertIsNone(tied["outside_p50"])
        x=a.compare([row("chain",5000,block_hash=None),row("cache",2000)],T,T+60000)
        self.assertEqual(x["sensitivity"]["cache"]["wallets"],0)

    def test_database_and_view(self):
        c=sqlite3.connect(":memory:")
        self.addCleanup(c.close)
        c.executescript("CREATE TABLE observations(source,channel,stamp,body);CREATE TABLE timing_only(stamp,body);CREATE TABLE run(height); INSERT INTO run VALUES(122); CREATE TABLE meta(k,v);INSERT INTO meta VALUES('height',123),('timing_start',1);")
        c.execute("INSERT INTO observations VALUES('chain','rows',?,?)",row("chain",6000)[1:])
        c.execute("INSERT INTO timing_only VALUES(?,?)",row("cache",4500)[1:])
        r=a.read_window(c,c,T+61000)
        with patch.object(a,"snapshot",return_value=r):
            html=v7_view.arrival_panel(T+61000)
            self.assertIn("1500",html)
            self.assertIn("只覆盖一个钱包",html)
            self.assertIn("时差集中度",html)
            self.assertNotIn("0xW",html)
            self.assertEqual(r["height_gap"],1)
