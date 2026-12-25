import json
import unittest

from sports_confidence import BUCKET_PROBES, bucket_key, evaluate


def history(n=50, price="0.61"):
    return [dict(event=str(i), price=price, payout="1", ts_ms=i) for i in range(n)]


class ConfidenceTests(unittest.TestCase):
    def test_fixed_price_buckets_and_cap(self):
        self.assertEqual(len(set(map(bucket_key, BUCKET_PROBES))), 18)
        self.assertEqual(bucket_key("0.6499"), "0.60")
        self.assertEqual(bucket_key("0.65"), "0.65")
        self.assertEqual(evaluate(history(), "0.65", "0")["n"], 0)
        for p in ("0.90", "1", "0", "NaN", "-0.01"):
            self.assertFalse(evaluate(history(price=p), p, "0")["eligible"])

    def test_lower_bound_and_stress(self):
        rows = history()
        a = evaluate(rows, "0.61", "0.05")
        self.assertTrue(a["eligible"])
        self.assertEqual((a["train_n"], a["holdout_n"]), (35, 15))
        self.assertAlmostEqual(a["lower"], 50 / (50 + 1.644853627**2))
        self.assertAlmostEqual(a["edge"], a["lower"] - 0.63 - 0.10*0.63*0.37)
        b = evaluate(rows, "0.61", "0.05", trials=10**6)
        self.assertLess(b["lower"], a["lower"])
        self.assertFalse(b["eligible"])
        json.dumps(b, allow_nan=False)

    def test_conflicting_event_excluded_before_binning(self):
        rows = history()
        rows += [dict(rows[0], event=0), dict(rows[1], price="0.45"), dict(rows[2], payout="0")]
        result = evaluate(rows, "0.61", "0")
        self.assertEqual((result["n"], result["conflicts"], result["duplicates"]), (48, 2, 1))
        self.assertIn("insufficient_events", result["reasons"])

    def test_reversed_history_and_late_decline(self):
        rows = history(100)
        for row in rows[-11:]:
            row["payout"] = "0"
        result = evaluate(rows[::-1], "0.61", "0")
        self.assertEqual(result, evaluate(rows, "0.61", "0"))
        self.assertIn("holdout_low_win_rate", result["reasons"])
        self.assertTrue(result["edge"] > 0)
        self.assertFalse(result["eligible"])

    def test_positive_holdout_reliant_on_top_three(self):
        rows = history(price="0.66")
        for row in rows[-4:]:
            row["payout"] = "0"
        result = evaluate(rows, "0.66", "0")
        self.assertGreater(result["holdout_stress_roi"], 0)
        self.assertIn("holdout_trimmed_loss", result["reasons"])

    def test_ties_and_malformed_data_fail_closed(self):
        rows = history()
        for x in rows:
            x["ts_ms"] = 123
        self.assertIn("insufficient_time_split", evaluate(rows, "0.61", "0")["reasons"])
        for fee, trials in ((None, 1), ("Infinity", 1), ("0", 0), ("0", True)):
            self.assertFalse(evaluate(history(), "0.61", fee, trials)["eligible"])
        data = history() + [dict(history()[0], payout="0.5")]
        self.assertIn("invalid_sample", evaluate(data, "0.61", "0")["reasons"])
