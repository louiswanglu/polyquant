"""只用合成账本；快照来自同一复算器，不证明 Rust/Python 一致。"""
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

import evidence
from evidence import acceptance as a


NOW = 1_800_000_000_000
START = NOW - 3 * a.MONTH
CAP = 100_000 * a.UNIT


class EvidenceTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "PRIVATE?#.v7db"
        self.status = self.path.with_suffix(".status.json")
        with closing(sqlite3.connect(self.path)) as db:
            db.executescript("""
                CREATE TABLE lab_epoch(id,at); CREATE TABLE account(capital,enrolled);
                CREATE TABLE lab_pulses(slot INTEGER PRIMARY KEY);
                CREATE TABLE samples(at,resolved,cost,shares,won,audit,reason);
            """)
            db.execute("INSERT INTO lab_epoch VALUES(1,?)", (START,))
            db.execute("INSERT INTO account VALUES(?,?)", (CAP, START))
            db.execute("INSERT INTO samples VALUES(?,NULL,0,0,NULL,'PRIVATE','cold_start')", (START,))
            db.executemany("INSERT INTO samples VALUES(?,?,1,2,1,'PRIVATE','paper')",
                           [(NOW - 1, NOW), (NOW, NOW + 1)])
            db.commit()
            self.snapshot: dict = dict(asof_ms=NOW, paper_only=True, engine=dict(heartbeat_ms=NOW),
                                 enrolled_ms=START, capital_usd=100_000, recent=["PRIVATE"],
                                 targets=[a.stage(db, NOW, START, CAP, *s) for s in a.STAGES])
        self.snapshot["targets"][0]["failed"] = ["PRIVATE"]
        self.save()

    def save(self):
        self.status.write_text(json.dumps(self.snapshot), encoding="utf-8")

    def diagnose(self):
        with patch.object(evidence.time, "time", return_value=NOW / 1000):
            return evidence.diagnose(str(self.path))

    def test_read_only_transaction_and_cutoff(self):
        original = a.audit

        def check(db, snapshot, clock):
            self.assertTrue(db.in_transaction)
            with self.assertRaises(sqlite3.OperationalError):
                db.execute("DELETE FROM samples")
            return original(db, snapshot, clock)

        with patch.object(a, "audit", side_effect=check) as audit:
            report = self.diagnose()
            audit.assert_called_once()
        self.assertTrue(report["ok"])
        self.assertFalse(report["live_authorized"])
        self.assertNotIn("PRIVATE", json.dumps(report))
        first, second = report["targets"]
        self.assertNotIn("time", first["failed"])
        self.assertIn("time", second["failed"])
        for stage, minimum in zip((first, second), (500, 2000)):
            self.assertFalse(stage["qualified"])
            self.assertIsNone(stage["roi"])
            self.assertEqual(stage["missing_samples"], minimum)
            self.assertEqual(len(stage["failed"]), len(stage["explanations"]))
            self.assertEqual(stage["funnel"], dict(start_ms=START, observations=2, paper=1, settled=0))

    def test_qualified_is_not_live_authorization(self):
        fill = dict(cost_u=400 * a.UNIT, shares_u=500 * a.UNIT)
        raw = json.dumps(dict(fill=fill, budget_u=500 * a.UNIT, lower_u=900_000_000,
                              seen_ms=100, wallet="PRIVATE"))
        with closing(sqlite3.connect(self.path)) as db:
            db.executemany("INSERT INTO lab_pulses VALUES(?)",
                           ((i,) for i in range(START // a.SLOT, NOW // a.SLOT)))
            db.executemany("INSERT INTO samples VALUES(?,?,?,?,1,?,'paper')",
                           ((t, t + 1, fill["cost_u"], fill["shares_u"], raw)
                            for month in range(3)
                            for t in range(START + month * a.MONTH, START + month * a.MONTH + 200)))
            db.commit()
            self.snapshot["targets"] = [a.stage(db, NOW, START, CAP, *s) for s in a.STAGES]
        self.save()
        report = self.diagnose()
        self.assertTrue(report["targets"][0]["qualified"])
        self.assertFalse(report["targets"][1]["qualified"])
        self.assertFalse(report["live_authorized"])
        self.assertNotIn("PRIVATE", json.dumps(report))

    def test_brief_preserves_gates_and_isolates_channels(self):
        self.snapshot.update(largest_settled_cohort=0, min_cohort=100)
        self.snapshot["skips_all"] = {"segment_not_target": 45, "PRIVATE": 3, "late_source": 4}
        self.save()
        with closing(sqlite3.connect(self.path)) as db:
            db.executescript("CREATE TABLE lab_quotes(origin,at,resolved,won DEFAULT 1);")
            db.executemany("INSERT INTO lab_quotes(origin,at,resolved) VALUES(?,?,?)", [
                ("outside", START, NOW), ("outside", NOW, None),
                ("remapped", START, NOW-1), ("outside", START-1, NOW-2)])
            db.execute("INSERT INTO samples VALUES(?,NULL,0,0,NULL,?,?)", (NOW-1, "PRIVATE", "PRIVATE"))
            db.commit()
        full = self.diagnose()
        small = evidence.brief(full)
        self.assertNotIn("PRIVATE", json.dumps(small))
        self.assertEqual(small["snapshot_skips_all"], {"segment_not_target":45, "late_source":4, "other":3})
        self.assertEqual(small["asof_ms"], NOW)
        self.assertEqual(small["snapshot_cohort_180d"], dict(largest_settled=0, minimum=100))
        self.assertFalse(small["live_authorized"])
        for a1, a2 in zip(full["targets"], small["targets"], strict=True):
            for field in ("funnel", "qualified", "failed", "missing_samples", "coverage"):
                self.assertEqual(a1[field], a2[field])
            self.assertEqual(a2["no_entry"], {"cold_start":1, "other":1})
            self.assertEqual(a2["outside_shadow"], {"quotes":1, "settled":0})
            self.assertEqual(a2["funnel"]["paper"], 1)
        self.assertLess(len(json.dumps(small, ensure_ascii=False)), len(json.dumps(full, ensure_ascii=False)))

    def test_missing_is_not_zero_and_failure_stays_closed(self):
        small = evidence.brief(self.diagnose())
        self.assertIsNone(small["snapshot_skips_all"])
        self.assertIsNone(small["snapshot_cohort_180d"])
        self.assertIsNone(small["targets"][0]["outside_shadow"])
        for bad in (False, -1, "PRIVATE"):
            self.snapshot["skips_all"] = {"late_source": bad}
            self.save()
            self.assertEqual(evidence.brief(self.diagnose()),
                             dict(ok=False, live_authorized=False, error="evidence_unavailable"))

    def test_reject_inconsistent_open_position(self):
        with closing(sqlite3.connect(self.path)) as db:
            db.execute("UPDATE samples SET reason='cold_start' WHERE cost>0")
            db.commit()
        self.assertFalse(self.diagnose()["ok"])

    def supply(self):
        with patch.object(evidence.time, "time", return_value=NOW / 1000):
            return evidence.diagnose(str(self.path), supply=True)

    def prepare_supply(self):
        self.snapshot.update(largest_settled_cohort=0, min_cohort=100)
        self.snapshot["engine"].update(version="v7-paper-8", wallets=3)
        self.save()
        with closing(sqlite3.connect(self.path)) as db:
            db.executescript("""DELETE FROM samples;
                ALTER TABLE samples ADD COLUMN wallet; ALTER TABLE samples ADD COLUMN segment;
                ALTER TABLE samples ADD COLUMN band; ALTER TABLE samples ADD COLUMN event;
                ALTER TABLE samples ADD COLUMN token TEXT DEFAULT 't';
                CREATE TABLE intent_buys(token,wallet,tx,idx,seen);
                CREATE TABLE lab_quotes(event,origin,at,resolved,won);""")

    def test_supply_distinct_units_and_cutoffs(self):
        self.prepare_supply()
        with closing(sqlite3.connect(self.path)) as db:
            db.executemany("INSERT INTO intent_buys VALUES(?,?,?,?,?)", [
                ("t","private","tx",i,NOW-400) for i in (-1,0,1)] + [
                ("t","w2","tx2",0,NOW), ("u","w3","tx3",0,NOW-a.DAY-1)])
            db.executemany("INSERT INTO samples VALUES(?,?,0,0,?,?,'cold_start',?,?,?,?,'t')", [
                (stamp, resolved, 1 if resolved else None, json.dumps(dict(n=0,tx="TX" if i==1 else "other")),
                 "PRIVATE", "segment", band, str(i))
                for i,(stamp, resolved, band) in enumerate([
                    (START-1,START,0), (NOW-300,NOW,0), (NOW-200,None,0),
                    (NOW-100,None,1), (NOW,None,0), (NOW-180*a.DAY-1,None,0)])])
            db.executemany("INSERT INTO lab_quotes VALUES(?,?,?,NULL,NULL)", [
                ("1","outside",NOW-5), ("X","outside",NOW-4), ("Y","remapped",NOW-1)])
            db.commit()
        out = self.supply()
        self.assertNotIn("PRIVATE", json.dumps(out))
        data = out["supply"]
        self.assertEqual(data["recent"]["intent"], dict(keys=1, wallets=1, tokens=1, top_wallet_keys=1,
                         tied_leaders=1, matched_events=1, matched_from_leaders=1))
        self.assertEqual(data["recent"]["main_events"], 3)
        self.assertEqual(data["recent"]["outside_only"], 1)
        self.assertEqual(data["recent"]["frozen_max_n"], 0)
        groups = data["rolling_180d"]
        self.assertEqual((groups["groups"],groups["events"],groups["settled"]), (2,4,1))
        self.assertEqual((groups["max_settled"], groups["max_events"]), (1,3))
        self.assertEqual(groups["min_new_even_if_pending_settle"], 97)
        self.assertEqual(groups["max_events_without_band"], 4)
        self.assertEqual(groups["max_events_without_wallet"], 3)
        self.assertEqual(evidence.brief(out)["supply"], data)

    def test_supply_leader_ties_and_frozen_conflict(self):
        self.prepare_supply()
        with closing(sqlite3.connect(self.path)) as db:
            db.executemany("INSERT INTO intent_buys VALUES(?,?,?,0,?)",
                           [("t", w, tx, NOW-5) for w, tx in
                            [("a","x"),("a","y"),("b","x"),("b","z"),("c","z")]])
            db.executemany("INSERT INTO samples VALUES(?,NULL,0,0,NULL,?,'cold_start',?,'s',0,?,'t')",
                           [(NOW-1, json.dumps(dict(n=0, tx=tx)), w, w)
                            for w, tx in [("a","y"),("c","z"),("d","x")]])
            db.commit()
            stats = self.supply()["supply"]["recent"]["intent"]
            self.assertEqual(stats, dict(keys=5, wallets=3, tokens=1, top_wallet_keys=2,
                                         tied_leaders=2, matched_events=2, matched_from_leaders=1))
            db.execute("UPDATE samples SET audit=?", (json.dumps(dict(n=100)),))
            db.commit()
        self.assertFalse(self.supply()["ok"])

    def test_supply_late_intent_cannot_match(self):
        self.prepare_supply()
        with closing(sqlite3.connect(self.path)) as db:
            db.execute("INSERT INTO intent_buys VALUES('t','w','x',0,?)", (NOW-1,))
            db.execute("INSERT INTO samples VALUES(?,NULL,0,0,NULL,?,'cold_start','w','s',0,'ev','t')",
                       (NOW-2, json.dumps(dict(n=0,tx="x"))))
            db.commit()
        self.assertEqual(self.supply()["supply"]["recent"]["intent"]["matched_events"], 0)

    def test_supply_threshold_and_decision_time(self):
        self.prepare_supply()
        with closing(sqlite3.connect(self.path)) as db:
            db.executemany("INSERT INTO samples VALUES(?,?,0,0,1,?,'cold_start','w','s',0,?,'t')",
                           [(NOW-1000, NOW-1, json.dumps(dict(n=0)), str(i)) for i in range(100)])
            db.commit()
        self.snapshot["largest_settled_cohort"] = 100
        self.save()
        data = self.supply()["supply"]
        self.assertEqual(data["rolling_180d"]["groups_at_100"], 1)
        self.assertEqual(data["rolling_180d"]["min_new_even_if_pending_settle"], 0)
        self.assertEqual(data["recent"]["frozen_max_n"], 0)

    def test_supply_empty_and_mismatch(self):
        self.prepare_supply()
        data = self.supply()["supply"]
        self.assertIsNone(data["recent"]["frozen_max_n"])
        self.assertEqual(data["rolling_180d"]["groups"], 0)
        self.assertEqual(data["rolling_180d"]["min_new_even_if_pending_settle"], 100)
        self.snapshot["min_cohort"] = 1
        self.save()
        self.assertFalse(self.supply()["ok"])

    def test_reject_unverifiable_evidence(self):
        self.snapshot.update(largest_settled_cohort=0, min_cohort=100)
        failure = dict(ok=False, live_authorized=False, error="evidence_unavailable")
        self.status.write_text('{"paper_only":false,' + json.dumps(self.snapshot)[1:], encoding="utf-8")
        self.assertEqual(self.diagnose(), failure)
        for obj, key, bad in [(self.snapshot, "paper_only", False),
                              (self.snapshot, "largest_settled_cohort", False),
                              (self.snapshot["targets"][0], "settled", False),
                              (self.snapshot, "asof_ms", NOW + 1),
                              (self.snapshot["engine"], "heartbeat_ms", NOW - 20_001),
                              (self.snapshot, "capital_usd", 1),
                              (self.snapshot["targets"][1], "qualified", True),
                              (self.snapshot["targets"][0], "qualified", 0)]:
            with self.subTest(key=key):
                with patch.dict(obj, {key: bad}):
                    self.save()
                    self.assertEqual(self.diagnose(), failure)
        self.status.write_text("PRIVATE", encoding="utf-8")
        self.assertEqual(self.diagnose(), failure)
        self.save()
        self.path.unlink()
        self.assertEqual(self.diagnose(), failure)
        self.assertFalse(self.path.exists())
