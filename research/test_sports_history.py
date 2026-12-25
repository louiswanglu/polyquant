import unittest

from sports_history import collect, shortlist


class SportsHistoryTests(unittest.TestCase):
    def test_history_never_scores_truncated_pages(self):
        w = "0x" + "1" * 40
        p = dict(wallet=w, events=3, invalid_events=0, overlap_events=0, reverse_events=0,
                 early_sell_events=0, cross_market_events=0, peak_daily_decisions=5)
        self.assertEqual(shortlist([p, p], 5), [w])
        self.assertEqual(shortlist([dict(p, early_sell_events=1)], 5), [])
        result = collect(w, 1, lambda *_: ([{}], False))
        self.assertEqual(result["coarse_scores"], [])
        self.assertFalse(result["history_verified"])
