"""T05 synthetic counterexamples: exact fixed-point depth within a budget."""
import copy
import json
from pathlib import Path
import unittest

import v8_depth as depth

D = 1_000_000_000
ROOT = Path(__file__).resolve().parent.parent
FIXTURES = json.loads((ROOT / "docs" / "v8" / "04-fixtures.json").read_text(encoding="utf-8"))
DEPTH = FIXTURES["depth"]
P = D // 2


def _ask(p=P, size=8 * D):
    return [[p, size]]


class FixtureTests(unittest.TestCase):
    def test_every_design_depth_fixture_matches_exactly(self):
        self.assertEqual(len(DEPTH), 9)
        for case in DEPTH:
            with self.subTest(case=case["id"]):
                got = depth.fill(**copy.deepcopy(case["input"]))
                expected = case["expected"]
                for key, value in expected.items():
                    self.assertEqual(got[key], value, (case["id"], key))
                self.assertEqual(set(got), {"state", "reason", "cost_u",
                                            "fee_u", "shares_u", "worst_u"})
                if got["state"] in ("ZERO", "MISSING"):
                    self.assertIsNone(got["worst_u"])
                if got["state"] == "MISSING":
                    self.assertIsNone(got["cost_u"])
                    self.assertIsNone(got["fee_u"])
                    self.assertIsNone(got["shares_u"])

    def test_fixture_failures_leave_zero_money_and_success_matches_shares(self):
        cases = {case["id"]: case for case in DEPTH}
        zero = depth.fill(**copy.deepcopy(cases["chase"]["input"]))
        self.assertEqual((zero["cost_u"], zero["fee_u"], zero["shares_u"],
                          zero["worst_u"]), (0, 0, 0, None))
        bad = depth.fill(**copy.deepcopy(cases["bad_tail"]["input"]))
        self.assertEqual(bad["state"], "MISSING")
        self.assertEqual(bad["reason"], "invalid_book")
        self.assertIsNone(bad["cost_u"])
        ok = depth.fill(**copy.deepcopy(cases["cap_and_quarter"]["input"]))
        self.assertEqual(ok["state"], "PARTIAL")
        self.assertGreater(ok["shares_u"], 0)
        self.assertGreater(ok["cost_u"], 0)
        self.assertLessEqual(ok["cost_u"], DEPTH[0]["input"]["budget_u"])

    def test_fixture_inputs_are_not_mutated(self):
        case = copy.deepcopy(DEPTH[0])
        before = copy.deepcopy(case["input"])
        depth.fill(**case["input"])
        self.assertEqual(case["input"], before)


