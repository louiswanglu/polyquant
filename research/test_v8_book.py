"""T04 synthetic counterexamples: subscription state and isolated book cache."""
import copy
import json
from pathlib import Path
import unittest

import v8_book as bk
import v8_types as vt

D = 1_000_000_000
BASE = 1800000000000
START = BASE + 3600000
PLANNED = BASE - 5000
REQUESTED = BASE - 4000
ACK = BASE - 3000
CONFIRMED = BASE - 8000
COND = "match-a"
TOKEN = "left"
ROOT = Path(__file__).resolve().parent.parent
DEMO = json.loads((ROOT / "docs" / "v8" / "05-demo-input.json").read_text(encoding="utf-8"))


def _notice(condition=COND, token=TOKEN, stage="ack", at_ms=ACK):
    return {"condition": condition, "token": token, "stage": stage,
            "at_ms": at_ms}


def _market(condition=COND, confirmed_ms=CONFIRMED, start_ms=START,
            revision=1, known_ms=CONFIRMED, event="game-a"):
    body = {"event": event, "condition": condition,
            "tokens": ["left", "right"], "segment": "demo",
            "start_ms": start_ms, "confirmed_ms": confirmed_ms,
            "open": True, "rules": "two-outcome", "min_u": D,
            "rate_u": 0, "revision": revision}
    return {"v": 1, "run": "demo-01", "kind": "market", "source": "demo",
            "key": vt.make_key([condition, revision]), "src_ms": known_ms,
            "recv_ms": known_ms, "known_ms": known_ms, "body": body}


def _book(book_seq=1, epoch="e1", exchange_ms=BASE, recv_ms=None,
          known_ms=None, src_ms=None, asks=None, bids=None, complete=True,
          condition=COND, token=TOKEN, source="demo", seq=None):
    recv = exchange_ms if recv_ms is None else recv_ms
    known = recv if known_ms is None else known_ms
    src = exchange_ms if src_ms is None else src_ms
    body = {"condition": condition, "token": token, "epoch": epoch,
            "book_seq": book_seq, "exchange_ms": exchange_ms,
            "asks": [[500000000, 8000000000]] if asks is None else asks,
            "bids": [[490000000, 8000000000]] if bids is None else bids,
            "complete": complete}
    msg = {"v": 1, "run": "demo-01", "kind": "book", "source": source,
           "key": vt.make_key([condition, token, epoch, book_seq]),
           "src_ms": src, "recv_ms": recv, "known_ms": known, "body": body}
    if seq is not None:
        msg["seq"] = seq
    return msg


def _target(condition=COND, token=TOKEN):
    return {"run": "demo-01", "target": "target-1", "lane": "market",
            "event": "game-a", "condition": condition, "token": token,
            "signal": None, "trigger_ms": BASE, "due_ms": BASE,
            "stop_ms": BASE + 1500, "horizon_ms": 0,
            "ref_u": None, "segment": "demo"}


def _advance(state, *messages):
    for msg in messages:
        state = bk.step(state, msg)
    return state


def _context(**changes):
    state = _advance({}, _notice(stage="planned", at_ms=PLANNED),
                     _notice(stage="requested", at_ms=REQUESTED),
                     _notice(stage="ack", at_ms=ACK), _market(**changes))
    return state


