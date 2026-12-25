import json
import unittest

from sports_tiers import DAY, explore, forward_review


SEGMENT = "soccer:moneyline"


def report(n=30) -> dict:
    samples = [dict(event=i, ts_ms=i*DAY, price="0.50", payout="1") for i in range(n)]
    profile = dict(events=n, resolved_events=n, retained_events=n, invalid_events=0,
                   early_sell_events=0, overlap_events=0, cross_market_events=0, reverse_events=0,
                   reasons=["insufficient_resolved_events"] if n < 50 else [])
    return dict(complete=True, coverage=1., reasons=[], observed_ms=90*DAY,
                segments={SEGMENT: dict(profile=profile, samples=samples)})


def order(i, won=True, profit="2", fee="0.01"):
    return dict(event=i, seen_ms=i*DAY, fill_ms=i*DAY+1, resolved_ms=i*DAY+2,
                cost_usd="5", fee_usd=fee, net_usd=profit if won else "-5",
                status="won" if won else "lost", pool="candidate", wallet="w", segment=SEGMENT)


class SportsTiersTests(unittest.TestCase):
    def test_only_candidate_floor_differs(self):
        r = report()
        item = explore(r)[SEGMENT]
        self.assertEqual((item["metrics"]["train_n"], item["metrics"]["holdout_n"]), (21, 9))
        self.assertGreater(item["metrics"]["roi"], 0)
        self.assertLess(item["metrics"]["roi"], 1)
        self.assertEqual(item["samples"], r["segments"][SEGMENT]["samples"])
        self.assertEqual(r["segments"][SEGMENT]["profile"]["reasons"], ["insufficient_resolved_events"])
        self.assertFalse(explore(report(29)))
        for change in (dict(complete=False), dict(coverage=0.99), dict(reasons=["high_density"])):
            self.assertFalse(explore(dict(r, **change)))
        for change in (dict(early_sell_events=1), dict(retained_events=29), dict(overlap_events=1)):
            bad = report()
            bad["segments"][SEGMENT]["profile"].update(change)
            self.assertFalse(explore(bad))

    def test_time_and_event_integrity(self):
        for change in (dict(ts_ms=-1), dict(ts_ms=90*DAY), dict(event="1"),
                       dict(payout="NaN"), dict(price="0")):
            r = report()
            r["segments"][SEGMENT]["samples"][0].update(change)
            self.assertFalse(explore(r))
        r = report()
        r["segments"][SEGMENT]["samples"][20]["ts_ms"] = 21*DAY
        self.assertFalse(explore(r))

    def test_negative_holdout_or_dependency_on_jackpots(self):
        r = report()
        samples = r["segments"][SEGMENT]["samples"]
        for s in samples[-5:]:
            s["payout"] = "0"
        samples.reverse()
        self.assertFalse(explore(r))
        for s in samples:
            s["price"] = "0.01" if s["event"] in (0, 1, 29) else "0.98"
            s["payout"] = "1"
        self.assertFalse(explore(r))

    def test_forward_days_dedup_and_integrity(self):
        rows = [order(i) for i in range(30)]
        result = forward_review(rows + rows[:1])
        json.dumps(result, allow_nan=False)
        self.assertTrue(result["reviewable"])
        self.assertEqual((result["n"], result["duplicates"], result["days"]), (30, 1, 30))
        self.assertEqual(result["roi"], 0.4)
        self.assertFalse(forward_review([dict(r, seen_ms=0) for r in rows])["reviewable"])
        conflict = forward_review(rows + [order(2, False)])
        self.assertEqual((conflict["n"], conflict["conflicts"], conflict["paused"]), (29, 1, True))
        for change in (dict(pool="shadow"), dict(status="pending"), dict(resolved_ms=0),
                       dict(fee_usd="NaN"), dict(segment="another")):
            result = forward_review(rows[1:] + [dict(rows[0], **change)])
            self.assertTrue(result["paused"])
            self.assertFalse(result["reviewable"])

    def test_forward_stress_trimming_decay(self):
        rows = [order(i, profit="0.01", fee="0.02") for i in range(30)]
        self.assertTrue(forward_review(rows)["paused"])
        rows[:3] = [order(i) for i in range(3)]
        result = forward_review(rows)
        self.assertIn("nonpositive_trimmed_stress", result["reasons"])
        self.assertFalse(result["reviewable"])
        rows = [order(i, i < 25) for i in range(30)]
        result = forward_review(rows[::-1])
        self.assertGreater(result["roi"], 0)
        self.assertTrue(result["paused"])
        self.assertIn("recent_drawdown", result["reasons"])
        self.assertFalse(forward_review([])["paused"])
        self.assertIsNone(forward_review([])["roi"])