class BoundaryTests(unittest.TestCase):
    def test_cap_is_inclusive_and_one_unit_more_is_price_chase(self):
        for ref, cap in ((P, 515000000), (800000000, 820000000)):
            with self.subTest(ref=ref):
                got = depth.fill(_ask(cap, 4 * D), ref, 0, D, 4 * D)
                self.assertIn(got["state"], ("PARTIAL", "FULL"))
                self.assertEqual(got["worst_u"], cap)
                over = depth.fill(_ask(cap + 1, 4 * D), ref, 0, D, 4 * D)
                self.assertEqual(over["state"], "ZERO")
                self.assertEqual(over["reason"], "price_chase")
                self.assertEqual(over["cost_u"], 0)

    def test_fee_inclusive_budget_never_exceeds_the_budget(self):
        got = depth.fill(_ask(P, 8 * D), P, 40000000, D, 510000000)
        self.assertEqual(got["state"], "FULL")
        self.assertEqual((got["cost_u"], got["fee_u"], got["shares_u"],
                          got["worst_u"]), (510000000, 10000000, D, P))
        # One unit less for one million shares: the last unit cannot be bought.
        shrunk = depth.fill(_ask(P, 8 * D), P, 40000000, D, 509999999)
        self.assertEqual(shrunk["state"], "ZERO")
        self.assertEqual(shrunk["reason"], "min_shares")
        mid = depth.fill(_ask(P, 8 * D), P, 40000000, 1, 509999999)
        self.assertLessEqual(mid["cost_u"], 509999999)
        self.assertGreater(mid["shares_u"], 0)
        self.assertEqual(mid["worst_u"], P)

    def test_budget_is_not_rounded_or_exceeded_on_multi_level_buy(self):
        asks = [[500000000, 8 * D], [510000000, 4 * D]]
        got = depth.fill(asks, 500000000, 0, D, 100000000000)
        self.assertLessEqual(got["cost_u"], 100000000000)
        self.assertEqual(got["worst_u"], 510000000)
        exact = depth.fill(asks, 500000000, 0, D, got["cost_u"])
        self.assertEqual(exact["shares_u"], got["shares_u"])
        smaller = depth.fill(asks, 500000000, 0, D, got["cost_u"] - 1)
        self.assertLessEqual(smaller["cost_u"], got["cost_u"] - 1)
        self.assertLess(smaller["shares_u"], got["shares_u"])

    def test_minimum_shares_is_all_or_nothing_zero(self):
        thin = depth.fill([[P, 3 * D]], P, 0, D, 500 * D)
        self.assertEqual(thin["state"], "ZERO")
        self.assertEqual(thin["reason"], "min_shares")
        self.assertEqual(thin["shares_u"], 0)
        self.assertEqual(thin["cost_u"], 0)
        self.assertEqual(thin["fee_u"], 0)
        self.assertIsNone(thin["worst_u"])
        exact = depth.fill([[P, 4 * D]], P, 0, D, 500 * D)
        self.assertEqual(exact["state"], "PARTIAL")
        self.assertEqual(exact["shares_u"], D)
        self.assertEqual(exact["cost_u"], 500000000)

    def test_whole_book_is_validated_including_unused_tail(self):
        bads = [
            [[P, 8 * D], [P, 3 * D]],
            [[P, 8 * D], [P - 1, 3 * D]],
            [[P, 8 * D], [D, 3 * D]],
            [[P, 8 * D], [P + 1, 0]],
            [[P, 8 * D], [0, 3 * D]],
        ]
        for asks in bads:
            with self.subTest(asks=asks):
                got = depth.fill(asks, P, 0, D, D)
                self.assertEqual(got["state"], "MISSING")
                self.assertEqual(got["reason"], "invalid_book")
                self.assertIsNone(got["cost_u"])
                self.assertIsNone(got["worst_u"])

    def test_empty_book_is_not_a_silent_zero(self):
        got = depth.fill([], P, 0, D, D)
        self.assertEqual(got["state"], "ZERO")
        self.assertEqual(got["reason"], "empty_asks")
        self.assertEqual((got["cost_u"], got["fee_u"], got["shares_u"],
                          got["worst_u"]), (0, 0, 0, None))

    def test_input_type_and_range_errors_are_missing_not_zero(self):
        bads = [
            dict(ref_u=0), dict(ref_u=D), dict(ref_u=True),
            dict(rate_u=-1), dict(rate_u=D + 1), dict(rate_u=True),
            dict(min_u=0), dict(min_u=-1), dict(min_u=True),
            dict(budget_u=0), dict(budget_u=-1), dict(budget_u=True),
            dict(lower_u=-1), dict(lower_u=True), dict(lower_u=D + 1),
            dict(asks="no"), dict(asks=[[P, 1, 2]]), dict(asks=[[P, 1.5]]),
        ]
        base = dict(asks=[[P, D]], ref_u=P, rate_u=0, min_u=D,
                    budget_u=D, lower_u=None)
        for change in bads:
            args = dict(base, **change)
            with self.subTest(change=change):
                got = depth.fill(**args)
                self.assertEqual(got["state"], "MISSING")
                self.assertEqual(got["reason"], "invalid_input")
                self.assertIsNone(got["cost_u"])

    def test_lower_bound_applies_per_level_and_to_rounded_cost(self):
        failed = depth.fill([[P, 8 * D]], P, 0, D, 500 * D,
                            lower_u=519999999)
        self.assertEqual((failed["state"], failed["reason"]),
                         ("ZERO", "insufficient_edge"))
        lower = depth.fill([[P, 8 * D]], P, 0, D, 500 * D,
                           lower_u=520000000)
        self.assertEqual(lower["state"], "PARTIAL")
        self.assertEqual((lower["cost_u"], lower["shares_u"]),
                         (1000000000, 2000000000))
        # The first level passes and is retained; the next fails its edge gate.
        asks = [[P, 4 * D], [P + 1, 4 * D]]
        stopped = depth.fill(asks, P, 0, D, 2 * D, lower_u=520000000)
        self.assertEqual(stopped["state"], "PARTIAL")
        self.assertEqual((stopped["cost_u"], stopped["shares_u"]),
                         (500000000, D))
        self.assertEqual(stopped["worst_u"], P)

    def test_worst_is_highest_consumed_price_and_null_when_nothing_filled(self):
        asks = [[P, 2 * D], [P + 1, 2 * D]]
        got = depth.fill(asks, P, 0, 1, 3 * 500000000)
        if got["state"] in ("PARTIAL", "FULL"):
            self.assertEqual(got["worst_u"], asks[-1][0])
        else:
            self.assertIsNone(got["worst_u"])
        empty = depth.fill(_ask(520000000, D), P, 0, 1, D)
        self.assertEqual(empty["state"], "ZERO")
        self.assertIsNone(empty["worst_u"])

    def test_state_full_means_budget_exhausted_not_entire_book_consumed(self):
        got = depth.fill(_ask(P, 8 * D), P, 0, D, 500000000)
        self.assertEqual(got["state"], "FULL")
        self.assertEqual(got["cost_u"], 500000000)
        self.assertEqual(got["shares_u"], 1000000000)
        partial = depth.fill(_ask(P, 8 * D), P, 0, D, 3000000000)
        self.assertEqual(partial["state"], "PARTIAL")
        self.assertEqual(partial["cost_u"], 1000000000)
        self.assertEqual(partial["shares_u"], 2000000000)

    def test_full_tolerance_is_ten_million_units_of_ten_million_one_is_partial(self):
        asks = _ask(P, 8 * D)
        exact = depth.fill(asks, P, 0, D, 1010000000)
        self.assertEqual((exact["state"], exact["cost_u"]), ("FULL", 1000000000))
        miss_by_one = depth.fill(asks, P, 0, D, 1010000001)
        self.assertEqual(miss_by_one["state"], "PARTIAL")
        self.assertEqual(miss_by_one["cost_u"], 1000000000)
        self.assertEqual(miss_by_one["shares_u"], 2000000000)

    def test_fee_rounds_up_per_level_and_fee_is_part_of_cost(self):
        got = depth.fill([[P, 4000]], P, 40000000, 1, 510)
        self.assertEqual(got["state"], "FULL")
        self.assertEqual((got["cost_u"], got["fee_u"], got["shares_u"]), (510, 10, 1000))
        smaller = depth.fill([[P, 4000]], P, 40000000, 1, 520)
        self.assertEqual(smaller["state"], "FULL")
        self.assertEqual(smaller["cost_u"], 510)
        self.assertEqual(smaller["shares_u"], 1000)
        # A spent ask book with budget left is PARTIAL, not a fake FULL.
        partial = depth.fill([[P, 4000]], P, 40000000, 1, 530000000)
        self.assertEqual(partial["state"], "PARTIAL")
        self.assertEqual(partial["cost_u"], 510)
        self.assertEqual(partial["shares_u"], 1000)
        self.assertEqual(partial["fee_u"], 10)

    def test_signed_64_share_overflow_is_missing_never_truncated(self):
        asks = [[134 + i, 2 ** 63 - 1] for i in range(5)]
        got = depth.fill(asks, 134, 0, 1, 5000 * D)
        self.assertEqual(got["state"], "MISSING")
        self.assertEqual(got["reason"], "overflow")
        self.assertIsNone(got["shares_u"])
        self.assertIsNone(got["cost_u"])
        self.assertIsNone(got["fee_u"])
        self.assertIsNone(got["worst_u"])
        # Exactly at the signed-64 maximum is still a legal share count.
        each = (2 ** 63 - 1) // 4
        asks = [[p, 2 ** 63 - 1] for p in (1, 2, 3, 4)] + [[5, 12]]
        top = depth.fill(asks, 134, 0, 1, 2 ** 63 - 1)
        self.assertEqual(top["state"], "PARTIAL")
        self.assertEqual(top["shares_u"], 4 * each + 3)
        self.assertEqual(top["shares_u"], 2 ** 63 - 1)

    def test_rounded_after_fill_edge_gate_can_reject_what_precheck_allows(self):
        got = depth.fill([[500000000, 4]], 500000000, 1, 1, D, 520000002)
        self.assertEqual(got["state"], "ZERO")
        self.assertEqual(got["reason"], "insufficient_edge")
        self.assertEqual(got["cost_u"], 0)

    def test_no_float_or_linear_scaling_shortcut(self):
        asks = [[P, 8 * D], [P + 1, 4 * D]]
        got = depth.fill(asks, P, 0, 1, 600000000)
        # 8e9 at 0.5 and 4e9 at 0.500000001: fill exact at price, not float.
        self.assertEqual(got["cost_u"], 600000000)
        self.assertEqual(got["shares_u"], 1200000000)
        self.assertEqual(got["worst_u"], P)


if __name__ == "__main__":
    unittest.main()
