"""T06 synthetic counterexamples: target creation and bounded check windows."""
import copy
import unittest

import v8_book as bk
import v8_targets as tg
import v8_types as vt

D = 1_000_000_000
BASE = 1800000000000
START = BASE + 3600000
CONFIRMED = BASE - 1000
COND = "match-a"
LEFT = "left"
RIGHT = "right"
RUN = "demo-01"
ACK = BASE - 2000


def _market(start_ms=START, confirmed_ms=CONFIRMED, known_ms=BASE,
            revision=1, tokens=(LEFT, RIGHT), event="game-a",
            condition=COND, is_open=True, rules="two-outcome",
            min_u=D, rate_u=0, segment="demo", source="demo"):
    body = {"event": event, "condition": condition, "tokens": list(tokens),
            "segment": segment, "start_ms": start_ms,
            "confirmed_ms": confirmed_ms, "open": is_open, "rules": rules,
            "min_u": min_u, "rate_u": rate_u, "revision": revision}
    return {"v": 1, "run": RUN, "kind": "market", "source": source,
            "key": vt.make_key([condition, revision]), "src_ms": known_ms,
            "recv_ms": known_ms, "known_ms": known_ms, "body": body}


def _signal(token=LEFT, side="BUY", price_u=500000000, known_ms=BASE,
            src_ms=None, seq=41, verified=True, timing_only=False,
            event="game-a", condition=COND, wallet="wallet-a",
            cluster="cluster-a"):
    src = known_ms if src_ms is None else src_ms
    body = {"event": event, "condition": condition, "token": token,
            "wallet": wallet, "cluster": cluster, "side": side,
            "price_u": price_u, "qty_u": 1000000000, "chain": "chain-a",
            "block_hash": "block-a", "height": 10, "tx": "tx-1",
            "log_index": 0, "verified": verified,
            "timing_only": timing_only}
    return {"v": 1, "run": RUN, "kind": "trade", "source": "tape",
            "key": vt.make_key(["chain-a", "tx-1", 0]), "src_ms": src,
            "recv_ms": known_ms, "known_ms": known_ms, "body": body,
            "seq": seq}


def _notice(token, stage, at_ms):
    return {"condition": COND, "token": token, "stage": stage, "at_ms": at_ms}


def _book_msg(token=LEFT, exchange_ms=BASE, seq=7, book_seq=1, epoch="e1",
              asks=None, bids=None, complete=True, known_ms=None,
              source="demo"):
    known = exchange_ms if known_ms is None else known_ms
    body = {"condition": COND, "token": token, "epoch": epoch,
            "book_seq": book_seq, "exchange_ms": exchange_ms,
            "asks": [[500000000, 8000000000]] if asks is None else asks,
            "bids": [[490000000, 8000000000]] if bids is None else bids,
            "complete": complete}
    return {"v": 1, "run": RUN, "kind": "book", "source": source,
            "key": vt.make_key([COND, token, epoch, book_seq]),
            "src_ms": exchange_ms, "recv_ms": known, "known_ms": known,
            "body": body, "seq": seq}


def _state(start_ms=START, confirmed_ms=CONFIRMED, market_known=BASE,
           book_exchange=BASE, book_known=None, asks=None, tokens=(LEFT, RIGHT),
           token=LEFT):
    state = {}
    for side in tokens:
        state = bk.step(state, _notice(side, "planned", ACK - 2000))
        state = bk.step(state, _notice(side, "requested", ACK - 1000))
        state = bk.step(state, _notice(side, "ack", ACK))
    state = bk.step(state, _market(start_ms=start_ms,
                                 confirmed_ms=confirmed_ms,
                                 known_ms=market_known, tokens=tokens))
    state = bk.step(state, _book_msg(token=token, exchange_ms=book_exchange,
                                     known_ms=book_known, asks=asks))
    return state


def _market_targets(start_ms=START, confirmed_ms=CONFIRMED):
    return tg.plan("market", _market(start_ms=start_ms,
                                    confirmed_ms=confirmed_ms), None, None)


