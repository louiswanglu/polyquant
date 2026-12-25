"""T07 synthetic counterexamples: first offline end-to-end V8 replay.

Only temporary SQLite databases and the checked-in synthetic demo input are used.
"""
import copy
import json
import os
import sqlite3
import tempfile
import unittest
from pathlib import Path

import v8_depth as vd
import v8_replay as vp
import v8_types as vt

ROOT = Path(__file__).resolve().parent.parent
DEMO = json.loads((ROOT / "docs" / "v8" / "05-demo-input.json").read_text(encoding="utf-8"))
D = 1_000_000_000
BASE = 1800000000000
BUDGETS = [100 * D, 200 * D, 500 * D, 1000 * D, 2500 * D, 5000 * D]
POLICIES = ["fixed-100", "fixed-200", "fixed-500", "fixed-1000",
            "fixed-2500", "fixed-5000"]
TARGET_FIELDS = {"run", "target", "lane", "event", "condition", "token",
                 "signal", "trigger_ms", "due_ms", "stop_ms", "horizon_ms",
                 "ref_u", "segment"}
QUOTE_FIELDS = {"target", "status", "reason", "book_seq_ref", "check_ms",
                "age_ms", "coverage_ok"}
FILL_FIELDS = {"target", "budget_u", "policy", "state", "cost_u", "fee_u",
               "shares_u", "worst_u", "reason"}


def _market_msg():
    return copy.deepcopy(DEMO["messages"][0])


def _book_msg(token, known_ms, exchange_ms=None, book_seq=1, epoch="a",
              asks=None, bids=None, complete=True):
    template = next(m for m in DEMO["messages"]
                    if m["kind"] == "book" and m["body"]["token"] == token)
    msg = copy.deepcopy(template)
    body = msg["body"]
    exchange = known_ms if exchange_ms is None else exchange_ms
    body["exchange_ms"] = exchange
    body["book_seq"] = book_seq
    body["epoch"] = epoch
    if asks is not None:
        body["asks"] = asks
    if bids is not None:
        body["bids"] = bids
    body["complete"] = complete
    msg["src_ms"] = exchange
    msg["recv_ms"] = known_ms
    msg["known_ms"] = known_ms
    msg["key"] = vt.make_key([body["condition"], token, epoch, book_seq])
    return msg


def _trade_msg(known_ms, src_ms=None, token="left", price_u=500000000,
               side="BUY", verified=True, timing_only=False, tx="tx-1"):
    source = known_ms - 1000 if src_ms is None else src_ms
    body = {"event": "game-a", "condition": "match-a", "token": token,
            "wallet": "wallet-a", "cluster": "cluster-a", "side": side,
            "price_u": price_u, "qty_u": D, "chain": "chain-a",
            "block_hash": "block-a", "height": 10, "tx": tx, "log_index": 0,
            "verified": verified, "timing_only": timing_only}
    return {"v": 1, "run": "demo-01", "kind": "trade", "source": "tape",
            "key": vt.make_key(["chain-a", tx, 0]), "src_ms": source,
            "recv_ms": known_ms, "known_ms": known_ms, "body": body}


def _manifest(lane="market", asof=None):
    manifest = copy.deepcopy(DEMO["manifest"])
    manifest["lane"] = lane
    if asof is not None:
        manifest["asof_ms"] = asof
    return manifest


class ReplayCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = os.path.join(self.tmp.name, "v8-replay.sqlite3")

    def run_replay(self, messages, manifest):
        return vp.run(copy.deepcopy(messages), copy.deepcopy(manifest),
                      self.path)

    def rows(self, sql, args=()):
        conn = sqlite3.connect(self.path)
        conn.row_factory = sqlite3.Row
        try:
            return [dict(row) for row in conn.execute(sql, args).fetchall()]
        finally:
            conn.close()

    def count(self, table):
        return self.rows("SELECT count(*) AS n FROM " + table)[0]["n"]


