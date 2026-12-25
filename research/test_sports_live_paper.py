import json
from decimal import Decimal
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

import sports_live_paper as paper


class ForwardPaperTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.db = sqlite3.connect(self.root / "paper.sqlite")
        self.addCleanup(self.db.close)
        self.cfg = dict(strict={}, shadow={"w": ["*"]}, cutoff_ms=1, training=[])
        self.enrolled = paper.init(self.db, self.cfg)
        self.row = dict(wallet="w", token="7", condition="c", price="0.5", size="50",
                        ts_ms=1000, seen_ms=1300, side="BUY", tx="x", raw=dict(event_slug="slug"))
        self.page: dict = dict(rows=[self.row], prior=[], seen_ms=1300, baseline=False, gap=False)
        self.m: dict = dict(conditionId="c", clobTokenIds=["7", "8"], outcomes=["Over", "Under"],
                      events=[dict(id=42, slug="slug")], closed=False, active=True, acceptingOrders=True,
                      tags=[dict(slug="soccer")], sportsMarketType="totals", feesEnabled=False,
                      gameStartTime="1970-01-01 00:10:00+00:00")
        self.b: dict = dict(token="7", condition="c", request_ms=2300, received_ms=2400,
                      payload=dict(asset_id="7", market="c", timestamp="2350", min_order_size="5",
                                   asks=[dict(price="0.5", size="10")]))

    def ingest(self):
        with self.db:
            paper.ingest(self.db, self.cfg, "w", self.page)

    def execute(self):
        self.ingest()
        with patch("books.now_ms", return_value=2300), patch("markets.fetch", return_value=([self.m], 2200)), \
                patch("books.fetch", return_value=self.b):
            paper.execute(self.db, self.cfg)

    def result(self):
        return json.loads(self.db.execute("SELECT body FROM orders").fetchone()[0])

    def test_persistent_order_and_settlement(self):
        self.execute()
        self.assertEqual(self.result()["status"], "pending")
        self.assertEqual(paper.account(self.db, "shadow"), (295, 5, 0))
        self.assertEqual(paper.account(self.db, "strict"), (300, 0, 0))
        self.assertEqual(paper.init(self.db, self.cfg), self.enrolled)
        self.ingest()
        self.assertEqual(self.db.execute("SELECT count(book) FROM orders").fetchone()[0], 1)
        self.m.update(closed=True, resolutionStatus="resolved", outcomePrices=["1", "0"])
        with patch("markets.fetch", return_value=([self.m], 700000)):
            paper.settle(self.db)
            paper.settle(self.db)
        self.assertEqual(self.result()["status"], "won")
        self.assertEqual(paper.account(self.db, "shadow"), (305, 0, 5))
        self.db.execute("INSERT INTO probe_marks(oid,point,due,state,mid) VALUES(1,'closing',500000,'ok','0.58')")
        matched = paper.matched_metrics(self.db, "shadow")
        self.assertEqual((matched["n"],matched["source_hold_roi"],matched["copy_roi"]), (1,1,1))
        self.assertEqual(matched["changes"]["closing"], {"n":1,"mean":0.08})
        self.assertIsNone(paper.matched_metrics(self.db, "candidate")["copy_roi"])
        with self.assertRaises(ValueError):
            paper.init(self.db, dict(self.cfg, training=["42"]))

    def test_loss_requires_confirmed_same_event(self):
        self.execute()
        self.m.update(closed=True, outcomePrices=["0", "1"])
        with patch("markets.fetch", return_value=([self.m], 700000)):
            paper.settle(self.db)
            self.assertEqual(self.result()["status"], "pending")
            self.m.update(resolutionStatus="resolved", events=[dict(id=43)])
            paper.settle(self.db)
            self.assertEqual(self.result()["status"], "pending")
            self.m["events"][0]["id"] = 42
            paper.settle(self.db)
            self.assertEqual(Decimal(self.result()["net_usd"]), -5)
            self.assertEqual(paper.account(self.db, "shadow"), (295, 0, -5))

    def test_baseline_never_replayed(self):
        with self.db:
            paper.ingest(self.db, self.cfg, "w", dict(self.page, baseline=True, prior=[self.row], rows=[]))
        self.ingest()
        self.assertEqual(self.db.execute("SELECT count(*) FROM orders").fetchone()[0], 0)

    def test_price_and_minimum(self):
        self.b["payload"]["min_order_size"] = "11"
        self.execute()
        self.assertEqual(self.result()["reason"], "below_minimum")
        self.assertEqual(paper.account(self.db, "shadow"), (300, 0, 0))

    def test_interrupted_order_is_not_retried(self):
        self.ingest()
        (self.root / "STOP").touch()
        paper.observe(self.db, self.root, self.cfg, once=True)
        self.assertEqual(self.result()["reason"], "interrupted")

    def test_same_batch_sell_veto(self):
        self.page["rows"].append(dict(self.row, side="SELL"))
        self.ingest()
        self.assertEqual(self.result()["reason"], "mixed_batch")

    def test_late_precedes_new_same_event(self):
        self.page["late"] = [dict(self.row, ts_ms=500)]
        self.ingest()
        funnel, recent = paper.stats(self.db)
        self.assertEqual((funnel["new_trades"], funnel["late"], funnel["attempts"]), (1,1,0))
        self.assertEqual([r["decision"] for r in recent], ["prior_activity", "late"])

    def test_rejected_wallet_does_not_block_next_wallet(self):
        self.page["rows"].append(dict(self.row, side="SELL"))
        self.ingest()
        for w in ("x", "y"):
            self.cfg["shadow"][w] = ["*"]
            other = dict(self.page, rows=[dict(self.row, wallet=w)])
            with self.db:
                paper.ingest(self.db, self.cfg, w, other)
        with patch("books.now_ms", return_value=2300), patch("markets.fetch", return_value=([self.m], 2200)), \
                patch("books.fetch", return_value=self.b):
            paper.execute(self.db, self.cfg)
        funnel, _ = paper.stats(self.db)
        self.assertEqual(funnel["filled"], 1)
        self.assertEqual(funnel["reason_counts"], {"mixed_batch":1, "duplicate_event":1})

    def test_realized_risk_caps(self):
        row = dict(wallet="w", segment="cs2:map", meta_ms=1000, status="pending", cost_usd="5")
        for i in range(3):
            self.db.execute("INSERT INTO orders(pool,status,body) VALUES(?,?,?)", ("shadow","pending",json.dumps(row)))
        self.assertEqual(paper.risk(self.db, "shadow", row), "wallet_limit")
        loss = dict(row, status="lost", resolved_ms=500, net_usd="-5")
        self.db.execute("UPDATE orders SET status='lost',body=?", (json.dumps(loss),))
        self.assertEqual(paper.risk(self.db, "shadow", row), "day_stop")

    def test_confidence_requires_prior_frozen_proof_and_half_depth(self):
        from sports_study import summarize
        samples = [dict(event=f"e{i}", price="0.50", payout="1", ts_ms=i) for i in range(200)]
        group = dict(profile=dict(candidate=True, reasons=[]), samples=samples)
        report = dict(wallet="w", segments={"soccer:totals":group}, reasons=[], complete=True,
                      coverage=1, observed_ms=500)
        s = summarize(report)
        self.assertTrue(s["approved"])
        self.assertFalse(summarize(dict(report, complete=False))["approved"])
        self.cfg["confidence"] = {"w":dict(segments=s["approved"], trials=s["trials"],
                                             observed_ms=500, published_ms=600)}
        self.execute()
        self.assertEqual(self.result()["reason"], "depth_stress")
        r = self.result()
        r["screen"]["published_ms"] = 1100
        self.assertEqual(paper.screen(r, "0.5"), "unqualified_history")
        r["screen"]["published_ms"] = 600
        self.assertEqual(paper.screen(r, "0.56"), "price_bucket")
        self.assertIsNone(paper.screen(r, "0.51"))

    def test_study_outage(self):
        (self.root / "research.json").write_text(json.dumps(dict(pool={"w":{}},updated_ms=1,eligible=1)))
        info, pool = paper.load_research(self.root)
        self.assertTrue(info["stale"])
        self.assertFalse(pool)

    def test_async_loop_to_order_and_snapshot(self):
        data = dict(self.page, rows=[dict(self.row, price="0.4"), dict(self.row, price="0.6")])
        with patch("sports_feed.fetch", return_value=({}, 1300)), patch("sports_feed.poll", return_value=data), \
                patch("markets.fetch", return_value=([self.m], 2200)), patch("books.fetch", return_value=self.b), \
                patch("books.now_ms", return_value=2300), patch("builtins.print"), \
                patch("shutil.disk_usage") as usage:
            usage.return_value.free = 30 * 1024**3
            paper.observe(self.db, self.root, self.cfg, once=True)
        state = json.loads((self.root / "status.json").read_text())
        self.assertEqual(state["funnel"]["new_trades"], 2)
        self.assertEqual(state["funnel"]["filled"], 1)
        self.assertEqual(Decimal(self.result()["price"]), Decimal("0.5"))
        self.assertIn("信号漏斗", (self.root / "index.html").read_text())

    def test_candidate_investment_and_pause_do_not_mutate_control(self):
        samples = [dict(ts_ms=i, event=f"e{i}", source_usd="2.50") for i in range(30)]
        evidence = dict(samples=samples, metrics={"n":30})
        self.cfg["candidate"] = {"w":dict(segments={"soccer:totals":evidence},
                                       observed_ms=500, published_ms=600)}
        self.execute()
        row = self.result()
        # Source bought 50 shares at 0.50; the paper stake is unrelated.
        self.assertEqual(row["source_multiple"], 10.0)
        self.assertEqual(paper.account(self.db, "candidate"), (295,5,0))
        self.assertEqual(paper.performance(self.db), [])
        self.m.update(closed=True, resolutionStatus="resolved", outcomePrices=["0", "1"])
        with patch("markets.fetch", return_value=([self.m], 700000)):
            paper.settle(self.db)
        review, = paper.performance(self.db)
        self.assertEqual((review["n"],review["roi"]), (1,-1.0))
        self.db.execute("INSERT INTO paused VALUES(?,?,?,?)", ("w","soccer:totals",700001,"test"))
        self.assertEqual(paper.candidate_gate(self.db, row), "forward_paused")
        self.assertTrue(paper.performance(self.db)[0]["paused"])
        self.assertEqual(paper.account(self.db,"shadow"), (295,0,-5))
