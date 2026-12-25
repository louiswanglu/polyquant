import json
import unittest

from v4_model import score, train


SEGMENT = "soccer:moneyline"


def report(n=30) -> dict:
    samples = [dict(event=i, ts_ms=i+1, payout="1", price="0.50", source_usd="20") for i in range(n)]
    profile = dict(events=n, resolved_events=n, retained_events=n, invalid_events=0,
                   early_sell_events=0, reverse_events=0, overlap_events=0, cross_market_events=0,
                   reasons=["insufficient_resolved_events"])
    return dict(observed_ms=2000, reasons=[], complete=True, coverage=1,
                segments={SEGMENT:dict(profile=profile, samples=samples)})


class ModelTests(unittest.TestCase):
    def test_shrink_stake_and_json(self):
        model = train(report())[SEGMENT]
        self.assertEqual((model["n"],model["train_n"],model["holdout_n"]), (30,21,9))
        r = score(json.loads(json.dumps(model)), "0.50", "0.05", "50")
        self.assertTrue(r["eligible"])
        self.assertAlmostEqual(r["probability"], 0.80)
        self.assertAlmostEqual(r["edge"], 0.80 - 0.52 - 0.1*0.52*0.48)
        self.assertEqual(r["source_multiple"], 2.5)
        self.assertEqual(r["score"], score(model, "0.50", "0.05", "500")["score"])
        self.assertTrue(0 <= r["score"] <= 100)
        json.dumps(r, allow_nan=False)

    def test_gates(self):
        self.assertFalse(train(report(29)))
        for changes in (dict(coverage=0.89), dict(complete=False), dict(anomaly_count=1),
                        dict(reasons=["high_density"])):
            self.assertFalse(train(dict(report(), **changes)))
        for changes in (dict(retained_events=26),dict(invalid_events=1),dict(reverse_events=4)):
            r = report()
            r["segments"][SEGMENT]["profile"].update(changes)
            self.assertFalse(train(r))

    def test_identity_and_evidence_cutoff(self):
        for bad in (dict(event="1"), dict(ts_ms=2000), dict(resolved_ms=2001),
                    dict(seen_ms=2001), dict(price="NaN"), dict(payout=None)):
            r = report()
            r["segments"][SEGMENT]["samples"][0].update(bad)
            self.assertFalse(train(r))
        model = train(report())[SEGMENT]
        model["samples"][0]["ts_ms"] = model["observed_ms"]
        self.assertEqual(score(model, "0.5", "0", "20")["reasons"], ["invalid_model"])

    def test_temporal_decline_and_ties(self):
        r = report()
        samples = r["segments"][SEGMENT]["samples"]
        samples.reverse()
        for row in samples[:6]:
            row["payout"] = "0"
        self.assertFalse(train(r))
        for row in samples:
            row.update(payout="1",ts_ms=1)
        self.assertFalse(train(r))

    def test_adjacent_prices_are_continuous_with_local_support_only(self):
        r = report()
        for i, row in enumerate(r["segments"][SEGMENT]["samples"]):
            row["price"] = "0.48" if i%2 else "0.52"
        model = train(r)[SEGMENT]
        a = score(model,"0.499999","0.05","10")
        b = score(model,"0.50","0.05","10")
        self.assertTrue(a["eligible"] and b["eligible"])
        self.assertAlmostEqual(a["probability"], b["probability"], places=4)
        far = score(model, "0.75", "0", "10")
        self.assertEqual(far["support"], 0)
        self.assertIn("insufficient_local_support", far["reasons"])
        self.assertFalse(far["eligible"])

    def test_reject_invalid_inputs_and_stress(self):
        model = train(report())[SEGMENT]
        for price, fee, amount in [("0.90","0","20"), ("0.5","NaN","20"), ("0.5","0","4"),
                                   ("0.5","0",None), (0.5,"0","10"), ("0.5","1","10")]:
            result = score(model,price,fee,amount)
            self.assertFalse(result["eligible"])
            self.assertTrue(result["reasons"])
            json.dumps(result, allow_nan=False)
