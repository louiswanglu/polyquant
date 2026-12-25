"""Synthetic diagnostics; no network or live ledgers."""
import unittest
import v7_ladder as l
import v7_diagnose as dg
from test_v7_ladder import T, line, book


class Diagnostic(unittest.TestCase):
    def setUp(self):
        self.m=line(1,210.5)
        self.token=self.m["tokens"][0]

    def test_classification_matches_legacy_books(self):
        raws = [[book(self.m,0,"0.40")], [book(self.m,0,"0.40",ts=T-1)], [book(self.m,0,"0.40",ts=T+201)],
                [book(self.m,0,"0.40")]*2, [], [123], [dict(book(self.m,0,"0.40"),market="wrong")],
                [dict(book(self.m,0,"0.40"),neg_risk=True)], [dict(book(self.m,0,"0.40"),timestamp="bad")],
                [dict(book(self.m,0,"0.40"),min_order_size="0")], [dict(book(self.m,0,"0.40"),asks=[{"price":"1.2","size":"3"}])]]
        for raw in raws:
            valid=l.books([self.m],raw,T,T+200,T+201)
            statuses,meta=dg.audit([self.m],raw,T,T+200,T+201)
            self.assertEqual(set(valid),{t for t,v in statuses.items() if v=="valid"})
            self.assertEqual(len(statuses),2)
            self.assertEqual(sum(meta["counts"].values()),2)
            self.assertTrue(meta["agrees_with_legacy"])

    def test_specific_reasons_and_no_token_output(self):
        statuses,_=dg.audit([self.m],[book(self.m,0,"0.40")],T,T+200,T+201)
        self.assertEqual(statuses[self.token],"valid")
        cases=[(T-1,"before_request"),(T+201,"after_response")]
        for ts,label in cases:
            statuses,_=dg.audit([self.m],[book(self.m,0,"0.40",ts=ts)],T,T+200,T+201)
            self.assertEqual(statuses[self.token],label)
        statuses,_=dg.audit([self.m],[book(self.m,0,"0.40")],T,T+200,T+1801)
        self.assertEqual(statuses[self.token],"after_cutoff")
        for field,value,label in [("neg_risk",True,"neg_risk_mismatch"),("timestamp","bad","bad_timestamp"),
                                  ("min_order_size","0","bad_schema"),("asks",None,"bad_schema"),("market","wrong","market_mismatch")]:
            raw=dict(book(self.m,0,"0.40"),**{field:value})
            statuses,_=dg.audit([self.m],[raw],T,T+200,T+201)
            self.assertEqual(statuses[self.token],label)
        self.assertEqual(dg.audit([self.m],{},T,T+200,T+201)[0][self.token],"bad_envelope")
        bad,meta=dg.audit([self.m],{},T,T+200,T+201)
        self.assertEqual(meta["counts"],{"bad_envelope":2})

    def test_duplicate_missing_and_extra_response(self):
        raw=book(self.m,0,"0.40")
        statuses,meta=dg.audit([self.m],[raw,raw],T,T+200,T+201)
        self.assertEqual(statuses[self.token],"duplicate_response")
        self.assertEqual(meta["counts"].get("valid",0),0)
        self.assertEqual(meta["records"],2)
        statuses,meta=dg.audit([self.m],[],T,T+200,T+201)
        self.assertEqual(statuses[self.token],"not_returned")
        self.assertEqual(meta["records"],0)
        raw2=dict(raw,asset_id="unrelated")
        meta=dg.audit([self.m],[raw2],T,T+200,T+201)[1]
        self.assertEqual(meta["unexpected"],1)
        meta=dg.audit([self.m],[raw2,raw],T,T+200,T+201)[1]
        self.assertEqual(meta["counts"]["valid"],1)
        self.assertEqual(meta["unexpected"],1)

    def test_error_frame_is_not_zero_and_coverage_adds_up(self):
        def failed(*args): raise OSError("synthetic")
        result=dg.run([self.m],fetch=failed,sleep=lambda _:None)
        self.assertEqual(len(result),3)
        self.assertTrue(all(f["error"] and f["categories"] is None for f in result))
        self.assertEqual(result[0]["total_tokens"],2)
        def answered(url,payload):
            return [book(self.m,0,"0.40",ts=T-1),book(self.m,1,"0.79")],T+200
        result=dg.run([self.m],fetch=answered,clock=iter([T,T+201,T+201,T+401,T+401,T+601]).__next__,sleep=lambda _:None)
        self.assertEqual(result[0]["categories"],{"before_request":1,"valid":1})
        self.assertEqual(sum(result[0]["categories"].values()),2)
        self.assertEqual(result[0]["response_records"],2)

    def test_cli_selects_forty_before_applying_cap(self):
        import json
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from unittest.mock import patch
        rows=[dict(self.m,tokens=[str(i*2),str(i*2+1)],condition="0x"+str(i)*64) for i in range(1,41)]
        with TemporaryDirectory() as tmp:
            catalog=Path(tmp)/"catalog.json"; catalog.write_text(json.dumps(rows*2))
            result=dg.run(dg.scan.select(json.loads(catalog.read_text()),[]),fetch=lambda *_: (_ for _ in ()).throw(OSError()),sleep=lambda _:None)
            self.assertEqual(len(result),3)
            self.assertTrue(all(f["error"] for f in result))
            self.assertEqual(len(dg.scan.select(json.loads(catalog.read_text()),[])),40)

    def test_actual_diagnostic_fn_does_not_fail_for_server_lag(self):
        # Raw server snapshot is older than request: classify but still retain evidence.
        m=self.m; raw=book(m,0,"0.40",ts=T-1)
        status,meta,valid=dg.capture_diagnosis([m],lambda u,p:([raw],T+200),clock=iter([T,T+201]).__next__)
        self.assertEqual(status[self.token],"before_request")
        self.assertEqual(meta["bins"],{"unreadable":0,"before_request":1,"within_window":0,"after_response":0})
        self.assertEqual(meta["age_ms_min"],1)
        self.assertEqual(valid,{})
        status,meta,valid=dg.capture_diagnosis([m],lambda u,p:([raw],T+200),clock=iter([T,T+1801]).__next__)
        self.assertEqual(status[self.token],"before_request")
        self.assertEqual(meta["bins"]["before_request"],1)

    def test_server_clock_does_not_decide_eligibility(self):
        raw=book(self.m,0,"0.40",ts=T-1)
        with unittest.mock.patch("time.time_ns",return_value=1):
            status,meta,valid=dg.capture_diagnosis([self.m],lambda u,p:([raw],T+200),clock=iter([T,T+201]).__next__)
            self.assertEqual(status[self.token],"before_request")
            self.assertEqual(valid,{})

    def test_time_bins_do_not_change_validity(self):
        raw=book(self.m,0,"0.40")
        raw["timestamp"]=str(T-1000)
        bins=dg.time_bins([raw],T,T+200)
        self.assertEqual(sum(bins.values()),1)
        self.assertEqual(bins["before_request"],1)
        self.assertEqual(dg.time_bins([dict(raw,timestamp="no")],T,T+200)["unreadable"],1)
        bins=dg.time_bins([dict(raw,timestamp=str(T+100))],T,T+200)
        self.assertEqual(bins["within_window"],1)
        old=dg.audit([self.m],[raw],T,T+200,T+201)[1]
        self.assertEqual(old["counts"]["before_request"],1)