class PlanTests(unittest.TestCase):
    def test_market_plan_creates_both_sides_at_zero_horizon(self):
        targets = tg.plan("market", _market(), None, 500000000)
        self.assertEqual(len(targets), 2)
        self.assertEqual({t["token"] for t in targets}, {LEFT, RIGHT})
        for target in targets:
            self.assertEqual(target["lane"], "market")
            self.assertEqual(target["horizon_ms"], 0)
            self.assertEqual(target["trigger_ms"], START - 1800000)
            self.assertEqual(target["due_ms"], target["trigger_ms"])
            self.assertEqual(target["stop_ms"], min(target["due_ms"] + 1500,
                                                    START - 60000))
            self.assertIsNone(target["signal"])
            self.assertEqual(target["ref_u"], 500000000)
            self.assertEqual(target["run"], RUN)
            self.assertEqual(target["event"], "game-a")
            self.assertEqual(target["condition"], COND)
            self.assertEqual(target["segment"], "demo")

    def test_market_plan_accepts_catalog_entry_without_envelope(self):
        entry = dict(_market()["body"], run=RUN, known_ms=BASE, source="demo")
        targets = tg.plan("market", entry, None, None)
        self.assertEqual(len(targets), 2)
        self.assertIsNone(targets[0]["ref_u"])
        self.assertEqual(targets[0]["trigger_ms"], START - 1800000)

    def test_copy_plan_creates_five_horizons_sorted_by_due_then_target(self):
        targets = tg.plan("copy", _market(), _signal(), 500000000)
        self.assertEqual([t["horizon_ms"] for t in targets],
                         [0, 5000, 15000, 30000, 60000])
        self.assertEqual([t["due_ms"] for t in targets],
                         [BASE, BASE + 5000, BASE + 15000, BASE + 30000,
                          BASE + 60000])
        self.assertEqual(targets, sorted(targets,
                                         key=lambda t: (t["due_ms"], t["target"])))
        for target in targets:
            self.assertEqual(target["lane"], "copy")
            self.assertEqual(target["token"], LEFT)
            self.assertEqual(target["signal"], 41)
            self.assertEqual(target["ref_u"], 500000000)
            self.assertEqual(target["trigger_ms"], BASE)
            self.assertEqual(target["due_ms"], target["trigger_ms"] + target["horizon_ms"])
            self.assertEqual(target["stop_ms"], target["due_ms"] + 1500)
        self.assertEqual(len({t["target"] for t in targets}), 5)
        self.assertEqual(len({t["target"] for t in targets + _market_targets()}), 7)

    def test_target_key_is_the_contract_tuple_make_key(self):
        for target in tg.plan("copy", _market(), _signal(), 500000000):
            expected = vt.make_key([RUN, "copy", "game-a", COND, LEFT, 41,
                                    target["horizon_ms"], target["trigger_ms"]])
            self.assertEqual(target["target"], expected)
            self.assertEqual(set(target), {
                "run", "target", "lane", "event", "condition", "token",
                "signal", "trigger_ms", "due_ms", "stop_ms", "horizon_ms",
                "ref_u", "segment"})

    def test_copy_trigger_is_the_maximum_of_signal_market_and_confirmed_clock(self):
        for signal_known, market_known, confirmed in (
                (BASE + 2000, BASE, CONFIRMED),
                (BASE, BASE + 1000, CONFIRMED),
                (BASE, BASE, BASE + 500)):
            with self.subTest(signal_known=signal_known,
                              market_known=market_known, confirmed=confirmed):
                signal = _signal(known_ms=signal_known, src_ms=signal_known - 1000)
                market = _market(known_ms=market_known, confirmed_ms=confirmed)
                got = tg.plan("copy", market, signal, 500000000)
                expected = max(signal_known, market_known, confirmed)
                self.assertTrue(got)
                self.assertEqual({t["trigger_ms"] for t in got}, {expected})

    def test_copy_ref_is_source_price_and_a_different_ref_is_refused(self):
        signal = _signal(price_u=515000000)
        got = tg.plan("copy", _market(), signal, 515000000)
        self.assertTrue(got)
        self.assertEqual({t["ref_u"] for t in got}, {515000000})
        with self.assertRaises(ValueError):
            tg.plan("copy", _market(), signal, 500000000)

    def test_copy_plan_refuses_side_timing_verified_visibility_windows(self):
        bads = [dict(side="SELL"), dict(timing_only=True),
                dict(verified=False), dict(known_ms=BASE, src_ms=BASE - 12001),
                dict(token="other"), dict(event="game-b"),
                dict(condition="another-condition")]
        for change in bads:
            with self.subTest(change=change):
                self.assertEqual(tg.plan("copy", _market(), _signal(**change),
                                         change.get("price_u", 500000000)), [])
    def test_12000ms_visibility_and_trigger_boundary_is_inclusive(self):
        signal = _signal(known_ms=BASE, src_ms=BASE - 12000)
        got = tg.plan("copy", _market(), signal, 500000000)
        self.assertEqual(len(got), 5)
        late = _signal(known_ms=BASE + 1, src_ms=BASE - 12000)
        self.assertEqual(tg.plan("copy", _market(), late, 500000000), [])
        # trigger later than visible signal by more than 12s also refuses.
        delayed_market = _market(known_ms=BASE + 12001)
        signal = _signal(known_ms=BASE, src_ms=BASE)
        self.assertEqual(tg.plan("copy", delayed_market, signal, 500000000), [])

    def test_plan_validates_lane_and_required_shape(self):
        with self.assertRaises(ValueError):
            tg.plan("other", _market(), None, None)
        with self.assertRaises(ValueError):
            tg.plan("copy", _market(), None, None)
        broken = {"event": "game-a", "condition": COND, "tokens": [LEFT],
                  "start_ms": START, "confirmed_ms": CONFIRMED}
        with self.assertRaises(ValueError):
            tg.plan("market", broken, None, None)

    def test_plan_does_not_mutate_inputs_and_returns_fresh_dicts(self):
        market = _market()
        signal = _signal()
        before = copy.deepcopy((market, signal))
        first = tg.plan("copy", market, signal, 500000000)
        second = tg.plan("copy", market, signal, 500000000)
        self.assertEqual((market, signal), before)
        self.assertEqual(first, second)
        self.assertIsNot(first[0], second[0])
        first[0]["ref_u"] = 1
        self.assertEqual(second[0]["ref_u"], 500000000)

    def test_stop_is_clipped_by_sixty_seconds_before_start(self):
        start = BASE + 62000
        targets = tg.plan("copy", _market(start_ms=start), _signal(), 500000000)
        by_h = {t["horizon_ms"]: t for t in targets}
        self.assertEqual(by_h[5000]["due_ms"], BASE + 5000)
        self.assertEqual(by_h[5000]["stop_ms"], start - 60000)
        self.assertLess(by_h[5000]["stop_ms"], by_h[5000]["due_ms"])
        self.assertEqual(by_h[0]["stop_ms"], BASE + 1500)
        self.assertEqual(by_h[30000]["stop_ms"], start - 60000)


