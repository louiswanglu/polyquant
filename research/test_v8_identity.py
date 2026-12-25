"""T03 synthetic counterexamples: event identity and cross-source trade checks."""
import copy
import json
from pathlib import Path
import unittest

import v8_identity as ident
import v8_types as vt

BASE = 1800000000000
START = BASE + 3600000
ROOT = Path(__file__).resolve().parent.parent
DEMO = json.loads((ROOT / "docs" / "v8" / "05-demo-input.json").read_text(encoding="utf-8"))


def _market(condition="match-a", event="game-a", revision=1,
            start_ms=START, confirmed_ms=BASE - 1000, tokens=("left", "right"),
            is_open=True, rules="two-outcome", min_u=1000000000, rate_u=0,
            known_ms=BASE, source="demo", segment="demo"):
    body = {"event": event, "condition": condition,
            "tokens": list(tokens), "segment": segment, "start_ms": start_ms,
            "confirmed_ms": confirmed_ms, "open": is_open, "rules": rules,
            "min_u": min_u, "rate_u": rate_u, "revision": revision}
    return {"v": 1, "run": "demo-01", "kind": "market", "source": source,
            "key": vt.make_key([condition, revision]),
            "src_ms": known_ms, "recv_ms": known_ms, "known_ms": known_ms,
            "body": body}


def _trade(condition="match-a", event="game-a", token="left",
           known_ms=BASE, source="tape", chain="chain-a", tx="tx-1",
           log_index=0, block_hash="block-a", height=10, wallet="wallet-a",
           side="BUY", price_u=500000000, qty_u=1000000000, verified=True,
           timing_only=False, cluster="cluster-a"):
    body = {"event": event, "condition": condition, "token": token,
            "wallet": wallet, "cluster": cluster, "side": side,
            "price_u": price_u, "qty_u": qty_u, "chain": chain,
            "block_hash": block_hash, "height": height, "tx": tx,
            "log_index": log_index, "verified": verified,
            "timing_only": timing_only}
    return {"v": 1, "run": "demo-01", "kind": "trade", "source": source,
            "key": vt.make_key([chain, tx, log_index]), "src_ms": known_ms,
            "recv_ms": known_ms, "known_ms": known_ms, "body": body}


def _events(doc):
    return {row["event"] for row in doc["by_condition"].values()}


