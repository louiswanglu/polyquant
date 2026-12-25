import json
import unittest

from v4_compare import compare


def order(i, pool="model", **changes) -> dict:
    row: dict = dict(id=i, pool=pool, source_id=i, wallet=pool, event=f"match{i}",
                     price_vwap="0.50", depth_usd="100", segment="soccer:moneyline",
                     seen_ms=1000*i-200, fill_ms=1000*i, start_ms=40_000_000,
                     status="won", payout="1", probability="0.8",
                     cost_usd="5", fee_usd="0.05", net_usd="4.9")
    row.update(changes)
    return row


def loss(r):
    return dict(r, status="lost", payout=0, net_usd="-5")


class ComparisonTests(unittest.TestCase):
    def test_empty_rejected_and_pending(self):
        r = compare([dict(id=1, pool="model", status="rejected"),
                     dict(id=2, pool="control", status="queued"),
                     order(3, status="pending", net_usd=None, payout=None)])
        json.dumps(r, allow_nan=False)
        model = r["groups"]["model"]
        self.assertEqual((model["attempts"], model["rejected"], model["pending"]), (2, 1, 1))
        for k in ("net_usd", "roi", "brier", "market_brier", "win_rate"):
            self.assertIsNone(model[k])
        self.assertIsNone(r["matched"]["roi_diff"])
        self.assertIsNone(r["model_vs_unfiltered"]["same_event_net_diff_usd"])

    def test_pending_control_consumed_forever_and_order_independent(self):
        c1 = loss(order(1, "control", price_vwap="0.48"))
        c2 = order(2, "control", status="pending", payout=None, net_usd=None)
        m = order(3)
        a = compare([m, c1, c2])
        self.assertEqual(a, compare([c2, m, c1]))
        self.assertEqual((a["matched"]["n"], a["matched"]["pending"]), (1, 1))
        self.assertIsNone(a["matched"]["model_roi"])
        # Neither newly filled controls nor favorable final outcomes replace c2.
        b = compare([m, c1, order(2,"control"), loss(order(4,"control"))])
        self.assertEqual(b["matched"]["roi_diff"], 0)
        c = compare([m, order(1,"control",price_vwap="0.48"), loss(c2)])
        self.assertEqual(c["matched"]["roi_diff"], 1.98)

    def test_no_reuse_across_pools_and_no_late_replacement(self):
        c = order(1,"control")
        r = compare([c, order(2), order(3), order(4,"control")])["matched"]
        self.assertEqual((r["n"], r["unmatched_model"], r["unused_control"]), (1, 1, 1))
        # A later ID bearing an earlier timestamp is never a prior control.
        self.assertEqual(compare([order(2),dict(c,id=4)])["matched"]["n"], 0)
        both = [c, order(2), order(3,"control"), order(4,event="match1")]
        self.assertEqual(compare(both)["matched"]["n"], 1)

    def test_reject_incompatible_entry_information(self):
        model = order(2)
        for change in (dict(wallet="MoDeL"), dict(event="match2"), dict(segment="other"),
                       dict(price_vwap="0.530001"), dict(depth_usd="49"), dict(depth_usd="NaN"),
                       dict(start_ms=1950), dict(start_ms=35_000_000), dict(fill_ms=2001),
                       dict(seen_ms=1500), dict(depth_usd=None)):
            with self.subTest(change=change):
                ctl = order(1,"control",**change)
                self.assertEqual(compare([ctl, model])["matched"]["n"], 0)
        ctl = order(1,"control", price_vwap="0.53", depth_usd="50")
        self.assertEqual(compare([ctl, model])["matched"]["n"], 1)
        late = order(2,fill_ms=22_000_000,start_ms=61_999_000)
        self.assertEqual(compare([ctl, late])["matched"]["n"], 0)

    def test_group_roi_weights_and_brier_common_support(self):
        rows = [order(1), loss(order(2)), order(3,cost_usd="10", net_usd="2.1", probability=None)]
        g = compare(rows)["groups"]["model"]
        self.assertEqual((g["settled"], g["won"], g["brier_n"]), (3, 2, 2))
        self.assertEqual((g["cost_usd"], g["net_usd"], g["roi"]), ("20", "2.0", 0.1))
        self.assertAlmostEqual(g["brier"], 0.34)
        self.assertAlmostEqual(g["market_brier"], 0.25)

    def test_raw_overlap_not_all_same_source(self):
        model = [order(1), order(2), order(3)]
        raw = [loss(order(4,"unfiltered", event="match1",source_id=1)),
               order(5,"unfiltered", event="match2", net_usd="4"),
               order(6,"unfiltered",event="match3",source_id=3,status="pending")]
        c = compare(raw+model)["model_vs_unfiltered"]
        self.assertEqual((c["same_source_n"], c["same_source_settled"]), (2, 1))
        self.assertEqual((c["same_event_n"], c["same_event_settled"]), (3, 2))
        self.assertEqual((c["same_source_net_diff_usd"], c["same_event_net_diff_usd"]), ("9.9","10.8"))
        self.assertAlmostEqual(c["roi_diff"], 1.08)

    def test_conflicts_and_inconsistent_values(self):
        row = order(1)
        self.assertEqual(compare([row,row])["groups"]["model"]["attempts"], 1)
        with self.assertRaises(ValueError):
            compare([row, loss(row)])
        for change in (dict(net_usd="NaN"), dict(cost_usd="0"), dict(payout=None), dict(payout=0)):
            with self.assertRaises(ValueError):
                compare([dict(row,**change)])
