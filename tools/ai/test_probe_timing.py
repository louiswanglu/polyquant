"""Synthetic probe timing summaries; no order decisions are changed."""
import sqlite3
import unittest

import probe_timing as p


T = 1800000000000


class Timing(unittest.TestCase):
    def setUp(self):
        self.db=sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.db.executescript("""
            CREATE TABLE breadth_probe_timing(
              event TEXT,stamp INTEGER,attempt INTEGER,source TEXT,reason TEXT,cents INTEGER,
              confirmed_ms INTEGER,trade_ms INTEGER,trade_seen_ms INTEGER,
              request_ms INTEGER,received_ms INTEGER,checked_ms INTEGER,exchange_ms INTEGER);
        """)
    def add(self,event,reason,confirmed,request,received,checked,exchange,cents=None,source="rest"):
        self.db.execute("INSERT INTO breadth_probe_timing VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (event,T,1,source,reason,cents,confirmed,None if confirmed is None else confirmed-100,None if confirmed is None else confirmed-100,
             request,received,checked,exchange))

    def test_missing_table_is_unknown_not_zero(self):
        self.db.execute("DROP TABLE breadth_probe_timing")
        self.assertIsNone(p.summary(self.db,T,T+1))

    def test_causal_splits_and_quantiles(self):
        # Checked after request, quote already older than 1.5s at request.
        self.add("a","stale",T+50,T+1600,T+1650,T+1700,T+60)
        # It was fresh at request but ages during RPC.
        self.add("b","stale",T+50,T+60,T+1700,T+1800,T+100)
        # Quote timestamp predates confirmation.
        self.add("c","before_confirmation",T+100,T+110,T+120,T+130,T-20)
        # Missing deadline measurements are not zero.
        self.add("d","stale",T+50,None,None,None,T-2000,source="ws")
        r=p.summary(self.db,T,T+1)
        self.assertEqual((r["rows"],r["reasons"]["stale"],r["reasons"]["before_confirmation"]),(4,3,1))
        self.assertEqual(r["stale"]["already_old_at_request"],1)
        self.assertEqual(r["stale"]["aged_during_request"],1)
        self.assertEqual(r["stale"]["missing_timing"],1)
        self.assertEqual(r["stale"]["inconsistent"],0)
        self.assertEqual(r["before_confirmation"]["confirmed_after_exchange"],1)
        self.assertEqual(r["before_confirmation"]["quote_age_at_confirmation_ms"]["n"],1)
        self.assertEqual(r["before_confirmation"]["quote_age_at_confirmation_ms"]["p50"],120)
        self.assertEqual(r["stale"]["age_at_request_ms"]["n"],2)
        self.assertEqual(r["stale"]["age_at_request_ms"]["p50"],-40)

    def test_before_confirmation_masked_by_stale_is_separate(self):
        self.add("masked","stale",T+5000,T+5100,T+5200,T+5300,T)
        self.add("aged","stale",T+50,T+60,T+1700,T+1800,T+100)
        r=p.summary(self.db,T,T+1)
        self.assertEqual(r["stale"]["before_confirmation_masked_by_stale"],1)
        self.assertEqual(r["stale"]["already_old_at_request"],0)
        self.assertEqual(r["stale"]["aged_during_request"],1)
        self.assertEqual(r["stale"]["age_at_request_ms"]["n"],1)
        self.assertEqual(r["stale"]["age_at_request_ms"]["p50"],-40)
        self.assertEqual(r["before_confirmation"]["confirmed_after_exchange"],0)

    def test_missing_timing_other_reasons_are_reported_not_dropped(self):
        self.add("x","ok",T+50,None,None,None,None)
        self.add("y","stale",T+50,None,None,None,T-2000)
        self.add("z","before_confirmation",T+50,None,None,None,None)
        r=p.summary(self.db,T,T+1)
        self.assertEqual(r["coverage"],dict(complete_timing=0,missing_timing=3,invalid_clock=0))
        self.assertEqual(r["missing_timing_by_reason"],{"ok":1,"stale":1,"before_confirmation":1})
        self.assertEqual(r["stale"]["missing_timing"],1)

    def test_ws_no_snapshot_is_known_reason_not_missing_quote_timing(self):
        self.add("a","no_snapshot",None,None,None,None,None,source="ws")
        self.add("a","no_snapshot",None,None,None,None,None,source="rest")
        r=p.summary(self.db,T,T+1)
        self.assertEqual(r["reasons"]["no_snapshot"],2)
        self.assertEqual(r["missing_timing_by_reason"],{})
        self.assertEqual(r["coverage"],dict(complete_timing=0,missing_timing=0,invalid_clock=0))
        self.assertEqual(r["sources"],{"ws":1,"rest":1})

    def test_stale_classification_reconciles_with_total(self):
        self.add("old","stale",T+50,T+1600,T+1650,T+1700,T+60)
        self.add("aged","stale",T+50,T+60,T+1700,T+1800,T+100)
        self.add("mask","stale",T+5000,T+5100,T+5200,T+5300,T)
        self.add("missing","stale",T+50,None,None,None,T-2000)
        self.add("clock","stale",T+50,T+70,T+60,T+80,T+100)
        r=p.summary(self.db,T,T+1)
        s=r["stale"]
        self.assertEqual(sum(s[k] for k in ("already_old_at_request","aged_during_request",
                         "before_confirmation_masked_by_stale","missing_timing","inconsistent")),
                         r["reasons"]["stale"])
        self.assertEqual(r["coverage"],dict(complete_timing=4,missing_timing=1,invalid_clock=1))

    def test_clock_violation_not_classified_as_stale_cause(self):
        self.add("bad","stale",T+50,T+70,T+60,T+80,T+100)
        r=p.summary(self.db,T,T+1)
        self.assertEqual(r["stale"]["inconsistent"],1)
        self.assertEqual(r["stale"]["already_old_at_request"],0)
        self.assertEqual(r["stale"]["aged_during_request"],0)

    def test_source_attempts_kept_and_unknown_reason_sanitized(self):
        self.add("a","stale",T+50,T+60,T+1700,T+1800,T+100,source="ws")
        self.add("a","PRIVATE",T+50,T+60,T+1700,T+1800,T+100,source="rest")
        self.db.execute("UPDATE breadth_probe_timing SET attempt=2 WHERE reason='PRIVATE'")
        r=p.summary(self.db,T,T+1)
        self.assertEqual(r["reasons"]["other"],1)
        self.assertNotIn("PRIVATE",str(r))
        self.assertEqual(r["sources"],{"rest":1,"ws":1})
        self.assertEqual(r["out_of_window"],0)
        self.assertEqual(p.summary(self.db,T+1,T+2)["rows"],0)

    def test_ws_states_and_token_coverage_from_diagnostic_columns(self):
        self.db.executescript("""ALTER TABLE breadth_probe_timing ADD COLUMN token TEXT;
            ALTER TABLE breadth_probe_timing ADD COLUMN ws_state TEXT;
            ALTER TABLE breadth_probe_timing ADD COLUMN ws_reason TEXT;
            ALTER TABLE breadth_probe_timing ADD COLUMN ws_exchange_ms INTEGER;
            ALTER TABLE breadth_probe_timing ADD COLUMN ws_updated_ms INTEGER;""")
        for event,state,reason in (("a","absent","no_snapshot"),("b","invalid","no_snapshot"),("c","present","no_snapshot")):
            self.db.execute("INSERT INTO breadth_probe_timing(event,stamp,attempt,source,reason,token,ws_state) VALUES(?,?,?,?,?,?,?)",(event,T,1,"ws",reason,"tok-"+event,state))
        r=p.summary(self.db,T,T+1)
        self.assertEqual(r["ws_states"],{"absent":1,"invalid":1,"present":1})
        self.assertEqual(r["ws_tokens"],3)
        self.assertEqual(r["rows"],3)
        self.assertEqual(r["sources"],{"ws":3})
        self.assertEqual(r["reasons"]["no_snapshot"],3)

    def test_legacy_timing_schema_has_unknown_ws_states(self):
        r=p.summary(self.db,T,T+1)
        self.assertIsNone(r["ws_states"])
        self.assertEqual(r["ws_tokens"],0)