class CatalogTests(unittest.TestCase):
    def test_demo_market_catalog_and_provenance(self):
        self.assertEqual(ident.catalog(DEMO["messages"], 1799999998999)["by_condition"], {})
        got = ident.catalog(DEMO["messages"], BASE)
        self.assertEqual(set(got["by_condition"]), {"match-a"})
        self.assertEqual(got["rejected"], {})
        entry = got["by_condition"]["match-a"]
        self.assertEqual(entry["event"], "game-a")
        self.assertEqual(entry["tokens"], ["left", "right"])
        self.assertEqual(entry["revision"], 1)
        self.assertEqual(entry["source"], "demo")
        self.assertEqual(entry["known_ms"], 1799999999000)

    def test_latest_visible_unique_version_is_selected(self):
        first = _market(revision=1, known_ms=BASE)
        second = _market(revision=2, known_ms=BASE + 500, start_ms=START + 60000)
        self.assertEqual(ident.catalog([first], BASE)["by_condition"]["match-a"]["revision"], 1)
        early = ident.catalog([first, second], BASE + 499)
        self.assertEqual(early["by_condition"]["match-a"]["revision"], 1)
        later = ident.catalog([first, second], BASE + 500)
        self.assertEqual(later["by_condition"]["match-a"]["revision"], 2)
        self.assertEqual(later["by_condition"]["match-a"]["start_ms"], START + 60000)
        self.assertEqual(early["by_condition"]["match-a"]["start_ms"], START)

    def test_revision_number_beats_late_arrival_order(self):
        old = _market(revision=1, known_ms=BASE + 500)
        new = _market(revision=2, known_ms=BASE, start_ms=START + 1000)
        got = ident.catalog([old, new], BASE + 500)
        self.assertEqual(got["by_condition"]["match-a"]["revision"], 2)
        self.assertEqual(got["by_condition"]["match-a"]["start_ms"], START + 1000)

    def test_duplicate_same_content_is_not_a_conflict(self):
        first = _market(known_ms=BASE)
        second = _market(known_ms=BASE, source="other-market-source")
        got = ident.catalog([first, second], BASE)
        self.assertIn("match-a", got["by_condition"])
        self.assertNotIn("match-a", got["rejected"])
        self.assertEqual(len(got["by_condition"]), 1)

    def test_required_identity_fields_must_be_known(self):
        self.assertEqual(ident.catalog([_market()], BASE)["by_condition"]["match-a"]["event"],
                         "game-a")
        self.assertIn("match-a", ident.catalog(
            [_market(confirmed_ms=BASE + 1)], BASE)["rejected"])
        self.assertIn("match-a", ident.catalog(
            [_market(is_open=False)], BASE)["rejected"])
        self.assertIn("match-a", ident.catalog(
            [_market(start_ms=BASE)], BASE)["rejected"])
        self.assertIn("match-a", ident.catalog(
            [_market(start_ms=BASE + 1)], BASE)["by_condition"])
        self.assertIn("match-a", ident.catalog(
            [_market(tokens=("left", "left"))], BASE)["rejected"])
        self.assertIn("match-a", ident.catalog(
            [_market(rules=" ")], BASE)["rejected"])

    def test_unknown_or_empty_condition_is_not_invented(self):
        self.assertEqual(ident.catalog([], BASE),
                         {"by_condition": {}, "rejected": {}})
        late_only = _market(known_ms=BASE + 1)
        self.assertEqual(ident.catalog([late_only], BASE), {"by_condition": {}, "rejected": {}})
        bad = _market()
        bad["body"]["condition"] = ""
        with self.assertRaises(ValueError):
            ident.catalog([bad], BASE)
        for at_ms in (-1, True, "1", None):
            with self.assertRaises(ValueError):
                ident.catalog([_market()], at_ms)

    def test_same_revision_changed_start_does_not_change_past_judgement(self):
        first = _market(revision=1, start_ms=START, known_ms=BASE)
        conflict = _market(revision=1, start_ms=START + 99, known_ms=BASE + 100)
        before = ident.catalog([first], BASE + 50)
        after = ident.catalog([first, conflict], BASE + 100)
        self.assertNotIn("match-a", after["by_condition"])
        self.assertIn("match-a", after["rejected"])
        early = ident.catalog([first, conflict], BASE + 99)
        self.assertEqual(early["rejected"], {})
        self.assertEqual(early["by_condition"]["match-a"]["start_ms"], START)
        self.assertEqual(early["by_condition"]["match-a"]["at_ms"], BASE + 99)
        self.assertEqual(before["by_condition"]["match-a"]["start_ms"], START)
        self.assertEqual(after["rejected"]["match-a"], "identity_unknown")

    def test_same_revision_conflict_is_isolated_even_when_later_revision_exists(self):
        first = _market(revision=1, start_ms=START, known_ms=BASE)
        conflict = _market(revision=1, start_ms=START + 99, known_ms=BASE + 100)
        third = _market(revision=2, start_ms=START + 99, known_ms=BASE + 200)
        got = ident.catalog([first, conflict, third], BASE + 200)
        self.assertNotIn("match-a", got["by_condition"])
        self.assertIn("match-a", got["rejected"])

    def test_future_version_does_not_change_past_judgement(self):
        first = _market(revision=1, start_ms=START, known_ms=BASE)
        future = _market(revision=2, start_ms=START + 100000, known_ms=BASE + 10)
        past = ident.catalog([first, future], BASE + 9)
        self.assertEqual(past["by_condition"]["match-a"]["revision"], 1)
        self.assertEqual(past["by_condition"]["match-a"]["start_ms"], START)
        self.assertEqual(past["rejected"], {})
        now = ident.catalog([first, future], BASE + 10)
        self.assertEqual(now["by_condition"]["match-a"]["revision"], 2)

    def test_tokens_order_and_event_are_immutable_across_revisions(self):
        first = _market(revision=1, known_ms=BASE)
        for bad in [_market(revision=2, tokens=("right", "left"), known_ms=BASE + 1),
                    _market(revision=2, event="game-z", known_ms=BASE + 1)]:
            with self.subTest(bad=bad["body"]):
                got = ident.catalog([first, bad], BASE + 1)
                self.assertNotIn("match-a", got["by_condition"])
                self.assertEqual(got["rejected"]["match-a"], "identity_unknown")

    def test_postponement_version_is_allowed_but_not_retroactive(self):
        first = _market(revision=1, start_ms=START, known_ms=BASE)
        postponed = _market(revision=2, start_ms=START + 3600000, known_ms=BASE + 1)
        before = ident.catalog([first, postponed], BASE)
        self.assertEqual(before["by_condition"]["match-a"]["start_ms"], START)
        after = ident.catalog([first, postponed], BASE + 1)
        self.assertEqual(after["by_condition"]["match-a"]["start_ms"], START + 3600000)
        self.assertEqual(after["by_condition"]["match-a"]["revision"], 2)

    def test_same_event_main_and_derivative_count_once(self):
        main = _market(condition="match-a", event="game-a")
        total = _market(condition="total-2.5", event="game-a",
                         tokens=("over", "under"))
        got = ident.catalog([main, total], BASE)
        self.assertEqual(set(got["by_condition"]), {"match-a", "total-2.5"})
        self.assertEqual(len(_events(got)), 1)
        self.assertEqual(_events(got), {"game-a"})

    def test_same_teams_with_different_event_ids_are_two_events(self):
        one = _market(condition="match-a", event="game-a")
        two = _market(condition="match-b", event="game-b",
                      tokens=("other-left", "other-right"))
        got = ident.catalog([one, two], BASE)
        self.assertEqual(len(_events(got)), 2)
        self.assertIn("game-a", _events(got))
        self.assertIn("game-b", _events(got))

    def test_conflicting_event_block_pauses_the_whole_event(self):
        one = _market(condition="match-a", event="game-a", start_ms=START)
        two = _market(condition="total-2.5", event="game-a", start_ms=START + 1,
                      tokens=("over", "under"))
        other = _market(condition="match-b", event="game-b",
                        tokens=("other-left", "other-right"))
        got = ident.catalog([one, two, other], BASE)
        self.assertEqual(got["by_condition"], {"match-b": got["by_condition"]["match-b"]})
        self.assertEqual(got["rejected"].get("match-a"), "identity_unknown")
        self.assertEqual(got["rejected"].get("total-2.5"), "identity_unknown")
        self.assertNotIn("match-b", got["rejected"])

    def test_same_source_same_revision_changed_src_time_is_conflict(self):
        first = _market(known_ms=BASE)
        second = _market(known_ms=BASE + 10)
        self.assertTrue(vt.validate(first)["ok"] and vt.validate(second)["ok"])
        for ordered in ([first, second], [second, first]):
            got = ident.catalog(ordered, BASE + 10)
            self.assertNotIn("match-a", got["by_condition"])
            self.assertEqual(got["rejected"]["match-a"], "identity_unknown")
        at_previous = ident.catalog([first, second], BASE + 9)
        self.assertIn("match-a", at_previous["by_condition"])

    def test_rules_change_across_revisions_is_identity_unknown(self):
        first = _market(revision=1)
        changed = _market(revision=2, rules="three-outcome", known_ms=BASE + 1)
        got = ident.catalog([first, changed], BASE + 1)
        self.assertEqual(got["by_condition"], {})
        self.assertEqual(got["rejected"]["match-a"], "identity_unknown")

    def test_bad_tokens_or_blank_rules_pause_the_whole_event(self):
        for bad in ({"tokens": ("left", "left")}, {"rules": " "}):
            with self.subTest(bad=bad):
                main = _market(condition="match-a", event="game-a", **bad)
                other = _market(condition="total-2.5", event="game-a",
                                 tokens=("over", "under"))
                separate = _market(condition="match-b", event="game-b",
                                   tokens=("other-left", "other-right"))
                got = ident.catalog([main, other, separate], BASE)
                self.assertNotIn("match-a", got["by_condition"])
                self.assertNotIn("total-2.5", got["by_condition"])
                self.assertIn("match-b", got["by_condition"])
                self.assertEqual(got["rejected"]["match-a"], "identity_unknown")
                self.assertEqual(got["rejected"]["total-2.5"], "identity_unknown")

    def test_token_reused_across_events_is_identity_unknown(self):
        one = _market(condition="match-a", event="game-a")
        two = _market(condition="match-b", event="game-b")
        got = ident.catalog([one, two], BASE)
        self.assertEqual(got["by_condition"], {})
        self.assertEqual(set(got["rejected"]), {"match-a", "match-b"})

    def test_same_token_in_two_conditions_of_one_event_is_a_conflict(self):
        one = _market(condition="match-a", event="game-a", tokens=("left", "right"))
        two = _market(condition="total-2.5", event="game-a", tokens=("left", "over"))
        got = ident.catalog([one, two], BASE)
        self.assertEqual(got["by_condition"], {})
        self.assertEqual(set(got["rejected"]), {"match-a", "total-2.5"})

    def test_store_style_extra_seq_is_accepted_but_other_extra_fields_are_not(self):
        msg = _market()
        stored = dict(msg, seq=7)
        self.assertIn("match-a", ident.catalog([stored], BASE)["by_condition"])
        with self.assertRaises(ValueError):
            ident.catalog([dict(msg, extra="x")], BASE)


