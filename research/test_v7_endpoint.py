"""Synthetic endpoint comparison only. No live services or network."""
import unittest
from collections import Counter
from test_v7_ladder import T, line, book


def rows():
    return [line(i, 210.5 + i * 0.5) for i in range(1, 11)]


def batch_for(chosen, valid_ts, stale_ts):
    out = []
    for i, m in enumerate(chosen):
        out.append(dict(book(m, 0, "0.40", ts=valid_ts), hash="h"+str(i)))
        out.append(dict(book(m, 1, "0.60", ts=stale_ts), hash="j"+str(i)))
    return out


class FakeClock:
    def __init__(self): self.t = T
    def clock(self): return self.t - T
    def wall(self): return self.t
    def batch(self, raw):
        self.t += 200
        return raw, self.t
    def single(self, raw):
        self.t += 30
        return raw, self.t


class EndpointDiagnostic(unittest.TestCase):
    def test_batch_then20_singles_and_original_gate(self):
        import v7_endpoint as ep
        chosen = rows(); tokens = [t for m in chosen for t in m["tokens"]]
        c = FakeClock(); calls = []
        raw = batch_for(chosen, T+100, T-50)
        def fs(token):
            calls.append(token)
            m = next(m for m in chosen if token in m["tokens"])
            side = m["tokens"].index(token)
            r = book(m, side, "0.40" if side == 0 else "0.60", ts=c.t)
            r["hash"] = "s"+token
            return c.single(r)
        got = ep.run(chosen, lambda u,p: c.batch(raw), fs, clock=c.clock, wall=c.wall)
        self.assertEqual(calls, tokens)
        self.assertEqual(got["attempted"], 20)
        self.assertEqual(got["errors"], 0)
        self.assertEqual(got["batch"]["counts"].get("valid"), 10)
        self.assertEqual(got["batch"]["counts"].get("before_request"), 10)
        self.assertEqual(got["pairs"][tokens[0]]["status"], "valid")
        self.assertEqual(got["pairs"][tokens[1]]["status"], "valid")
        for token in tokens:
            self.assertEqual(got["pairs"][token]["status"], "valid")
            self.assertEqual(got["pairs"][token]["hash"], "s"+token)
        self.assertNotEqual(got["batch"]["facts"][tokens[0]]["hash"], got["pairs"][tokens[0]]["hash"])

    def test_first_single_failure_stops(self):
        import v7_endpoint as ep
        chosen = rows(); tokens = [t for m in chosen for t in m["tokens"]]
        c = FakeClock(); calls = []
        raw = batch_for(chosen, T+100, T-50)
        def fs(token): calls.append(token); raise OSError("synthetic")
        got = ep.run(chosen, lambda u,p: c.batch(raw), fs, clock=c.clock, wall=c.wall)
        self.assertEqual(calls, [tokens[0]])
        self.assertEqual(list(got["pairs"]), [tokens[0]])
        self.assertTrue(got["pairs"][tokens[0]]["error"])
        self.assertEqual(got["attempted"], 1)
        self.assertEqual(got["errors"], 1)

    def test_wrong_identity_is_error_not_valid(self):
        import v7_endpoint as ep
        chosen = rows(); tokens = [t for m in chosen for t in m["tokens"]]
        c = FakeClock(); raw = batch_for(chosen, T+100, T-50)
        def fs(token): return c.single(book(chosen[-1],0,"0.40",ts=c.t))
        got = ep.run(chosen, lambda u,p: c.batch(raw), fs, clock=c.clock, wall=c.wall)
        self.assertTrue(got["pairs"][tokens[0]]["error"])
        self.assertEqual(got["attempted"], 1)

    def test_summary_ignores_errors_missing_timestamps_and_ids(self):
        import v7_endpoint as ep
        from v7_diagnose import ACCEPTED
        chosen=rows();tokens=[t for m in chosen for t in m["tokens"]]
        b={"records":20,"elapsed_ms":20,"facts":{t:{"timestamp":T,"hash":"h"} for t in tokens},
           "status":{t:ACCEPTED for t in tokens},"counts":{"valid":20}}
        pairs={t:{"error":False,"status":ACCEPTED,"timestamp":T+100,"hash":"h"} for t in tokens}
        pairs[tokens[10]]={"error":True}
        pairs[tokens[11]]={"error":False,"status":"before_request","timestamp":None,"hash":"h"}
        got=ep.summary(chosen,{"batch":b,"pairs":pairs,"errors":1})
        self.assertEqual(got["single_errors"],1)
        self.assertEqual(got["single_returned"],19)
        self.assertEqual(got["single_valid"],18)
        self.assertEqual(got["comparable"],18)
        self.assertEqual(got["delta_stats"]["n"],18)
        self.assertEqual(got["same_hash"],19)
        self.assertFalse(got["complete"]); self.assertIsNone(got["profit"]); self.assertIsNone(got["capacity"])
        self.assertNotIn("_tokens", str(got))
        self.assertNotIn("hashes", str(got))
        self.assertNotIn("asset_id", str(got))

    def test_bad_single_clock_is_error_and_never_pass(self):
        import v7_endpoint as ep
        chosen=rows();tokens=[t for m in chosen for t in m["tokens"]]
        c=FakeClock(); raw=batch_for(chosen,T+100,T-50)
        def fs(token):
            r=book(chosen[0],0,"0.40",ts=c.t)
            c.t += 4000
            return r, c.t
        got=ep.run(chosen,lambda u,p:c.batch(raw),fs,clock=c.clock,wall=c.wall)
        self.assertTrue(got["pairs"][tokens[0]]["error"])

    def test_subset_hash_precheck_blocks_wrong_roster_before_request(self):
        import v7_endpoint as ep
        chosen=rows()
        self.assertRaises(ValueError, ep.choose_subset, chosen)
        # The function never calls a transport; bad subsets fail before run/main.
        with self.assertRaises(ValueError):
            ep.choose_subset([], expected_full="wrong", expected_subset="wrong")

    def test_anonymous_rows_have_no_identity_hash_or_quotes(self):
        import v7_endpoint as ep
        chosen=rows();tokens=[t for m in chosen for t in m["tokens"]]
        facts={t:{"timestamp":T,"hash":"secret-hash"} for t in tokens}
        b={"status":{t:"valid" for t in tokens},"facts":facts}
        pairs={t:{"error":False,"status":"valid","timestamp":T+1,"hash":"secret-hash","elapsed_ms":2} for t in tokens}
        got=ep.anonymous_rows(chosen,{"batch":b,"pairs":pairs})
        self.assertEqual(len(got),20);self.assertEqual([r["index"] for r in got],list(range(20)))
        self.assertTrue(all(r["same_hash"] is True for r in got))
        self.assertNotIn("secret-hash",str(got));self.assertNotIn("asset_id",str(got))

    def test_batch_elapsed_over_limit_raises(self):
        import v7_endpoint as ep
        chosen=rows(); c=FakeClock(); raw=batch_for(chosen,T+100,T-50)
        c.t += 4000
        def fb(u,p): return raw,T+100
        with self.assertRaises(ValueError): ep.run(chosen,fb,lambda t: (raw[0],T+100),clock=c.clock,wall=c.wall)


if __name__ == "__main__":
    unittest.main()