class AdvanceTests(unittest.TestCase):
    def _copy_target(self, horizon=5000, **kwargs):
        targets = tg.plan("copy", _market(**kwargs), _signal(), 500000000)
        return next(t for t in targets if t["horizon_ms"] == horizon)

    def test_before_due_is_wait_and_due_is_visible(self):
        target = self._copy_target(5000)
        state = _state(book_exchange=BASE + 5000)
        self.assertEqual(tg.advance(target, state, target["due_ms"] - 1), "WAIT")
        got = tg.advance(target, state, target["due_ms"])
        self.assertEqual(got["status"], "OK")
        self.assertEqual(got["reason"], "ok")
        self.assertEqual(got["check_ms"], target["due_ms"])
        self.assertEqual(got["book_seq_ref"], 7)
        self.assertEqual(got["age_ms"], 0)
        self.assertEqual(got["target"], target["target"])
        self.assertEqual(getattr(got, "coverage_ok", got.get("coverage_ok")), 1)

    def test_five_second_target_4999_wait_5000_takeable(self):
        target = self._copy_target(5000)
        # No book has arrived by 4999; the same untouched state only gets one at 5000.
        state_early = _state(book_exchange=BASE + 5000, book_known=BASE + 5000)
        self.assertEqual(tg.advance(target, state_early, BASE + 4999), "WAIT")
        got = tg.advance(target, state_early, BASE + 5000)
        self.assertIsInstance(got, dict)
        self.assertEqual(got["status"], "OK")

    def test_6500ms_is_too_late_and_6499_is_still_waiting(self):
        target = self._copy_target(5000)
        self.assertEqual(target["stop_ms"], BASE + 6500)
        # The book first becomes visible exactly at the stop boundary.
        state = _state(book_exchange=BASE + 6500, book_known=BASE + 6500)
        self.assertEqual(tg.advance(target, state, BASE + 6499), "WAIT")
        late = tg.advance(target, state, BASE + 6500)
        self.assertEqual(late["status"], "MISSING")
        self.assertEqual(late["reason"], "late_check")
        self.assertEqual(late["check_ms"], BASE + 6500)
        self.assertEqual(late["flags"], ["late_check"])
        self.assertIsNone(late["book_seq_ref"])
        self.assertIsNone(late["age_ms"])

    def test_a_later_cheaper_book_cannot_replace_the_first_qualified_quote(self):
        target = self._copy_target(5000)
        first_state = _state(book_exchange=BASE + 5000)
        first = tg.advance(target, first_state, BASE + 5000)
        self.assertEqual(first["status"], "OK")
        self.assertEqual(first["age_ms"], 0)
        locked_state = dict(first_state)
        locked_state["quotes"] = {target["target"]: first}
        cheaper_state = _state(book_exchange=BASE + 6000,
                               asks=[[400000000, 8000000000]])
        cheaper_state["quotes"] = {target["target"]: first}
        got = tg.advance(target, cheaper_state, BASE + 6000)
        self.assertEqual(got, first)
        self.assertEqual(got["age_ms"], 0)

    def test_missing_book_waits_until_stop_then_final_missing_reason(self):
        target = self._copy_target(5000)
        empty = {}
        self.assertEqual(tg.advance(target, empty, target["due_ms"]), "WAIT")
        self.assertEqual(tg.advance(target, empty, target["stop_ms"] - 1), "WAIT")
        final = tg.advance(target, empty, target["stop_ms"])
        self.assertEqual(final["status"], "MISSING")
        self.assertEqual(final["reason"], "subscription_unknown")
        self.assertEqual(final["flags"], ["subscription_unknown", "late_check"])

    def test_invalid_book_waits_and_expires_with_that_missing_reason(self):
        target = self._copy_target(5000)
        state = _state(book_exchange=BASE + 5000,
                       asks=[[500000000, D], [500000000, D]])
        self.assertEqual(tg.advance(target, state, BASE + 5000), "WAIT")
        final = tg.advance(target, state, target["stop_ms"])
        self.assertEqual(final["status"], "MISSING")
        self.assertEqual(final["reason"], "invalid_book")

    def test_empty_asks_valid_book_terminates_zero_not_missing(self):
        target = self._copy_target(5000)
        state = _state(book_exchange=BASE + 5000, asks=[])
        got = tg.advance(target, state, BASE + 5000)
        self.assertEqual(got["status"], "ZERO")
        self.assertEqual(got["reason"], "empty_asks")
        self.assertEqual(got["book_seq_ref"], 7)
        self.assertEqual(got["age_ms"], 0)

    def test_exact_sixty_seconds_before_start_is_too_close(self):
        start = BASE + 120000
        target = self._copy_target(60000, start_ms=start)
        self.assertEqual(target["due_ms"], start - 60000)
        self.assertEqual(target["stop_ms"], start - 60000)
        state = _state(start_ms=start, book_exchange=start - 60000)
        got = tg.advance(target, state, start - 60000)
        self.assertEqual(got["status"], "MISSING")
        self.assertEqual(got["reason"], "too_close")
        self.assertEqual(got["flags"], ["too_close"])

    def test_stop_clipped_by_sixty_second_rule_accepts_stop_minus_one(self):
        start = BASE + 66000
        target = self._copy_target(5000, start_ms=start)
        self.assertEqual(target["stop_ms"], start - 60000)
        state = _state(start_ms=start, book_exchange=start - 60001,
                       book_known=start - 60001)
        got = tg.advance(target, state, target["stop_ms"] - 1)
        self.assertEqual(got["status"], "OK")
        expired = tg.advance(target, state, target["stop_ms"])
        self.assertEqual(expired["status"], "MISSING")
        self.assertEqual(expired["reason"], "too_close")

    def test_empty_window_clipped_below_due_terminalises_at_stop(self):
        target = self._copy_target(60000, start_ms=BASE + 90000)
        self.assertEqual(target["due_ms"], BASE + 60000)
        self.assertEqual(target["stop_ms"], BASE + 30000)
        for state in ({}, _state(start_ms=BASE + 90000,
                                 book_exchange=BASE + 30000)):
            with self.subTest(has_book=bool(state)):
                self.assertEqual(tg.advance(target, state, BASE + 29999), "WAIT")
                got = tg.advance(target, state, BASE + 30000)
                self.assertEqual(got["status"], "MISSING")
                self.assertEqual(got["reason"], "too_close")
                self.assertEqual(got["flags"], ["too_close"])
                self.assertEqual(tg.advance(target, state, BASE + 59999)["reason"],
                                 "too_close")
        self.assertEqual(tg.advance(target, {}, BASE + 30000)["check_ms"],
                         BASE + 30000)

    def test_stop_before_start_clip_still_expires_late_check(self):
        start = BASE + 100000
        target = self._copy_target(5000, start_ms=start)
        self.assertEqual(target["stop_ms"], BASE + 6500)
        state = _state(start_ms=start, book_exchange=BASE + 6000)
        got = tg.advance(target, state, target["stop_ms"])
        self.assertEqual(got["status"], "MISSING")
        self.assertEqual(got["reason"], "late_check")

    def test_copy_exchange_before_trigger_is_not_usable_but_market_can_use_it(self):
        copy_target = self._copy_target(0)
        state = _state(book_exchange=BASE - 1000)
        self.assertEqual(tg.advance(copy_target, state, copy_target["due_ms"]),
                         "WAIT")
        market_target = next(t for t in _market_targets() if t["token"] == LEFT)
        market_state = _state(book_exchange=market_target["due_ms"],
                              book_known=market_target["due_ms"])
        got = tg.advance(market_target, market_state, market_target["due_ms"])
        self.assertEqual(got["status"], "OK")

    def test_advance_does_not_mutate_state_or_include_internal_flags(self):
        target = self._copy_target(5000)
        state = _state(book_exchange=BASE + 5000)
        before = copy.deepcopy(state)
        got = tg.advance(target, state, target["due_ms"])
        self.assertEqual(state, before)
        self.assertEqual(set(got), {"target", "status", "reason",
                                    "book_seq_ref", "check_ms", "age_ms",
                                    "flags", "coverage_ok"})

    def test_advance_validates_time_and_target_consistency(self):
        target = self._copy_target(5000)
        with self.assertRaises(ValueError):
            tg.advance(target, {}, -1)
        with self.assertRaises(ValueError):
            tg.advance(target, {}, "now")
        bad = dict(target, due_ms=target["due_ms"] + 1)
        with self.assertRaises(ValueError):
            tg.advance(bad, {}, target["due_ms"])


if __name__ == "__main__":
    unittest.main()