class ResolveTradeTests(unittest.TestCase):
    def setUp(self):
        self.market = _market()
        self.catalog = ident.catalog([self.market], BASE)

    def test_trade_resolves_to_event_identity(self):
        msg = _trade()
        before = copy.deepcopy(self.catalog)
        got = ident.resolve_trade(msg, self.catalog)
        self.assertEqual(got, {"ok": True, "event": "game-a", "reason": None})
        self.assertEqual(self.catalog, before)
        self.assertEqual(msg, _trade())

    def test_token_mismatch_is_rejected_even_when_event_matches(self):
        got = ident.resolve_trade(_trade(token="other"), self.catalog)
        self.assertEqual(got, {"ok": False, "event": None, "reason": "token_mismatch"})

    def test_event_or_condition_mismatch_is_rejected(self):
        self.assertEqual(ident.resolve_trade(_trade(event="game-z"), self.catalog),
                         {"ok": False, "event": None, "reason": "event_mismatch"})
        self.assertEqual(ident.resolve_trade(_trade(condition="match-z"), self.catalog),
                         {"ok": False, "event": None, "reason": "unknown_condition"})

    def test_rejected_market_or_earlier_snapshot_cannot_resolve(self):
        closed = ident.catalog([_market(is_open=False)], BASE)
        got = ident.resolve_trade(_trade(), closed)
        self.assertFalse(got["ok"])
        self.assertEqual(got["reason"], closed["rejected"]["match-a"])
        before = ident.catalog([_market(confirmed_ms=BASE + 1)], BASE)
        self.assertFalse(ident.resolve_trade(_trade(), before)["ok"])

    def test_invalid_trade_message_is_rejected(self):
        bad = _trade()
        bad["body"]["price_u"] = -1
        self.assertEqual(ident.resolve_trade(bad, self.catalog),
                         {"ok": False, "event": None, "reason": "invalid_message"})
        self.assertEqual(ident.resolve_trade(_market(), self.catalog)["reason"],
                         "invalid_message")
        for bad in [None, [], "trade"]:
            self.assertFalse(ident.resolve_trade(bad, self.catalog)["ok"])

    def test_token_must_be_from_the_latest_revision_catalog(self):
        newer = _market(revision=2, known_ms=BASE + 1)
        cat = ident.catalog([self.market, newer], BASE + 1)
        self.assertTrue(ident.resolve_trade(_trade(known_ms=BASE + 1), cat)["ok"])
        stale = ident.catalog([self.market, newer], BASE)
        self.assertTrue(ident.resolve_trade(_trade(known_ms=BASE), stale)["ok"])

    def test_future_conflict_does_not_change_past_resolution(self):
        conflict = _market(revision=1, start_ms=START + 99, known_ms=BASE + 1)
        at_later = ident.catalog([self.market, conflict], BASE + 1)
        self.assertFalse(ident.resolve_trade(_trade(known_ms=BASE + 1), at_later)["ok"])
        self.assertTrue(ident.resolve_trade(_trade(known_ms=BASE), self.catalog)["ok"])

    def test_confirmed_but_closed_market_blocks_resolution(self):
        cat = ident.catalog([_market(is_open=False)], BASE)
        got = ident.resolve_trade(_trade(), cat)
        self.assertFalse(got["ok"])
        self.assertEqual(got["reason"], "not_open")

    def test_unverified_or_timing_only_trade_is_an_identity_question_only(self):
        for flag in ("verified", "timing_only"):
            msg = _trade()
            msg["body"][flag] = flag == "timing_only"
            # T03 checks identity only; these flags filter later (T13/T15).
            self.assertTrue(ident.resolve_trade(msg, self.catalog)["ok"], flag)

    def test_trade_known_after_catalog_snapshot_cannot_resolve(self):
        got = ident.resolve_trade(_trade(known_ms=BASE + 1), self.catalog)
        self.assertEqual(got, {"ok": False, "event": None,
                               "reason": "not_yet_known"})