class WalkthroughTests(ReplayCase):
    def _walkthrough(self):
        return self.run_replay(DEMO["messages"], DEMO["manifest"])

    def test_design_walkthrough_answers_exactly(self):
        got = self._walkthrough()
        self.assertEqual(set(got), {"targets", "quotes", "fills", "faults"})
        self.assertEqual(got["faults"], [])
        targets = got["targets"]
        self.assertEqual(len(targets), 2)
        self.assertEqual([t["token"] for t in targets], ["left", "right"])
        by_token = {t["token"]: t for t in targets}
        for t in targets:
            self.assertEqual(set(t), TARGET_FIELDS)
            self.assertEqual(t["lane"], "market")
            self.assertEqual(t["run"], "demo-01")
            self.assertEqual(t["event"], "game-a")
            self.assertEqual(t["condition"], "match-a")
            self.assertEqual(t["segment"], "demo")
            self.assertIsNone(t["signal"])
            self.assertEqual(t["trigger_ms"], BASE)
            self.assertEqual(t["due_ms"], BASE)
            self.assertEqual(t["stop_ms"], BASE + 1500)
            self.assertEqual(t["horizon_ms"], 0)
            self.assertEqual(t["target"], vt.make_key(
                ["demo-01", "market", "game-a", "match-a", t["token"],
                 None, 0, BASE]))
        self.assertEqual(by_token["left"]["ref_u"], 500000000)
        self.assertEqual(by_token["right"]["ref_u"], 510000000)

        quotes = {q["target"]: q for q in got["quotes"]}
        self.assertEqual(len(quotes), 2)
        for token, seq in (("left", 2), ("right", 3)):
            q = quotes[by_token[token]["target"]]
            self.assertEqual(set(q), QUOTE_FIELDS)
            self.assertEqual((q["status"], q["reason"], q["check_ms"],
                              q["age_ms"], q["coverage_ok"]),
                             ("OK", "ok", BASE, 0, 1))
            self.assertEqual(q["book_seq_ref"], seq)

        self.assertEqual(len(got["fills"]), 12)
        by_key = {}
        for fill in got["fills"]:
            self.assertEqual(set(fill), FILL_FIELDS)
            key = (fill["target"], fill["budget_u"], fill["policy"])
            self.assertNotIn(key, by_key)
            by_key[key] = fill
        for token in ("left", "right"):
            target = by_token[token]
            asks = [[500000000, 808000000000]] if token == "left" else [
                [510000000, 800000000000]]
            for budget, policy in zip(BUDGETS, POLICIES):
                fill = by_key[(target["target"], budget, policy)]
                want = vd.fill(asks, target["ref_u"], 0, D, budget)
                self.assertEqual((fill["state"], fill["reason"], fill["cost_u"],
                                  fill["fee_u"], fill["shares_u"],
                                  fill["worst_u"]),
                                 (want["state"], want["reason"], want["cost_u"],
                                  want["fee_u"], want["shares_u"],
                                  want["worst_u"]))
        self.assertEqual(by_key[(by_token["left"]["target"], 5000 * D,
                                 "fixed-5000")]["cost_u"], 101000000000)
        self.assertEqual(by_key[(by_token["right"]["target"], 5000 * D,
                                 "fixed-5000")]["cost_u"], 102000000000)

        five_thousand = {token: by_key[(by_token[token]["target"], 5000 * D,
                                         "fixed-5000")]
                         for token in ("left", "right")}
        events = {}
        for target in targets:
            events.setdefault(target["event"], []).append(target)
        self.assertEqual(len(events), 1)
        any_gt100 = sum(1 for sides in events.values()
                        if any(five_thousand[s["token"]]["cost_u"] > 100 * D
                               for s in sides))
        both_gt100 = sum(1 for sides in events.values()
                         if all(five_thousand[s["token"]]["cost_u"] > 100 * D
                                for s in sides))
        self.assertEqual((any_gt100, both_gt100), (1, 1))
        self.assertEqual(self.count("decisions"), 0)
        self.assertEqual(self.count("settlements"), 0)

    def test_walkthrough_is_idempotent_after_restart_and_matches_db(self):
        first = self._walkthrough()
        first_messages = len(self.rows("SELECT * FROM messages"))
        second = self._walkthrough()
        self.assertEqual(second, first)
        self.assertEqual(len(self.rows("SELECT * FROM messages")),
                         first_messages)
        self.assertEqual(first_messages, 3)
        self.assertEqual(self.count("targets"), 2)
        self.assertEqual(self.count("quotes"), 2)
        self.assertEqual(self.count("fills"), 12)
        self.assertEqual(self.count("faults"), 0)
        stored_targets = self.rows("SELECT * FROM targets ORDER BY target")
        self.assertEqual(stored_targets,
                         sorted(first["targets"], key=lambda t: t["target"]))
        stored_quotes = self.rows("SELECT * FROM quotes ORDER BY target")
        self.assertEqual(stored_quotes,
                         sorted(first["quotes"], key=lambda q: q["target"]))
        stored_fills = self.rows(
            "SELECT * FROM fills ORDER BY target, budget_u, policy")
        self.assertEqual(stored_fills, sorted(
            first["fills"], key=lambda f: (f["target"], f["budget_u"],
                                          f["policy"])))
        cursor = self.rows("SELECT stream,last_seq,watermark_ms FROM cursor")
        self.assertEqual(len(cursor), 2)
        result = next(row for row in cursor if row["stream"] == vp.STREAM)
        self.assertEqual((result["last_seq"], result["watermark_ms"]),
                         (3, BASE + 1500))
        self.assertEqual(self.run_replay([], DEMO["manifest"]), first)

    def test_run_does_not_mutate_its_inputs(self):
        messages = copy.deepcopy(DEMO["messages"])
        manifest = copy.deepcopy(DEMO["manifest"])
        before_messages = copy.deepcopy(messages)
        before_manifest = copy.deepcopy(manifest)
        vp.run(messages, manifest, self.path)
        self.assertEqual(messages, before_messages)
        self.assertEqual(manifest, before_manifest)

    def test_conflicting_duplicate_is_isolated_and_reported_as_fault(self):
        messages = copy.deepcopy(DEMO["messages"])
        bad = copy.deepcopy(messages[1])
        bad["body"]["asks"] = [[500000000, 8000000000]]
        messages.append(bad)
        got = self.run_replay(messages, DEMO["manifest"])
        self.assertEqual(len(got["faults"]), 1)
        fault = got["faults"][0]
        self.assertEqual(set(fault),
                         {"run", "seq", "reason", "event", "detail_code"})
        self.assertEqual(fault["run"], "demo-01")
        self.assertEqual(fault["seq"], 2)
        self.assertEqual(fault["reason"], "conflict")
        self.assertIsNone(fault["event"])
        self.assertEqual(fault["detail_code"], "content_changed")
        self.assertEqual(self.count("messages"), 3)
        self.assertEqual(len(got["targets"]), 2)
        self.assertEqual(len(got["quotes"]), 2)
        self.assertEqual(len(got["fills"]), 12)
        self.assertEqual({q["reason"] for q in got["quotes"]}, {"identity_unknown"})
        self.assertEqual(self.run_replay([], _manifest()), got)

    def test_manifest_lane_must_be_market_or_copy(self):
        manifest = _manifest()
        manifest["lane"] = "both"
        with self.assertRaises(ValueError):
            self.run_replay(DEMO["messages"], manifest)


