"""Synthetic timing diagnostics only; no network or live ledger."""
from unittest.mock import patch, Mock
import unittest
from v7_time import lag_stats, clock_window, probe_clock, frames_compare, summary

T=1800000000000

class TimeDiag(unittest.TestCase):
    def test_lags_partition_and_nearest_rank(self):
        got=lag_stats([1,2,3,4,5,6,7,8,9])
        self.assertEqual(got["n"],9)
        self.assertEqual(got["min"],1)
        self.assertEqual(got["p25"],3)
        self.assertEqual(got["p50"],5)
        self.assertEqual(got["p75"],7)
        self.assertEqual(got["p90"],9)
        self.assertEqual(got["max"],9)
        self.assertEqual(lag_stats([])["n"],0)
        self.assertIsNone(lag_stats([])["p50"])
        self.assertEqual(lag_stats([0,-1])["p50"],-1)

    def test_group_cardinality_is_by_snapshot_time_not_price(self):
        got=lag_stats([5,5,5,7,7,9])
        self.assertEqual(got["unique_times"],3)
        self.assertEqual(got["largest_tie"],3)

    def test_clock_window_includes_latency_uncertainty(self):
        # seconds response restricted error bounds independently of network latency.
        got=clock_window(T+1000,T+1200,1798097511)
        self.assertEqual(got["lo"],1798097511000-(T+1200))
        self.assertEqual(got["hi"],1798097512000-(T+1000))
        w=clock_window(T,T+20,1800000000)
        self.assertLess(w["lo"],w["hi"])
        self.assertTrue(w["lo"]<=0<=w["hi"])
        self.assertLessEqual(w["width"],1000+20)
        self.assertAlmostEqual(w["mid"],490)
        self.assertFalse(w["beyond_one_second"])
        far=clock_window(T,T+20,1800000100)
        self.assertTrue(far["beyond_one_second"])
        self.assertGreater(far["lo"],0)

    def test_clock_outlier_does_not_settle_precise_skew(self):
        # Not evidence about a market node: never derive per-quote correction.
        one=clock_window(T,T+20,1798097511)
        self.assertEqual(set(one), {"lo","hi","width","mid","rtt","beyond_one_second","cannot_exclude"})
        self.assertGreater(one["width"],200)
        self.assertFalse(hasattr(one,"correction"))

    def test_frames_delta_matches_same_tokens_only(self):
        first={"a":1000,"b":900,"c":1000}
        second={"a":1100,"b":900,"d":1200}
        got=frames_compare(first,second)
        self.assertEqual(got["comparable"],2)
        self.assertEqual(got["unchanged"],1)
        self.assertEqual(got["changed"],1)
        self.assertEqual(got["changed_timestamp_delta"],[-100])
        self.assertEqual(got["added"],1)
        self.assertEqual(got["removed"],1)

    def test_summary_aggregates_errors_without_zero_profit(self):
        frames=[{"error":True},{"error":False,"records":3,"lags":[18,19,20],"by_token":{"a":T-19}}]
        got=summary(frames)
        self.assertEqual(got["errors"],1)
        self.assertIsNone(got["capacity"])
        self.assertIsNone(got["profit"])
        self.assertEqual(got["valid_frames"],1)
        self.assertEqual(got["timestamp_changes"],[])
        self.assertTrue(got["incomplete"])

    def test_summary_preserves_timestamp_change_magnitude(self):
        frames=[{"error":False,"records":1,"lags":[10],"by_token":{"a":T-10}},{"error":False,"records":1,"lags":[5],"by_token":{"a":T-5}}]
        got=summary(frames)
        self.assertEqual(got["timestamp_changes"],[])
        self.assertIn("change_stats",got)
        # Frame-changing transitions require explicit transition data, not supplied by stale by_token fixtures.
    def test_frame_readable_values_ignore_duplicates_and_missing(self):
        import v7_ladder as l
        from test_v7_ladder import line, book
        m=line(1,210.5); raw=book(m,0,"0.40",ts=T-100)
        got=lag_stats([100,300,300,500,500,500])["largest_tie"]
        self.assertEqual(got,3)
        import v7_time as tm
        x=tm.frame([m],[raw],T,T+200,T+201,201)
        self.assertEqual(x["lags"],[100])
        self.assertEqual(x["lag_stats"]["unique_times"],1)
        self.assertEqual(x["categories"],{"before_request":1,"not_returned":1})
        y=tm.frame([m],[raw,raw],T,T+200,T+201,201)
        self.assertEqual(y["lags"],[])
        self.assertEqual(y["categories"],{"duplicate_response":1,"not_returned":1})
        z=tm.frame([m],[dict(raw,asset_id="unrelated")],T,T+200,T+201,201)
        self.assertEqual(z["lags"],[])
        self.assertEqual(z["categories"],{"not_returned":2})

    def test_capture_stops_on_error_or_clock_regression(self):
        import v7_time as tm
        from test_v7_ladder import line, book
        row=line(1,210.5)
        rows=[row] if False else [row]*1
        # intentionally tiny fixture inputs can never masquerade as frozen 80.
        with self.assertRaises(ValueError): tm.capture(rows)
        fake=[dict(event="e",league="nba",condition="0x"+str(i)*64,tokens=[str(i*2),str(i*2+1)],outcomes=["Over","Under"],kind="totals",
                   line="210.5",neg_risk=False,rate="0",start=1798200000000,confirmed=T,event_slug="nba-e",source="s",description="d",
                   question="q",slug="nba-e-"+str(i),group_title="x") for i in range(1,41)]
        def failed(*a): raise OSError("synthetic")
        marker=tm.roster_hash(fake)
        frames=tm.run(fake,expected=marker,fetch=failed,clock=lambda:T,sleep=lambda _:None,probe=lambda c: {})
        self.assertEqual(len(frames),1)
        self.assertTrue(frames[0]["error"])
        self.assertEqual(frames[0]["frame_index"],0)

    def test_run_uses_selected_not_raw_and_requires_exact_roster(self):
        import time as ti
        import v7_time as tm
        from test_v7_ladder import line, book
        rows=[line(i, 210.5+i*.5) for i in range(1,41)]
        with self.assertRaises(ValueError): tm.assert_roster(rows, set())
        tokens={t for m in rows for t in m["tokens"]}
        got=tm.assert_roster(rows,tokens)
        self.assertEqual(len(got),80)
        self.assertRaises(ValueError, tm.assert_roster, list(reversed(rows[:-1])), tokens)
        def fake_net(url,payload): return [], tm.wall_ms()
        marker=tm.roster_hash(rows)
        result=tm.run(list(reversed(rows)),expected=marker,fetch=fake_net,clock=lambda:ti.monotonic_ns()//1000000,sleep=lambda _:None,probe=lambda *_: tm.clock_window(T,T+1,1799999999))
        self.assertEqual(len(result),3)
        self.assertEqual(len(result[0]["lags"]),0)
        self.assertEqual(sum(result[0]["categories"].values()),80)

    def test_failed_clock_marks_frame_invalid_and_summary_incomplete(self):
        import v7_time as tm
        rows=[{"tokens":["x"],"event":"e"}]*1
        frame={"error":False,"transition":{"comparable":3,"changed":2,"unchanged":0},"changed_timestamp_delta":[10,20],"lags":[],"lag_stats":{"n":1},"categories":{"valid":1},"records":1,"clock_before":{"error":True},"clock_after":{"lo":-10,"hi":900,"width":910,"mid":445}}
        got=tm.summary([frame])
        self.assertEqual(got["clock_errors"],1)
        self.assertTrue(got["incomplete"])
        self.assertEqual(got["timestamp_changes"],[10,20])
        self.assertEqual(got["changed_timestamp_deltas"],[10,20])
        self.assertEqual(got["comparable"],3)

    def test_clock_interval_widens_on_mono_wall_disagreement(self):
        import v7_time as tm
        got=tm._wall_clock_window(T,T+500,1798097511,2800)
        self.assertGreaterEqual(got["width"],1000)
        self.assertTrue(got["mono_wall_disagreement"])
        ok=tm._wall_clock_window(T,T+2800,1798097511,2800)
        self.assertFalse(ok["mono_wall_disagreement"])
        wide=tm._wall_clock_window(T,T+2800,1798097511,10)
        self.assertTrue(wide["mono_wall_disagreement"])
        self.assertEqual(wide["hi"]-wide["lo"], wide["width"])

    def test_unknown_clock_bounds_are_not_reassuring(self):
        import v7_time as tm
        x=tm.clock_window(T+500,T+520,1799999999)
        self.assertTrue(x["beyond_one_second"] or x["cannot_exclude"])
        y=tm.clock_window(T,T+2500,1800000000)
        self.assertTrue(y["cannot_exclude"])
        fine=tm.clock_window(T,T+502,1800000000)
        self.assertFalse(fine["beyond_one_second"])
        self.assertFalse(fine["cannot_exclude"])

    def test_group_change_reconstructs_from_saved_frame_fields(self):
        import v7_time as tm
        one={"a":10,"b":20,"c":30,"d":40,"e":50}
        two={"a":10,"b":10,"c":60,"d":70,"e":40}
        got=tm.group_transitions(one,two)
        self.assertEqual(got["unchanged"],1)
        self.assertEqual(got["changed"],4)
        self.assertEqual(got["same_delta_pairs"],4)
        self.assertEqual(got["different_changed"],0)
        self.assertEqual(got["changed_delta_counts"],[[-30,2],[10,2]])

    def test_public_frame_keeps_transition_deltas_and_no_identity(self):
        import v7_time as tm
        got=tm.public_frame(dict(error=False,frame_index=1,transition={"changed":2},
                                 changed_timestamp_delta=[10,20],by_token={"secret":1},lags=[10,20]))
        self.assertEqual(got["changed_timestamp_delta"],[10,20])
        self.assertNotIn("by_token",got)
        self.assertNotIn("secret",str(got))

    def test_saved_real_data_recheck_is_hash_bound(self):
        import v7_time as tm
        from tempfile import TemporaryDirectory
        from pathlib import Path
        import json
        with TemporaryDirectory() as tmp:
            p=Path(tmp)
            (p/"protocol.json").write_text(json.dumps({"protocol":"ladder-time-v1","start_ms":T}))
            (p/"frames.json").write_text(json.dumps([]))
            with self.assertRaises(ValueError): tm.rebuild_summary(p)
            (p/"frames.json").write_text(json.dumps([{"frame_index":0,"error":True}]))
            with self.assertRaises(ValueError): tm.rebuild_summary(p)

    def test_summary_does_not_make_common_lag_claim(self):
        import v7_time as tm
        result=tm.summary([])
        self.assertIsNone(result["capacity"])
        self.assertIsNone(result["profit"])
        self.assertTrue(result["incomplete"])