class CrossSourceTradeTests(unittest.TestCase):
    def setUp(self):
        self.market = _market()

    def test_two_sources_with_same_log_agree_and_resolve(self):
        one = _trade(source="tape-a")
        two = _trade(source="tape-b")
        cat = ident.catalog([self.market, one, two], BASE)
        self.assertTrue(ident.resolve_trade(one, cat)["ok"])
        self.assertTrue(ident.resolve_trade(two, cat)["ok"])

    def test_conflicting_block_hash_or_height_pauses_related_event(self):
        for field, value in [("block_hash", "block-z"), ("height", 11),
                             ("wallet", "wallet-b"), ("side", "SELL"),
                             ("price_u", 500000001), ("qty_u", 2),
                             ("token", "right"), ("src_ms", BASE - 1)]:
            with self.subTest(field=field):
                one = _trade(source="tape-a")
                two = _trade(source="tape-b")
                if field == "src_ms":
                    two["src_ms"] = value
                else:
                    two["body"][field] = value
                cat = ident.catalog([self.market, one, two], BASE + 1)
                self.assertEqual(cat["by_condition"], {}, field)
                self.assertIn("match-a", cat["rejected"])
                self.assertFalse(ident.resolve_trade(one, cat)["ok"])

    def test_conflicting_trade_does_not_change_earlier_catalog(self):
        one = _trade(source="tape-a")
        two = _trade(source="tape-b", block_hash="block-z", known_ms=BASE + 1)
        before = ident.catalog([self.market, one], BASE)
        self.assertIn("match-a", before["by_condition"])
        self.assertTrue(ident.resolve_trade(one, before)["ok"])
        after = ident.catalog([self.market, one, two], BASE + 1)
        self.assertNotIn("match-a", after["by_condition"])
        self.assertIn("match-a", after["rejected"])

    def test_unverified_trade_does_not_pause_verified_identity(self):
        one = _trade(source="tape-a")
        two = _trade(source="tape-b", block_hash="block-z", verified=False)
        cat = ident.catalog([self.market, one, two], BASE)
        self.assertIn("match-a", cat["by_condition"])


if __name__ == "__main__":
    unittest.main()