class SchedulingTests(ReplayCase):
    def test_multiple_disputes_use_known_order_even_when_fault_is_deduplicated(self):
        late = _market_msg()
        late["body"]["rate_u"] = 1
        late.update(known_ms=BASE + 10, recv_ms=BASE + 10)
        early = _market_msg()
        early["body"]["open"] = False
        early.update(known_ms=BASE + 1, recv_ms=BASE + 1)
        book = _book_msg("left", BASE + 2)
        for index, tail in enumerate(([late, early, book], [early, book, late])):
            path = os.path.join(self.tmp.name, f"dispute-{index}.db")
            got = vp.run([_market_msg(), *tail], _manifest(), path)
            self.assertEqual([q["reason"] for q in got["quotes"]], ["identity_unknown"] * 2)
            self.assertEqual(len(got["faults"]), 1)
            self.assertEqual(vp.run([], _manifest(), path), got)

    def test_committed_empty_copy_result_with_dispute_stays_empty(self):
        trade = _trade_msg(BASE)
        bad = dict(trade, body=dict(trade["body"], height=11))
        got = self.run_replay([_market_msg(), trade, bad], _manifest("copy"))
        self.assertEqual(got["targets"], [])
        self.assertEqual(len(got["faults"]), 1)
        self.assertEqual(self.run_replay([], _manifest("copy")), got)


    def test_uncommitted_dispute_requires_original_batch_not_guessed_time(self):
        import v8_store as st
        messages = copy.deepcopy(DEMO["messages"])
        messages.append(_book_msg("left", BASE + 1, exchange_ms=BASE, asks=[]))
        original = st.commit_results

        def interrupt(*args):
            raise RuntimeError("before_commit")

        st.commit_results = interrupt
        try:
            with self.assertRaisesRegex(RuntimeError, "before_commit"):
                self.run_replay(messages, _manifest())
        finally:
            st.commit_results = original
        with self.assertRaisesRegex(ValueError, "conflict_batch_required"):
            self.run_replay([], _manifest())
        self.assertEqual(self.count("targets"), 0)
        got = self.run_replay(messages, _manifest())
        self.assertEqual([q["status"] for q in got["quotes"]], ["OK", "OK"])
        self.assertEqual(self.run_replay([], _manifest()), got)


    def test_dispute_and_waiting_book_follow_input_order_at_same_ms(self):
        dispute = _market_msg()
        dispute["body"]["open"] = False
        dispute.update(known_ms=BASE + 1, recv_ms=BASE + 1)
        book = _book_msg("left", BASE + 1)
        for index, (pair, expected) in enumerate([
                ([dispute, book], "identity_unknown"), ([book, dispute], "ok")]):
            path = os.path.join(self.tmp.name, f"order-{index}.db")
            got = vp.run([_market_msg()] + pair, _manifest(), path)
            left = got["targets"][0]["target"]
            self.assertEqual(next(q["reason"] for q in got["quotes"]
                                  if q["target"] == left), expected)
            self.assertEqual(vp.run([], _manifest(), path), got)

    def test_rescheduled_event_does_not_consume_old_lead(self):
        later = _market_msg()
        later["body"].update(revision=2, start_ms=BASE + 1801000)
        later.update(key=vt.make_key(["match-a", 2]), known_ms=BASE - 10,
                     recv_ms=BASE - 10)
        got = self.run_replay([_market_msg(), later, _book_msg("left", BASE + 1000)],
                              _manifest())
        self.assertEqual([t["trigger_ms"] for t in got["targets"]], [BASE + 1000] * 2)
        self.assertEqual(got["faults"], [])
        self.assertEqual(got["quotes"][0]["status"], "OK")


    def test_restart_after_result_commit_before_cut_keeps_original_quote(self):
        import v8_store as st
        messages = copy.deepcopy(DEMO["messages"])
        dispute = _book_msg("left", BASE + 1, exchange_ms=BASE, asks=[])
        original = st.commit_results

        def interrupt(*args):
            original(*args)
            raise RuntimeError("after_commit")

        st.commit_results = interrupt
        try:
            with self.assertRaisesRegex(RuntimeError, "after_commit"):
                self.run_replay(messages + [dispute], _manifest())
        finally:
            st.commit_results = original
        self.assertEqual(self.count("quotes"), 2)
        got = self.run_replay([], _manifest())
        self.assertEqual([q["status"] for q in got["quotes"]], ["OK", "OK"])
        self.assertEqual(len(got["faults"]), 1)
        self.assertEqual(self.count("fills"), 12)


    def test_dispute_after_first_quote_does_not_rewrite_it_on_restart(self):
        messages = copy.deepcopy(DEMO["messages"])
        bad = copy.deepcopy(messages[1])
        bad.update(known_ms=BASE + 1, recv_ms=BASE + 1)
        bad["body"]["asks"] = []
        got = self.run_replay(messages + [bad], _manifest())
        self.assertEqual([q["status"] for q in got["quotes"]], ["OK", "OK"])
        self.assertEqual(len(got["faults"]), 1)
        self.assertEqual(self.run_replay([], _manifest()), got)

    def test_conflict_after_cut_is_reported_without_rewriting_history(self):
        first = self.run_replay(DEMO["messages"], _manifest())
        got = self.run_replay([_book_msg("left", BASE, asks=[])], _manifest())
        self.assertEqual(got["quotes"], first["quotes"])
        self.assertEqual([f["reason"] for f in got["faults"]], ["conflict"])
        self.assertEqual(self.run_replay([], _manifest()), got)

    def test_conflicting_sources_before_market_do_not_trigger(self):
        first = _trade_msg(BASE)
        other = dict(first, source="other", body=dict(first["body"], height=11))
        market = dict(_market_msg(), known_ms=BASE + 1)
        got = self.run_replay([first, other, market], _manifest("copy"))
        self.assertEqual(got["targets"], [])
        self.assertEqual([f["reason"] for f in got["faults"]], ["conflict"])

    def test_market_missing_main_retains_event_and_reason(self):
        m = _market_msg()
        m["body"]["open"] = False
        got = self.run_replay([m], _manifest())
        self.assertEqual(got["targets"], [])
        self.assertEqual([(f["event"], f["reason"]) for f in got["faults"]],
                         [("game-a", "not_open")])


    def test_restart_cannot_fill_a_previously_expired_target(self):
        first = self.run_replay([_market_msg()], _manifest())
        late = self.run_replay([_book_msg("left", BASE)], _manifest())
        for key in ("targets", "quotes", "fills"):
            self.assertEqual(late[key], first[key])
        self.assertEqual(late["faults"][0]["reason"], "late")
        self.assertEqual(self.run_replay([], _manifest()), late)

    def test_cross_source_conflict_blocks_signal(self):
        trade = _trade_msg(BASE)
        other = dict(trade, source="other", body=dict(trade["body"], height=11))
        got = self.run_replay([_market_msg(), trade, other, _book_msg("left", BASE)],
                              _manifest("copy"))
        self.assertEqual(got["targets"], [])
        self.assertEqual(got["faults"][0]["reason"], "conflict")

    def test_closed_market_cannot_supply_a_waiting_target(self):
        closed = _market_msg()
        closed["body"].update(revision=2, open=False)
        closed.update(key=vt.make_key(["match-a", 2]), known_ms=BASE + 1)
        got = self.run_replay([_market_msg(), closed, _book_msg("left", BASE + 2)],
                              _manifest())
        self.assertEqual([q["reason"] for q in got["quotes"]], ["identity_unknown"] * 2)

    def test_market_excludes_derivative_and_chooses_first_condition(self):
        def another(name, rules):
            m = _market_msg()
            m["key"] = vt.make_key([name, 1])
            m["body"].update(condition=name, rules=rules, tokens=[name + "0", name + "1"])
            return m
        got = self.run_replay([_market_msg(), another("aaa", "total"),
                               another("bbb", "two-outcome")], _manifest())
        self.assertEqual([t["condition"] for t in got["targets"]], ["bbb", "bbb"])

    def test_copy_clipped_window_expires_before_due(self):
        m = _market_msg()
        m["body"]["start_ms"] = BASE + 90000
        got = self.run_replay([m, _trade_msg(BASE)], _manifest("copy", BASE + 30000))
        self.assertEqual(len(got["quotes"]), 5)
        self.assertEqual([q["reason"] for q in got["quotes"][-2:]], ["too_close"] * 2)


    def test_copy_due_uses_last_seq_but_waiter_uses_first_seq(self):
        messages = [_market_msg(), _trade_msg(BASE),
                    _book_msg("left", BASE),
                    _book_msg("left", BASE + 5000, book_seq=2),
                    _book_msg("left", BASE + 5000, book_seq=3),
                    _book_msg("left", BASE + 15001, book_seq=4),
                    _book_msg("left", BASE + 15001, book_seq=5)]
        got = self.run_replay(messages, _manifest("copy", BASE + 15001))
        self.assertEqual([t["horizon_ms"] for t in got["targets"]],
                         [0, 5000, 15000, 30000, 60000])
        self.assertEqual([q["book_seq_ref"] for q in got["quotes"]], [3, 5, 6])

    def test_copy_rechecks_when_identity_becomes_visible(self):
        market = _market_msg()
        market["known_ms"] = BASE + 250
        got = self.run_replay([_trade_msg(BASE), market], _manifest("copy"))
        self.assertEqual(len(got["targets"]), 5)
        self.assertEqual({t["trigger_ms"] for t in got["targets"]}, {BASE + 250})

    def test_cross_source_trade_only_triggers_once(self):
        first = _trade_msg(BASE)
        got = self.run_replay([_market_msg(), first, dict(first, source="other")],
                              _manifest("copy"))
        self.assertEqual([t["signal"] for t in got["targets"]], [2] * 5)

    def test_future_book_and_trade_are_not_consumed(self):
        got = self.run_replay([_market_msg(), _trade_msg(BASE + 1),
                               _book_msg("left", BASE + 2)], _manifest("copy", BASE))
        self.assertEqual(got["targets"], [])
        self.assertEqual(self.count("messages"), 1)

    def test_empty_book_is_zero_not_missing(self):
        got = self.run_replay([_market_msg(), _book_msg("left", BASE, asks=[])],
                              _manifest())
        self.assertEqual([q["status"] for q in got["quotes"]], ["ZERO", "MISSING"])
        self.assertEqual([f["cost_u"] for f in got["fills"]], [0] * 6 + [None] * 6)
        self.assertTrue(all(t["ref_u"] is None for t in got["targets"]))

    def test_missing_ack_never_reuses_pre_ack_snapshot(self):
        manifest = _manifest()
        manifest["subscriptions"][0]["ack_ms"] = BASE + 1
        got = self.run_replay(DEMO["messages"], manifest)
        quotes = {q["target"]: q["reason"] for q in got["quotes"]}
        self.assertEqual([quotes[t["target"]] for t in got["targets"]], ["absent", "ok"])

    def test_old_source_arriving_after_stop_cannot_rescue_quote(self):
        got = self.run_replay([_market_msg(), _book_msg("right", BASE),
                               _book_msg("left", BASE + 1501, exchange_ms=BASE - 5)],
                              _manifest(asof=BASE + 2000))
        left = next(q for q in got["quotes"] if q["target"] == got["targets"][0]["target"])
        self.assertEqual(left["reason"], "absent")
        self.assertEqual(left["check_ms"], BASE + 1500)

    def test_mode_and_forged_seq_are_rejected(self):
        with self.assertRaises(ValueError):
            self.run_replay([], dict(_manifest(), phase="live"))
        with self.assertRaises(ValueError):
            self.run_replay([dict(_market_msg(), seq=77)], _manifest())

    def test_result_failure_does_not_commit_consumer_or_partial_rows(self):
        import v8_store as st
        st.init(self.path, _manifest())
        conn = sqlite3.connect(self.path)
        try:
            conn.execute("CREATE TRIGGER fail_fill BEFORE INSERT ON fills "
                         "BEGIN SELECT RAISE(ABORT, 'fail'); END")
            with self.assertRaises(sqlite3.DatabaseError):
                self.run_replay(DEMO["messages"], _manifest())
            self.assertEqual([self.count(k) for k in ("targets", "quotes", "fills")],
                             [0, 0, 0])
            self.assertEqual(self.rows("SELECT * FROM cursor WHERE stream=?",
                                       (vp.STREAM,)), [])
            conn.execute("DROP TRIGGER fail_fill")
        finally:
            conn.close()
        self.assertEqual(len(self.run_replay([], _manifest())["fills"]), 12)


    def test_waiting_target_is_checked_after_each_message_and_stays_locked(self):
        messages = [
            _market_msg(),
            _book_msg("left", BASE + 600, book_seq=1),
            _book_msg("left", BASE + 700, book_seq=2,
                      asks=[[400000000, 8000000000]],
                      bids=[[390000000, 8000000000]]),
        ]
        got = self.run_replay(messages, DEMO["manifest"])
        by_token = {t["token"]: t for t in got["targets"]}
        quotes = {q["target"]: q for q in got["quotes"]}
        left_quote = quotes[by_token["left"]["target"]]
        self.assertEqual(left_quote["check_ms"], BASE + 600)
        self.assertEqual(left_quote["status"], "OK")
        self.assertEqual(left_quote["reason"], "ok")
        self.assertEqual(left_quote["age_ms"], 0)
        self.assertEqual(left_quote["book_seq_ref"], 2)
        self.assertEqual(len(got["quotes"]), 2)
        right_quote = quotes[by_token["right"]["target"]]
        self.assertEqual(right_quote["status"], "MISSING")
        self.assertEqual(right_quote["check_ms"], BASE + 1500)
        self.assertEqual(right_quote["coverage_ok"], 0)
        left_fills = [f for f in got["fills"]
                      if f["target"] == by_token["left"]["target"]]
        self.assertEqual(len(left_fills), 6)
        self.assertEqual({f["cost_u"] for f in left_fills if f["budget_u"] == D * 100},
                         {100000000000})
        self.assertEqual(by_token["left"]["ref_u"], 500000000)

    def test_delayed_old_exchange_book_is_not_backfilled_to_due(self):
        messages = [_market_msg(), _book_msg("left", BASE + 600,
                                             exchange_ms=BASE)]
        got = self.run_replay(messages, DEMO["manifest"])
        by_token = {t["token"]: t for t in got["targets"]}
        left_quote = {q["target"]: q for q in got["quotes"]}[
            by_token["left"]["target"]]
        self.assertEqual(left_quote["status"], "OK")
        self.assertEqual(left_quote["check_ms"], BASE + 600)
        self.assertEqual(left_quote["age_ms"], 600)
        self.assertEqual(left_quote["book_seq_ref"], 2)

    def test_due_waits_for_all_same_millisecond_sequence_messages(self):
        messages = [_market_msg(), _book_msg("left", BASE, book_seq=1),
                    _book_msg("left", BASE, book_seq=3)]
        got = self.run_replay(messages, DEMO["manifest"])
        by_token = {t["token"]: t for t in got["targets"]}
        left_quote = {q["target"]: q for q in got["quotes"]}[
            by_token["left"]["target"]]
        self.assertEqual(left_quote["status"], "MISSING")
        self.assertEqual(left_quote["reason"], "gap")
        self.assertEqual(left_quote["check_ms"], BASE + 1500)
        self.assertEqual(left_quote["book_seq_ref"], None)
        self.assertEqual(left_quote["age_ms"], None)
        self.assertEqual(left_quote["coverage_ok"], 0)

    def test_stop_timeout_comes_before_a_same_millisecond_book_message(self):
        messages = [_market_msg(),
                    _book_msg("left", BASE + 1500, book_seq=1),
                    _book_msg("right", BASE + 1500, book_seq=1)]
        got = self.run_replay(messages, DEMO["manifest"])
        self.assertEqual(len(got["quotes"]), 2)
        for quote in got["quotes"]:
            self.assertEqual(quote["status"], "MISSING")
            self.assertEqual(quote["reason"], "absent")
            self.assertEqual(quote["check_ms"], BASE + 1500)
            self.assertEqual(quote["coverage_ok"], 0)
            self.assertIsNone(quote["book_seq_ref"])
            self.assertIsNone(quote["age_ms"])
        self.assertEqual(len(got["fills"]), 12)
        for fill in got["fills"]:
            self.assertEqual(fill["state"], "MISSING")
            self.assertEqual(fill["reason"], "absent")
            self.assertIsNone(fill["cost_u"])
            self.assertIsNone(fill["fee_u"])
            self.assertIsNone(fill["shares_u"])
            self.assertIsNone(fill["worst_u"])

    def test_asof_before_stop_leaves_targets_pending_without_quote_or_fills(self):
        manifest = _manifest(asof=BASE + 1000)
        got = self.run_replay([_market_msg()], manifest)
        self.assertEqual(len(got["targets"]), 2)
        self.assertEqual(got["quotes"], [])
        self.assertEqual(got["fills"], [])
        self.assertEqual(self.count("quotes"), 0)
        self.assertEqual(self.count("fills"), 0)
        self.assertTrue(all(t["ref_u"] is None for t in got["targets"]))