class SubscriptionTests(unittest.TestCase):
    def test_no_subscription_evidence_is_not_assumed_not_requested(self):
        got = bk.inspect_book({}, _target(), BASE)
        self.assertEqual(got, {"status": "MISSING",
                               "reason": "subscription_unknown",
                               "flags": ["subscription_unknown"],
                               "book_seq_ref": None, "age_ms": None})

    def test_step_returns_a_new_state_and_never_mutates_its_input(self):
        empty = {}
        one = bk.step(empty, _notice(stage="planned", at_ms=PLANNED))
        self.assertEqual(empty, {})
        snapshot = copy.deepcopy(one)
        two = bk.step(one, _notice(stage="requested", at_ms=REQUESTED))
        self.assertEqual(one, snapshot)
        self.assertNotEqual(two, one)
        taken = copy.deepcopy(two)
        bk.inspect_book(two, _target(), REQUESTED)
        self.assertEqual(two, taken)

    def test_planned_and_requested_without_ack_is_pending(self):
        state = _advance({}, _notice(stage="planned", at_ms=PLANNED))
        self.assertEqual(bk.inspect_book(state, _target(), BASE)["reason"],
                         "not_requested")
        state = _advance(state, _notice(stage="requested", at_ms=REQUESTED))
        self.assertEqual(bk.inspect_book(state, _target(), REQUESTED - 1)["reason"],
                         "not_requested")
        self.assertEqual(bk.inspect_book(state, _target(), REQUESTED)["reason"],
                         "pending_ack")
        self.assertEqual(bk.inspect_book(state, _target(), BASE)["reason"],
                         "pending_ack")

    def test_ack_is_visible_at_its_millisecond_not_one_before(self):
        state = _advance(_context(), _book(exchange_ms=ACK - 1000,
                                           recv_ms=ACK, known_ms=ACK))
        before = bk.inspect_book(state, _target(), ACK - 1)
        self.assertEqual(before["status"], "MISSING")
        self.assertEqual(before["reason"], "pending_ack")
        self.assertEqual(before["flags"], ["pending_ack"])
        at = bk.inspect_book(state, _target(), ACK)
        self.assertEqual(at["status"], "OK")
        self.assertEqual(at["age_ms"], 1000)

    def test_ack_without_book_is_absent_not_zero(self):
        state = _context()
        got = bk.inspect_book(state, _target(), BASE)
        self.assertEqual(got["status"], "MISSING")
        self.assertEqual(got["reason"], "absent")
        self.assertEqual(got["flags"], ["absent"])
        self.assertIsNone(got["book_seq_ref"])
        self.assertIsNone(got["age_ms"])

    def test_stage_order_and_notice_shape_are_validated(self):
        state = _advance({}, _notice(stage="planned", at_ms=PLANNED))
        with self.assertRaises(ValueError):
            bk.step(state, _notice(stage="requested", at_ms=PLANNED - 1))
        with self.assertRaises(ValueError):
            bk.step(_advance({}, _notice(stage="requested", at_ms=REQUESTED)),
                    _notice(stage="ack", at_ms=REQUESTED - 1))
        for bad in [None, {}, {"condition": COND},
                    dict(_notice(), stage="cancel"),
                    dict(_notice(), at_ms=-1), dict(_notice(), at_ms=True),
                    dict(_notice(), at_ms="1"), dict(_notice(), extra=1),
                    dict(_notice(), condition=""), dict(_notice(), token=1)]:
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                bk.step({}, bad)

    def test_duplicate_notice_is_idempotent_and_other_asset_is_isolated(self):
        state = _context()
        again = bk.step(state, _notice(stage="ack", at_ms=ACK))
        self.assertEqual(again, state)
        other = bk.inspect_book(state, _target(token="right"), BASE)
        self.assertEqual(other["reason"], "subscription_unknown")
        self.assertEqual(bk.inspect_book(state, _target(), BASE)["reason"], "absent")


