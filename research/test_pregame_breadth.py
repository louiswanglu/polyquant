import sqlite3
import unittest
from collections import Counter
from unittest.mock import patch
import pregame_breadth as b
import v4_study
import v7_view

T = 1798000000000
W = "0x"+"a"*40
C = "0x"+"b"*64


class BreadthTests(unittest.TestCase):
    def setUp(self):
        self.db=sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        v4_study.init(self.db)
        self.raw=dict(event_slug="nba-x",proxy_wallet=W,side="BUY",token_id="1",price=.81,
                      transaction_hash=C,condition_id=C,timestamp=T//1000,size=4)
        self.m=dict(slug="nba-x",conditionId=C,sportsMarketType="spreads",clobTokenIds=["1","2"],
                    outcomes=["a","b"],events=[dict(slug="nba-x",id=42)],gameStartTime="2030-02-01T00:00:00Z",
                    active=True,closed=False,acceptingOrders=True)

    def sample(self, updates=None, raw=None):
        return b.sample([raw or self.raw],T,set(),lambda *_:([{**self.m,**(updates or {})}],T+1))

    def add(self, name, delay, wallet=W, source=None):
        at=T+delay
        row=dict(self.sample()[1][0],event=name,slug=name,ts_ms=source or at-10,
                 start=T+120000,wallet=wallet)
        b.record(self.db,(at,[row],Counter()),at)

    def test_guard_and_scope(self):
        self.assertEqual(self.sample()[1][0]["segment"],"nba:spreads")
        for bad in (dict(live=True),dict(closed=True),dict(active=False),dict(acceptingOrders=False),
                    dict(slug="btc-other"),dict(gameStartTime="2020-01-01T00:00:00Z")):
            self.assertFalse(self.sample(bad)[1])
        for override in (dict(token_id="4"),dict(side="SELL"),dict(proxy_wallet=W[:-1]+"0")):
            self.assertFalse(self.sample(raw={**self.raw,**override})[1])

    def test_prior_committed_only_and_no_promotion(self):
        self.add("a",100); self.add("b",200); self.add("c",300,source=T+200)
        self.add("d",400,wallet=W[:-1]+"b");self.add("d",500)
        self.assertEqual(self.db.execute("SELECT count(*) FROM breadth_forward").fetchone()[0],0)
        self.add("nba-x",600);self.add("nba-x",700)
        self.assertEqual(self.db.execute("SELECT event FROM breadth_forward").fetchall(),[("nba-x",)])
        self.assertFalse(self.db.execute("SELECT 1 FROM lane").fetchone())
        self.assertFalse(b.due(self.db,T+119999))

    def test_binary_settlement_and_immutable_direction(self):
        for i,key in enumerate(["a","b","nba-x"]):self.add(key,(i+1)*100)
        t=T+130000
        pending=b.due(self.db,t)
        evidence=dict(self.m,closed=True,outcomePrices=["1","0"],umaResolutionStatus="resolved")
        for change in (dict(umaResolutionStatus="pending"),dict(outcomePrices=["1","1"]),
                       dict(events=[dict(slug="nba-x",id=99)]),dict(closed=False)):
            self.assertIsNone(b.results(pending,lambda *_:([{**evidence,**change}],t))[0][1])
        b.settle(self.db,b.results(pending,lambda *_:([evidence],t)),t)
        b.settle(self.db,[(t+1,0,t+1,"nba-x")],t+1)
        self.assertEqual(self.db.execute("select won from breadth_forward").fetchone()[0],1)
        report=b.stats(self.db,t)
        self.assertIsNone(report["segments"]["nba:spreads"]["hit"])
        self.assertIn("nba:spreads",v7_view.breadth_panel({"breadth":report},t))

    def test_depth_is_capped_deduplicated_and_not_an_order(self):
        q = dict(request_ms=T+1,received_ms=T+500,payload=dict(timestamp=T+200,
                 market=C,asset_id="1",min_order_size="5",asks=[dict(price="0.82",size="4000"),
                 dict(price="0.84",size="2000")]))
        batch=self.sample()
        fetch=lambda *_:q
        b.probe(batch,fetch)
        self.assertEqual(batch[1][0]["cents"],82000)
        b.record(self.db,batch,T+600)
        b.record(self.db,(T+700,batch[1],batch[2]),T+700)
        stats=b.stats(self.db,T+800)["segments"]["nba:spreads"]
        self.assertEqual((stats["valid"],stats["medium"],stats["large"]),(1,1,0))
        self.assertEqual(stats.get("forward",0),0)
        q["payload"]["timestamp"]=T
        self.assertIsNone(b.depth(batch[1][0],T+1,fetch))
        q["payload"]["timestamp"]=T+200
        q["payload"]["asks"].append(q["payload"]["asks"][0])
        self.assertIsNone(b.depth(batch[1][0],T+1,fetch))

    def test_thin_ws_is_zero_not_missing_or_replaced(self):
        q=dict(request_ms=T+1,received_ms=T+4,checked_ms=T+5,payload=dict(asset_id="1",market=C,
               timestamp=T+2,min_order_size=5,asks=[dict(price="0.82",size="1")]))
        batch=self.sample()
        b.probe(batch,lambda *_:self.fail("cannot replace a valid quote"),lambda *_:q)
        b.record(self.db,batch,T+10)
        report=b.stats(self.db,T+10)
        self.assertEqual(report["quality"],[dict(source="ws",reason="thin",n=1)])
        self.assertEqual(report["segments"]["nba:spreads"]["valid"],1)
        self.assertIn("不足最小份额",v7_view.breadth_panel({"breadth":report},T+10))

    def test_stale_ws_and_rest_not_backfilled(self):
        q=dict(request_ms=T+1,received_ms=T+3000,payload=dict(asset_id="1",market=C,
               timestamp=T+100,min_order_size=5,asks=[dict(price="0.80",size="10000")]))
        batch=self.sample()
        b.probe(batch,lambda *_:q,lambda *_:q)
        b.record(self.db,batch,T+4000)
        q["payload"]["timestamp"]=T+2900
        second=self.sample()
        b.probe(second,lambda *_:q,lambda *_:q)
        b.record(self.db,second,T+5000)
        report=b.stats(self.db,T+5000)
        self.assertEqual(report["quality"],[dict(source="rest",reason="stale",n=1)])
        self.assertEqual(report["segments"]["nba:spreads"]["valid"],0)

    def test_legacy_has_no_guessed_reason(self):
        self.db.execute("INSERT INTO breadth_probes VALUES(?,?,?,NULL)",("old","nba:spreads",T))
        b.init(self.db)
        self.assertEqual(b.stats(self.db,T)["quality"],[dict(source="legacy",reason="legacy",n=1)])

    def test_ws_readonly_and_epoch_validation(self):
        import json
        from pathlib import Path
        from tempfile import TemporaryDirectory
        with TemporaryDirectory() as tmp:
            path=Path(tmp)/"book.sqlite"
            db=sqlite3.connect(path)
            db.execute("CREATE TABLE books(token,condition,epoch,seq,body,updated_ms,exch_ms,valid)")
            q=dict(epoch="epoch",seq=3,asset_id="1",market=C,timestamp=T+3,asks=[dict(price="0.8",size="5000")])
            db.execute("INSERT INTO books VALUES(?,?,?,?,?,?,?,?)",("1",C,"epoch",3,json.dumps(q),T+5,T+3,1))
            db.commit()
            r=dict(self.sample()[1][0],min_size=5)
            with patch.object(b.books,"now_ms",return_value=T+10):
                self.assertEqual(b.evaluate_depth(r,T+1,b.ws_snapshot(path,r,T+1)),(100000,"ok"))
                db.execute("UPDATE books SET seq=4")
                db.commit()
                self.assertIsNone(b.ws_snapshot(path,r,T+1))
            db.close()


    def test_probe_timing_is_observational_and_keeps_decision(self):
        q = dict(request_ms=T+1, received_ms=T+4, checked_ms=T+5,
                 payload=dict(asset_id="1", market=C, timestamp=T+2, min_order_size=5,
                              asks=[dict(price="0.82", size="1")]))
        batch=self.sample()
        b.probe(batch, lambda *_:q)
        self.assertEqual(batch[1][0]["probe_reason"], "thin")
        self.assertEqual(batch[1][0]["cents"], 0)
        self.assertEqual(len(batch[1][0]["probe_trace"]), 1)
        tr = batch[1][0]["probe_trace"][0]
        self.assertEqual((tr["confirmed_ms"],tr["trade_ms"],tr["trade_seen_ms"],
                          tr["request_ms"],tr["received_ms"],tr["checked_ms"],tr["exchange_ms"]),
                         (T+1,T,T,T+1,T+4,T+5,T+2))
        b.record(self.db,batch,T+10)
        result=self.db.execute("""SELECT event,stamp,attempt,source,reason,cents,
              confirmed_ms,trade_ms,trade_seen_ms,request_ms,received_ms,checked_ms,exchange_ms
              FROM breadth_probe_timing""").fetchone()
        self.assertEqual(result[2:],(1,"rest","thin",0,T+1,T,T,T+1,T+4,T+5,T+2))

    def test_trace_does_not_override_zero_depth_or_ws_fallback(self):
        q = dict(request_ms=T+1, received_ms=T+4, checked_ms=T+5,
                 payload=dict(asset_id="1", market=C, timestamp=T+2, min_order_size=5,
                              asks=[]))
        batch=self.sample()
        seen=[]
        b.probe(batch, lambda *_: q, lambda *_: seen.append(1))
        self.assertEqual((batch[1][0]["cents"],batch[1][0]["probe_reason"]), (None,"empty"))
        self.assertEqual([x["source"] for x in batch[1][0]["probe_trace"]],["ws","rest","ws"])
        self.assertEqual(seen,[1,1])

    def test_trace_on_unavailable_keeps_last_rest_result(self):
        calls=[]
        def fail(*_):
            calls.append(1); raise OSError("offline")
        batch=self.sample()
        b.probe(batch, fetch=fail)
        self.assertEqual((batch[1][0]["cents"],batch[1][0]["probe_source"],batch[1][0]["probe_reason"]),
                         (None,"rest","unavailable"))
        self.assertEqual([x["reason"] for x in batch[1][0]["probe_trace"]],["unavailable"])

    def test_ws_diagnostics_distinguish_absent_invalid_and_valid_without_changing_quote(self):
        import json
        from pathlib import Path
        from tempfile import TemporaryDirectory
        with TemporaryDirectory() as tmp:
            path=Path(tmp)/"book.sqlite"
            db=sqlite3.connect(path)
            db.execute("CREATE TABLE books(token,condition,epoch,seq,body,updated_ms,exch_ms,valid,reason)")
            q=dict(epoch="epoch",seq=3,asset_id="1",market=C,timestamp=T+3,asks=[dict(price="0.8",size="5000")])
            db.execute("INSERT INTO books VALUES(?,?,?,?,?,?,?,?,?)",("1",C,"epoch",3,json.dumps(q),T+5,T+3,1,None))
            db.execute("INSERT INTO books VALUES(?,?,?,?,?,?,?,?,?)",("2",C,"epoch",4,json.dumps({**q,"asset_id":"2"}),T+5,T+4,0,"unsubscribed"))
            db.commit()
            r=dict(self.sample()[1][0],token="1",min_size=5)
            row=dict(r)
            seen=[]
            cents,source,reason=b.quote(row,T+1,lambda *_: q,lambda r,t:b.ws_snapshot(path,r,T+1),seen)
            self.assertEqual(source,"rest")
            self.assertEqual(seen[0].get("ws_state"),"present")
            self.assertEqual(seen[0].get("token"),"1")
            absent=dict(r,token="missing")
            _,_,absent_reason=b.quote(absent,T+1,lambda *_:q,lambda r,t:b.ws_snapshot(path,r,T+1),[])
            self.assertIsInstance(absent_reason,str)
            inv=dict(r,token="2")
            _,_,inv_reason=b.quote(inv,T+1,lambda *_:q,lambda r,t:b.ws_snapshot(path,r,T+1),[])
            self.assertIsInstance(inv_reason,str)
            db.close()

    def test_ws_diagnostics_persist_and_legacy_ws_callbacks_still_work(self):
        batch=self.sample()
        ws=lambda *_: None
        q=dict(request_ms=T+1,received_ms=T+4,checked_ms=T+5,payload=dict(asset_id="1",market=C,timestamp=T+2,min_order_size=5,asks=[dict(price="0.82",size="1")]))
        b.probe(batch,lambda *_:q,ws)
        self.assertEqual([x["reason"] for x in batch[1][0]["probe_trace"]],["no_snapshot","thin"])
        self.assertEqual(batch[1][0]["probe_reason"], "thin")
        b.record(self.db,batch,T+10)
        row=self.db.execute("SELECT token,ws_state FROM breadth_probe_timing").fetchone()
        self.assertEqual(row,("1",None))

    def test_timing_migration_keeps_old_rows_nullable_and_adds_token(self):
        self.db.execute("DROP TABLE breadth_probe_timing")
        self.db.execute("CREATE TABLE breadth_probe_timing(event TEXT NOT NULL,stamp INTEGER NOT NULL,attempt INTEGER NOT NULL,source TEXT NOT NULL,reason TEXT NOT NULL,cents INTEGER,confirmed_ms INTEGER,trade_ms INTEGER,trade_seen_ms INTEGER,request_ms INTEGER,received_ms INTEGER,checked_ms INTEGER,exchange_ms INTEGER,PRIMARY KEY(event,stamp,attempt))")
        self.db.execute("INSERT INTO breadth_probe_timing VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",("old",T,1,"rest","stale",None,T,T,T,T,T,T,T))
        b.init(self.db)
        cols=[r[1] for r in self.db.execute("PRAGMA table_info(breadth_probe_timing)")]
        self.assertIn("token",cols); self.assertIn("ws_state",cols)
        self.assertEqual(self.db.execute("select token,ws_state from breadth_probe_timing where event='old'").fetchone(),(None,None))
        q=dict(request_ms=T+1,received_ms=T+4,checked_ms=T+5,payload=dict(asset_id="1",market=C,timestamp=T+2,min_order_size=5,asks=[dict(price="0.82",size="1")]))
        batch=self.sample(); b.probe(batch,lambda *_:q); b.record(self.db,batch,T+10)
        self.assertEqual(self.db.execute("select token from breadth_probe_timing where event!='old'").fetchone()[0],"1")

    def test_ws_no_snapshot_trace_records_confirmation_time_for_later_age(self):
        batch=self.sample()
        q=dict(request_ms=T+1,received_ms=T+4,checked_ms=T+5,payload=dict(asset_id="1",market=C,timestamp=T+2,min_order_size=5,asks=[]))
        b.probe(batch,lambda *_:q,lambda *_:None)
        self.assertEqual(batch[1][0]["probe_trace"][0]["confirmed_ms"],T+1)

    def test_ws_rejected_trace_includes_confirmation_time_and_state(self):
        import json
        from pathlib import Path
        from tempfile import TemporaryDirectory
        with TemporaryDirectory() as tmp:
            path=Path(tmp)/"book.sqlite"
            db=sqlite3.connect(path)
            db.execute("CREATE TABLE books(token,condition,epoch,seq,body,updated_ms,exch_ms,valid,reason)")
            q=dict(epoch="epoch",seq=3,asset_id="1",market=C,timestamp=T-100,asks=[])
            db.execute("INSERT INTO books VALUES(?,?,?,?,?,?,?,?,?)",("1",C,"epoch",3,json.dumps(q),T+5,T-100,1,None))
            db.commit()
            r=dict(self.sample()[1][0],min_size=5); trace=[]
            b.quote(r,T+1,lambda *_:q,lambda r,t:b.ws_snapshot(path,r,t),trace)
            self.assertEqual(trace[0]["ws_state"],"rejected")
            self.assertEqual(trace[0]["confirmed_ms"],T+1)
            db.close()

    def test_breadth_seen_migration_and_token_observation(self):
        self.db.execute("DROP TABLE breadth_seen")
        self.db.execute("CREATE TABLE breadth_seen(wallet TEXT,event TEXT,segment TEXT,stamp INTEGER,PRIMARY KEY(wallet,event))")
        self.db.execute("INSERT INTO breadth_seen VALUES(?,?,?,?)",(W,"old","nba:spreads",T))
        b.init(self.db)
        cols=[r[1] for r in self.db.execute("PRAGMA table_info(breadth_seen)")]
        self.assertIn("token",cols)
        self.assertEqual(self.db.execute("select token from breadth_seen where event='old'").fetchone()[0],None)
        batch=self.sample()
        b.record(self.db,batch,T+1)
        self.assertEqual(self.db.execute("select token from breadth_seen where event=? and stamp=?",(batch[1][0]["event"],T+1)).fetchone()[0],batch[1][0]["token"])

    def test_independent_failure(self):
        with patch.object(v4_study.pregame_candidates,"public_page",return_value=([self.raw],T)), patch.object(b,"sample",side_effect=ValueError()):
            primary,extra,settled=v4_study.research_batch([])
            self.assertIsNotNone(primary)
            self.assertIsNone(extra)
            self.assertEqual(settled,[])