class SubscriptionTests(ReplayCase):
    def test_ack_enters_only_at_its_manifest_time(self):
        manifest = _manifest()
        for sub in manifest["subscriptions"]:
            sub["ack_ms"] = BASE + 2000
        messages = [_market_msg(), _book_msg("left", BASE),
                    _book_msg("right", BASE)]
        got = self.run_replay(messages, manifest)
        self.assertEqual(len(got["quotes"]), 2)
        for quote in got["quotes"]:
            self.assertEqual(quote["status"], "MISSING")
            self.assertEqual(quote["reason"], "pending_ack")
            self.assertEqual(quote["check_ms"], BASE + 1500)
            self.assertEqual(quote["coverage_ok"], 0)

    def test_subscription_only_confirms_when_manifest_ack_is_visible(self):
        manifest = _manifest()
        for sub in manifest["subscriptions"]:
            sub["ack_ms"] = BASE - 1
        messages = [_market_msg(), _book_msg("left", BASE),
                    _book_msg("right", BASE)]
        got = self.run_replay(messages, manifest)
        self.assertEqual([q["status"] for q in got["quotes"]], ["OK", "OK"])


class CopyLaneTests(ReplayCase):
    def test_copy_lane_makes_five_horizons_with_source_price(self):
        manifest = _manifest(lane="copy", asof=BASE + 100)
        messages = [_market_msg(), _trade_msg(BASE + 100, src_ms=BASE - 1000)]
        got = self.run_replay(messages, manifest)
        self.assertEqual(len(got["targets"]), 5)
        self.assertEqual(got["quotes"], [])
        self.assertEqual(got["fills"], [])
        self.assertEqual([t["horizon_ms"] for t in got["targets"]],
                         [0, 5000, 15000, 30000, 60000])
        trigger = BASE + 100
        for target in got["targets"]:
            self.assertEqual(set(target), TARGET_FIELDS)
            self.assertEqual(target["lane"], "copy")
            self.assertEqual(target["signal"], 2)
            self.assertEqual(target["token"], "left")
            self.assertEqual(target["trigger_ms"], trigger)
            self.assertEqual(target["due_ms"], trigger + target["horizon_ms"])
            self.assertEqual(target["stop_ms"], target["due_ms"] + 1500)
            self.assertEqual(target["ref_u"], 500000000)
            self.assertEqual(target["target"], vt.make_key(
                ["demo-01", "copy", "game-a", "match-a", "left", 2,
                 target["horizon_ms"], trigger]))
        self.assertEqual(got["targets"],
                         sorted(got["targets"],
                                key=lambda t: (t["due_ms"], t["target"])))

    def test_copy_lane_first_qualified_quote_and_six_tiers(self):
        manifest = _manifest(lane="copy", asof=BASE + 100000)
        messages = [_market_msg(), _trade_msg(BASE + 100, src_ms=BASE - 1000),
                    _book_msg("left", BASE + 100)]
        got = self.run_replay(messages, manifest)
        self.assertEqual(len(got["targets"]), 5)
        self.assertEqual(len(got["quotes"]), 5)
        self.assertEqual(len(got["fills"]), 30)
        quotes = {q["target"]: q for q in got["quotes"]}
        targets = sorted(got["targets"], key=lambda t: t["due_ms"])
        zero = quotes[targets[0]["target"]]
        self.assertEqual((zero["status"], zero["reason"], zero["check_ms"],
                          zero["age_ms"], zero["book_seq_ref"],
                          zero["coverage_ok"]),
                         ("OK", "ok", BASE + 100, 0, 3, 1))
        for target in targets[1:]:
            quote = quotes[target["target"]]
            self.assertEqual((quote["status"], quote["reason"],
                              quote["check_ms"], quote["coverage_ok"]),
                             ("MISSING", "stale", target["stop_ms"], 0))
        zero_fills = [f for f in got["fills"] if f["target"] == targets[0]["target"]]
        self.assertEqual(len(zero_fills), 6)
        self.assertEqual(
            next(f["cost_u"] for f in zero_fills
                 if f["budget_u"] == 5000 * D), 101000000000)

    def test_copy_lane_eligibility_is_t06s_filter_not_wallet_scoring(self):
        manifest = _manifest(lane="copy", asof=BASE + 100)
        timing_only = _trade_msg(BASE + 100)
        timing_only["body"]["timing_only"] = True
        got = self.run_replay([_market_msg(), timing_only], manifest)
        self.assertEqual(got["targets"], [])
        self.assertEqual(got["quotes"], [])
        self.assertEqual(got["fills"], [])


if __name__ == "__main__":
    unittest.main()