class BookValidityTests(unittest.TestCase):
    def test_valid_book_reports_ok_and_message_seq_reference(self):
        state = _advance(_context(), _book(book_seq=1, seq=73))
        got = bk.inspect_book(state, _target(), BASE)
        self.assertEqual(set(got), {"status", "reason", "flags",
                                    "book_seq_ref", "age_ms"})
        self.assertEqual(got["status"], "OK")
        self.assertEqual(got["reason"], "ok")
        self.assertEqual(got["flags"], [])
        self.assertEqual(got["book_seq_ref"], 73)
        self.assertEqual(got["age_ms"], 0)

    def test_age_1500_is_usable_and_1501_is_stale(self):
        state = _advance(_context(), _book())
        at_limit = bk.inspect_book(state, _target(), BASE + 1500)
        self.assertEqual(at_limit["status"], "OK")
        self.assertEqual(at_limit["age_ms"], 1500)
        too_old = bk.inspect_book(state, _target(), BASE + 1501)
        self.assertEqual(too_old["status"], "MISSING")
        self.assertEqual(too_old["reason"], "stale")
        self.assertEqual(too_old["flags"], ["stale"])
        self.assertEqual(too_old["age_ms"], 1501)

    def test_book_cannot_be_seen_before_its_known_time(self):
        state = _advance(_context(), _book())
        got = bk.inspect_book(state, _target(), BASE - 1)
        self.assertEqual(got["status"], "MISSING")
        self.assertEqual(got["reason"], "clock")
        self.assertIsNone(got["age_ms"])

    def test_exchange_after_recv_is_clock_even_with_valid_envelope(self):
        msg = _book(exchange_ms=BASE + 100, src_ms=BASE, recv_ms=BASE + 50,
                    known_ms=BASE + 200)
        self.assertTrue(vt.validate(msg)["ok"])
        state = _advance(_context(), msg)
        got = bk.inspect_book(state, _target(), BASE + 200)
        self.assertEqual(got["status"], "MISSING")
        self.assertEqual(got["reason"], "clock")

    def test_book_one_ms_before_market_confirmation_is_refused(self):
        state = _advance(_context(confirmed_ms=BASE),
                         _book(exchange_ms=BASE - 1, recv_ms=BASE, known_ms=BASE))
        got = bk.inspect_book(state, _target(), BASE)
        self.assertEqual(got["status"], "MISSING")
        self.assertEqual(got["reason"], "before_confirmation")
        self.assertEqual(got["flags"], ["before_confirmation"])
        good = _advance(_context(confirmed_ms=BASE), _book())
        self.assertEqual(bk.inspect_book(good, _target(), BASE)["status"], "OK")

    def test_no_market_confirmation_context_never_marks_book_usable(self):
        state = _advance({}, _notice(stage="planned", at_ms=PLANNED),
                         _notice(stage="requested", at_ms=REQUESTED),
                         _notice(stage="ack", at_ms=ACK), _book())
        got = bk.inspect_book(state, _target(), BASE)
        self.assertEqual(got["status"], "MISSING")
        self.assertEqual(got["reason"], "before_confirmation")

    def test_duplicate_same_epoch_seq_and_body_is_idempotent(self):
        state = _advance(_context(), _book(seq=7))
        again = _advance(state, _book(seq=8, known_ms=BASE + 10))
        self.assertEqual(again, state)
        self.assertEqual(bk.inspect_book(again, _target(), BASE)["book_seq_ref"], 7)

    def test_same_epoch_seq_requires_next_integer(self):
        state = _advance(_context(), _book(book_seq=1, seq=7))
        state = _advance(state, _book(book_seq=2, exchange_ms=BASE + 100,
                                       seq=8))
        self.assertEqual(bk.inspect_book(state, _target(), BASE + 100)["status"],
                         "OK")
        gap = _advance(state, _book(book_seq=4, exchange_ms=BASE + 200, seq=9))
        got = bk.inspect_book(gap, _target(), BASE + 200)
        self.assertEqual(got["status"], "MISSING")
        self.assertEqual(got["reason"], "gap")
        self.assertIsNone(got["book_seq_ref"])
        self.assertIsNone(got["age_ms"])

    def test_gap_does_not_recover_from_an_old_snapshot_or_same_epoch(self):
        state = _advance(_context(), _book(book_seq=1, seq=7))
        gap = _advance(state, _book(book_seq=3, exchange_ms=BASE + 100, seq=8))
        self.assertEqual(bk.inspect_book(gap, _target(), BASE + 100)["reason"],
                         "gap")
        more = _advance(gap, _book(book_seq=4, exchange_ms=BASE + 200, seq=9))
        self.assertEqual(bk.inspect_book(more, _target(), BASE + 200)["reason"],
                         "gap")
        back = _advance(more, _book(book_seq=1, exchange_ms=BASE + 200, seq=10))
        self.assertEqual(bk.inspect_book(back, _target(), BASE + 200)["reason"],
                         "gap")

    def test_new_epoch_complete_book_resynchronizes_and_continues(self):
        gap = _advance(_context(), _book(book_seq=1, seq=7),
                       _book(book_seq=3, exchange_ms=BASE + 100, seq=8))
        reset = _advance(gap, _book(epoch="e2", book_seq=1,
                                    exchange_ms=BASE + 200, seq=9))
        at = bk.inspect_book(reset, _target(), BASE + 200)
        self.assertEqual(at["status"], "OK")
        self.assertEqual(at["book_seq_ref"], 9)
        self.assertEqual(at["age_ms"], 0)
        state = _advance(reset, _book(epoch="e2", book_seq=2,
                                      exchange_ms=BASE + 300, seq=10))
        self.assertEqual(bk.inspect_book(state, _target(), BASE + 300)["status"],
                         "OK")

    def test_same_seq_with_only_complete_changed_is_not_a_duplicate(self):
        state = _advance(_context(), _book(seq=7))
        changed = _advance(state, _book(complete=False, seq=8))
        got = bk.inspect_book(changed, _target(), BASE)
        self.assertEqual(got["status"], "MISSING")
        self.assertEqual(got["reason"], "gap")
        self.assertIsNone(got["book_seq_ref"])
        self.assertIn("invalid_book", got["flags"])

    def test_clock_has_priority_over_gap_and_both_flags_survive(self):
        state = _advance(_context(), _book(book_seq=1, seq=7))
        out_of_order = _book(book_seq=4, exchange_ms=BASE + 100,
                             recv_ms=BASE + 50, src_ms=BASE + 40,
                             known_ms=BASE + 200)
        self.assertTrue(vt.validate(out_of_order)["ok"])
        out_of_order["seq"] = 8
        state = _advance(state, out_of_order)
        got = bk.inspect_book(state, _target(), BASE + 200)
        self.assertEqual(got["status"], "MISSING")
        self.assertEqual(got["reason"], "clock")
        self.assertEqual(got["flags"], ["clock", "gap"])

    def test_flags_keep_before_confirmation_and_stale_together(self):
        state = _advance(_context(confirmed_ms=BASE + 1), _book())
        got = bk.inspect_book(state, _target(), BASE + 1501)
        self.assertEqual(got["status"], "MISSING")
        self.assertEqual(got["reason"], "before_confirmation")
        self.assertEqual(got["flags"], ["before_confirmation", "stale"])
        self.assertEqual(got["age_ms"], 1501)

    def test_market_confirmation_overrides_weaker_target_confirmation(self):
        state = _advance(_context(confirmed_ms=BASE + 100), _book())
        target = dict(_target(), confirmed_ms=BASE - 1)
        got = bk.inspect_book(state, target, BASE)
        self.assertEqual(got["status"], "MISSING")
        self.assertEqual(got["reason"], "before_confirmation")

    def test_target_confirmation_is_only_a_fallback_when_no_market_exists(self):
        state = _advance({}, _notice(stage="planned", at_ms=PLANNED),
                         _notice(stage="requested", at_ms=REQUESTED),
                         _notice(stage="ack", at_ms=ACK), _book())
        self.assertEqual(bk.inspect_book(state, _target(), BASE)["reason"],
                         "before_confirmation")
        with_target = dict(_target(), confirmed_ms=BASE)
        self.assertEqual(bk.inspect_book(state, with_target, BASE)["status"],
                         "OK")

    def test_invalid_epoch_cannot_recover_with_same_epoch_or_same_key(self):
        state = _advance(_context(), _book())
        invalid = _advance(state, _book(epoch="e2", book_seq=1,
                                        complete=False, seq=8))
        self.assertEqual(bk.inspect_book(invalid, _target(), BASE)["status"],
                         "MISSING")
        same_key = _advance(invalid, _book(epoch="e2", book_seq=1,
                                           complete=True, exchange_ms=BASE + 100,
                                           seq=9))
        self.assertEqual(bk.inspect_book(same_key, _target(), BASE + 100)["reason"],
                         "invalid_book")
        next_seq = _advance(same_key, _book(epoch="e2", book_seq=2,
                                            exchange_ms=BASE + 200, seq=10))
        self.assertEqual(bk.inspect_book(next_seq, _target(), BASE + 200)["reason"],
                         "invalid_book")
        reset = _advance(next_seq, _book(epoch="e3", exchange_ms=BASE + 300,
                                         seq=11))
        self.assertEqual(bk.inspect_book(reset, _target(), BASE + 300)["status"],
                         "OK")

    def test_repeated_invalid_frame_does_not_change_state(self):
        state = _advance(_context(), _book())
        invalid = _advance(state, _book(epoch="e2", complete=False, seq=8))
        again = _advance(invalid, _book(epoch="e2", complete=False,
                                        known_ms=BASE + 10, seq=9))
        self.assertEqual(again, invalid)

    def test_out_of_order_lower_seq_invalidates_current_book(self):
        state = _advance(_context(), _book(book_seq=2, seq=7))
        bad = _advance(state, _book(book_seq=1, exchange_ms=BASE + 100, seq=8))
        self.assertEqual(bk.inspect_book(bad, _target(), BASE + 100)["reason"],
                         "gap")

    def test_same_seq_with_changed_body_is_refused(self):
        state = _advance(_context(), _book(seq=7))
        changed = _book(asks=[[500000001, 8000000000]], seq=8)
        got_state = _advance(state, changed)
        got = bk.inspect_book(got_state, _target(), BASE)
        self.assertEqual(got["status"], "MISSING")
        self.assertIn(got["reason"], ("identity_unknown", "gap"))
        resync = _advance(got_state, _book(epoch="e2", seq=9))
        self.assertEqual(bk.inspect_book(resync, _target(), BASE)["status"], "OK")

    def test_incomplete_book_invalidates_and_cannot_be_used(self):
        state = _advance(_context(), _book())
        partial = _advance(state, _book(book_seq=2, complete=False, seq=8))
        self.assertEqual(bk.inspect_book(partial, _target(), BASE)["reason"],
                         "invalid_book")
        same_epoch = _advance(partial, _book(book_seq=3, exchange_ms=BASE + 100,
                                             seq=9))
        self.assertEqual(bk.inspect_book(same_epoch, _target(), BASE + 100)["reason"],
                         "invalid_book")
        reset = _advance(same_epoch, _book(epoch="e2", seq=10))
        self.assertEqual(bk.inspect_book(reset, _target(), BASE)["status"], "OK")

    def test_bad_levels_are_invalid_book_and_bad_tail_is_never_ignored(self):
        bads = [
            [[500000000, 10], [500000000, 20]],
            [[510000000, 10], [500000000, 20]],
            [[0, 10]], [[D, 10]], [[500000000, 0]],
        ]
        for asks in bads:
            with self.subTest(asks=asks):
                self.assertTrue(vt.validate(_book(asks=asks))["ok"])
                state = _advance(_context(), _book(asks=asks))
                self.assertEqual(bk.inspect_book(state, _target(), BASE)["reason"],
                                 "invalid_book")
        crossed = _book(asks=[[490000000, 100]], bids=[[500000000, 100]])
        self.assertTrue(vt.validate(crossed)["ok"])
        state = _advance(_context(), crossed)
        self.assertEqual(bk.inspect_book(state, _target(), BASE)["reason"],
                         "invalid_book")
        for bids in ([[490000000, 1], [500000000, 1]],
                     [[490000000, 1], [490000000, 1]]):
            state = _advance(_context(), _book(bids=bids))
            self.assertEqual(bk.inspect_book(state, _target(), BASE)["reason"],
                             "invalid_book")

    def test_empty_asks_is_valid_zero_not_missing(self):
        state = _advance(_context(), _book(asks=[], bids=[], seq=7))
        got = bk.inspect_book(state, _target(), BASE)
        self.assertEqual(got["status"], "ZERO")
        self.assertEqual(got["reason"], "empty_asks")
        self.assertEqual(got["flags"], ["empty_asks"])
        self.assertEqual(got["book_seq_ref"], 7)
        self.assertEqual(got["age_ms"], 0)
        no_book = bk.inspect_book(_context(), _target(), BASE)
        self.assertEqual(no_book["status"], "MISSING")
        self.assertEqual(no_book["reason"], "absent")
        self.assertNotEqual(got, no_book)

    def test_cache_is_isolated_by_condition_and_token(self):
        state = _advance(_context(), _book(seq=7))
        self.assertEqual(bk.inspect_book(state, _target(token="right"), BASE)["reason"],
                         "subscription_unknown")
        self.assertEqual(
            bk.inspect_book(state, _target(condition="match-b"), BASE)["reason"],
            "subscription_unknown")
        other = _advance({}, _notice(stage="planned", at_ms=PLANNED),
                         _notice(stage="requested", at_ms=REQUESTED),
                         _notice(stage="ack", at_ms=ACK), _book(seq=8),
                         _market())
        self.assertEqual(bk.inspect_book(other, _target(), BASE)["status"], "OK")
        same_token_other_condition = _advance(
            state, _notice(condition="match-b", stage="planned", at_ms=PLANNED),
            _notice(condition="match-b", stage="requested", at_ms=REQUESTED),
            _notice(condition="match-b", stage="ack", at_ms=ACK),
            _market(condition="match-b"), _book(condition="match-b", seq=9))
        self.assertEqual(bk.inspect_book(same_token_other_condition,
                                         _target(condition="match-b"), BASE)["status"],
                         "OK")
        self.assertEqual(bk.inspect_book(same_token_other_condition,
                                         _target(), BASE)["status"], "OK")

    def test_wrong_condition_token_or_key_book_is_rejected(self):
        msg = _book()
        msg["body"]["token"] = "right"
        with self.assertRaises(ValueError):
            bk.step(_context(), msg)
        msg = _book()
        msg["key"] = vt.make_key([COND, TOKEN, "e1", 2])
        with self.assertRaises(ValueError):
            bk.step(_context(), msg)

    def test_valid_demo_inputs_produce_usable_books(self):
        state = _advance({}, *[{"condition": s["condition"], "token": s["token"],
                                "stage": stage,
                                "at_ms": s[{"planned": "planned_ms",
                                            "requested": "requested_ms",
                                            "ack": "ack_ms"}[stage]]}
                                for s in DEMO["manifest"]["subscriptions"]
                                for stage in ("planned", "requested", "ack")])
        state = _advance(state, *DEMO["messages"])
        for token in ("left", "right"):
            got = bk.inspect_book(state, _target(token=token), BASE)
            self.assertEqual(got["status"], "OK")
            self.assertEqual(got["age_ms"], 0)
            self.assertIsNone(got["book_seq_ref"])


if __name__ == "__main__":
    unittest.main()
