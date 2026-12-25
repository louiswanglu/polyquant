import json
import sqlite3
import tempfile
from pathlib import Path
import unittest
from unittest.mock import patch

from test_v4_model import report
from v4_model import train
import v4_paper as v
import v4_study as s
from v4_view import render


class PaperTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.enrolled = v.init(self.db)
        self.cfg = {"w":dict(observed_ms=2000,published_ms=2500,segments=train(report()))}
        self.data = dict(wallet="w",condition="c",token="7",side="BUY",price="0.5",size="20",
                         ts_ms=3000,seen_ms=3500,raw=dict(event_slug="s",title="<script>unsafe()"))
        self.roster = dict(control={},model=self.cfg,unfiltered=self.cfg)
        self.market = dict(events=[dict(id=42,slug="s")], conditionId="c", clobTokenIds=["7","8"],
                           tags=[dict(slug="soccer")],sportsMarketType="moneyline",active=True,
                           acceptingOrders=True,closed=False,outcomes=["A","B"],feesEnabled=False,
                           gameStartTime="1970-01-01 00:10:00+00:00")
        self.book = dict(request_ms=4500,received_ms=4600,condition="c",token="7",
                         payload=dict(timestamp="4550",min_order_size="5",market="c",asset_id="7",
                                      asks=[dict(price="0.50",size="50")]))

    def execute(self):
        page = dict(rows=[self.data],prior=[],late=[],gap=False,baseline=False,seen_ms=3500)
        with self.db:
            v.paper.ingest(self.db,self.roster,"w",page,pools=v.POOLS)
        with patch("books.now_ms",return_value=4500), patch("markets.fetch",return_value=([self.market],4000)), \
                patch("books.fetch",return_value=self.book) as fetch:
            v.execute(self.db)
            fetch.assert_called_once()
        return {pool:json.loads(body) for pool,body in self.db.execute("SELECT pool,body FROM orders")}

    def test_same_quote_and_settlement(self):
        rows = self.execute()
        self.assertEqual(rows["model"]["status"], "pending")
        self.assertEqual(rows["model"]["fill_ms"],rows["unfiltered"]["fill_ms"])
        self.assertEqual(float(rows["model"]["depth_usd"]),25)
        self.market.update(closed=True, resolutionStatus="resolved", outcomePrices=["1","0"])
        with patch("markets.fetch",return_value=([self.market],650000)):
            v.paper.settle(self.db)
        info=dict(frame=1,reverse=1,total=1,analyzed=1,approved=1,identity={},vetoes={})
        state=v.snapshot(self.db,self.roster,info,self.enrolled)
        self.assertEqual(state["model_vs_unfiltered"]["same_source_settled"],1)
        self.assertEqual(state["groups"]["model"]["roi"],1)
        self.assertEqual(state["groups"]["unfiltered"]["roi"],1)
        self.assertNotIn("<script>unsafe",render(state))
        self.assertNotIn("segments",json.dumps(state))

    def test_only_score_rejected(self):
        self.data["price"]="0.7"
        self.book["payload"]["asks"][0]["price"]="0.7"
        rows=self.execute()
        self.assertEqual(rows["model"]["reason"],"score_veto")
        self.assertNotIn("fill_ms", rows["model"])
        self.assertEqual(rows["unfiltered"]["status"],"pending")
        self.assertEqual(v.paper.account(self.db,"model")[0],300)

    def test_future_membership_blocks_both(self):
        self.cfg["w"]["published_ms"]=3000
        self.assertTrue(all(r["reason"]=="outside_cohort" for r in self.execute().values()))

    def test_control_partition_and_quarantine(self):
        s.init(self.db)
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            sample=dict(events=4,buys=5,days=2,sells=0)
            data=dict(finished_ms=100,cutoff_ms=10,events=4,wallets={k:sample for k in ("a0","a5","b1")})
            s.register(self.db,data,[("a0",True)])
            self.assertEqual(self.db.execute("SELECT wallet FROM lane").fetchall(),[("a5",)])
            (root/"blocked.json").write_text(json.dumps({"a0":v.now_ms()+999999}))
            selected=s.publish(self.db,root,data)
            self.assertEqual(list(selected["control"]),["b1"])
            self.assertFalse(selected["model"])
