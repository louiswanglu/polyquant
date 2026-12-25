import unittest

from sports_profile import DAY, profile


def trade(event, ts=0, **changes):
    row = dict(wallet="w", event=event, condition="c", token="a", side="BUY",
               price="0.5", size="10", ts_ms=ts, seen_ms=ts, payout="1", resolved_ms=DAY)
    row.update(changes)
    return row


class SportsProfileTests(unittest.TestCase):
    def test_split_vwap_equal_stakes_including_zero(self):
        result = profile([trade(1, price="0.2"), trade(2, payout="0", size="100"),
                          trade(1, 5000, price="0.6")], DAY)
        self.assertEqual(result["events"], 2)
        self.assertEqual(result["decisions"], 2)
        self.assertEqual(result["gross_roi"], "0.25")
        self.assertIsNone(result["trimmed_gross_roi"])

    def test_cutoff_no_future_or_old_topups(self):
        rows = [trade(1, -DAY), trade(1, 5), trade(2, 6, seen_ms=91*DAY),
                trade(3, 7, resolved_ms=91*DAY), trade(4, 8, payout=None), trade(5, 91*DAY)]
        result = profile(rows, 90*DAY)
        self.assertEqual(result["events"], 2)
        self.assertEqual(result["resolved_events"], 0)
        self.assertIsNone(result["gross_roi"])
        self.assertFalse(result["candidate"])

    def test_fifo_and_exact_boundaries(self):
        rows = [trade(1), trade(2), trade(1, 300000, side="SELL", size="2"),
                trade(2, 300001, side="SELL", size="2.01"), trade(2, 400000)]
        result = profile(rows, DAY)
        self.assertEqual(result["early_sell_events"], 1)
        self.assertEqual(result["retained_events"], 1)

    def test_reverse_overlap_cross_and_incomplete(self):
        rows = [trade(1), trade(2), trade(3, side="SELL"), trade(2, 1, side="SELL"),
                trade(1, 2, token="b"), trade(2, 2, token="b"), trade(1, 3, condition="d")]
        result = profile(rows, DAY)
        self.assertEqual(result["reverse_events"], 2)
        self.assertEqual(result["overlap_events"], 1)
        self.assertEqual(result["cross_market_events"], 1)
        self.assertEqual(result["invalid_events"], 1)
        self.assertEqual(result["resolved_events"], 2)

    def test_candidate_not_verification_and_density(self):
        rows = [trade(i) for i in range(50)]
        result = profile(rows, DAY)
        self.assertTrue(result["candidate"])
        self.assertFalse(result["history_verified"])
        self.assertIn("high_density", profile([trade(i) for i in range(100)], DAY)["reasons"])

    def test_remove_three_winners(self):
        rows = [trade(i, price="0.01" if i < 3 else "0.5", payout="1" if i < 3 else "0")
                for i in range(50)]
        result = profile(rows, DAY)
        self.assertGreater(float(result["gross_roi"]), 0)
        self.assertEqual(result["trimmed_gross_roi"], "-1")
        self.assertFalse(result["candidate"])

