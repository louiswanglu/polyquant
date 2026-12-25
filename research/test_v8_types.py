"""T01 synthetic counterexamples: V8 exact units and envelope validation.

No network, ledger, live clock or mutable global state. All identifiers are synthetic.
"""
import copy
import json
from pathlib import Path
import unittest

import v8_types as t

ROOT = Path(__file__).resolve().parent.parent
DEMO = json.loads((ROOT / "docs" / "v8" / "05-demo-input.json").read_text(encoding="utf-8"))


def _bodies():
    market = copy.deepcopy(DEMO["messages"][0]["body"])
    book = copy.deepcopy(DEMO["messages"][1]["body"])
    trade = {"event": "game-a", "condition": "match-a", "token": "left",
             "wallet": "wallet-a", "cluster": "cluster-a", "side": "BUY",
             "price_u": 500000000, "qty_u": 1000000000, "chain": "chain-a",
             "block_hash": "0xabc", "height": 10, "tx": "0xdef",
             "log_index": 0, "verified": True, "timing_only": False}
    odds = {"event": "game-a", "condition": "match-a", "rules": "two-outcome",
            "group": "shop-a", "decimal_u": [2000000000, 2000000000],
            "tokens": ["left", "right"]}
    resolve = {"event": "game-a", "condition": "match-a", "rules": "two-outcome",
               "tokens": ["left", "right"], "payout_u": [1000000000, 0],
               "closed": True, "verified": True}
    health = {"stream": "books", "state": "up", "since_ms": 1, "reason": "ok"}
    return {"market": market, "trade": trade, "book": book, "odds": odds,
            "resolve": resolve, "health": health}


def _parts(kind, body, src_ms=1):
    if kind == "market":
        return [body["condition"], body["revision"]]
    if kind == "trade":
        return [body["chain"], body["tx"], body["log_index"]]
    if kind == "book":
        return [body["condition"], body["token"], body["epoch"], body["book_seq"]]
    if kind == "odds":
        return [body["group"], body["condition"], src_ms]
    if kind == "resolve":
        return [body["condition"], src_ms]
    if kind == "health":
        return [body["stream"], body["since_ms"], body["state"]]
    raise AssertionError(kind)


def _wrap(kind, body, src_ms=1):
    msg = {"v": 1, "run": "demo-01", "kind": kind, "source": "demo",
           "src_ms": src_ms, "recv_ms": src_ms, "known_ms": src_ms, "body": body}
    msg["key"] = t.make_key(_parts(kind, body, src_ms))
    return msg


def _valid(kind, src_ms=1):
    return _wrap(kind, copy.deepcopy(_bodies()[kind]), src_ms=src_ms)


class UnitsTests(unittest.TestCase):
    def test_one_dollar_is_one_billion_units(self):
        self.assertEqual(t.D, 1_000_000_000)
        self.assertEqual(t.units("100"), 100_000_000_000)
        self.assertEqual(t.units("100.000000001"), 100_000_000_001)
        self.assertEqual(t.units("100.000000001") - t.units("100"), 1)
        self.assertEqual(t.units("0"), 0)
        self.assertEqual(t.units("0.000000001"), 1)
        self.assertEqual(t.units("0.5"), 500_000_000)
        self.assertEqual(t.units("1.500000000"), 1_500_000_000)

    def test_ten_decimals_bool_float_scientific_and_signs_rejected(self):
        for bad in ["100.0000000001", "1e2", "1E2", "+1", "-1", "-0.1",
                    "1.", ".5", " 1", "1 ", "1_000", "", "NaN", "Infinity",
                    "0x10", "١", "1.0000000000"]:
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                t.units(bad)
        for bad in [True, False, 1.0, 1, 100, None, b"100"]:
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                t.units(bad)

    def test_signed_64_bit_overflow_rejected(self):
        self.assertEqual(t.units("9223372036.854775807"), 9223372036854775807)
        for bad in ["9223372036.854775808", "9223372037",
                    "99999999999999999999"]:
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                t.units(bad)


class KeyTests(unittest.TestCase):
    def test_key_is_compact_ordered_json_array(self):
        self.assertEqual(t.make_key(["match-a", 1]), '["match-a",1]')
        self.assertEqual(t.make_key(("match-a", 1)), '["match-a",1]')
        self.assertNotIn(" ", t.make_key(["match-a", 1]))
        self.assertEqual(json.loads(t.make_key(["a", "b", 2])), ["a", "b", 2])
        self.assertEqual(t.make_key(["a", None, 1]), '["a",null,1]')

    def test_separator_strings_do_not_collide(self):
        self.assertNotEqual(t.make_key(["a,b", "c"]), t.make_key(["a", "b,c"]))
        self.assertNotEqual(t.make_key(["a|b", "c"]), t.make_key(["a", "b|c"]))
        self.assertNotEqual(t.make_key(["a", "bc"]), t.make_key(["ab", "c"]))
        self.assertNotEqual(t.make_key(["1"]), t.make_key([1]))
        self.assertEqual(t.make_key(['a"b', "c"]), '["a\\"b","c"]')

    def test_key_parts_are_scalars(self):
        for bad in ["a", 1, None, {"a": 1}, [[1]], [True], [1.5]]:
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                t.make_key(bad)


class ParseAndEnvelopeTests(unittest.TestCase):
    def test_three_demo_messages_parse_and_validate(self):
        self.assertEqual(len(DEMO["messages"]), 3)
        for msg in DEMO["messages"]:
            with self.subTest(kind=msg["kind"]):
                parsed = t.parse(json.dumps(msg, ensure_ascii=False))
                self.assertEqual(parsed, msg)
                self.assertEqual(t.validate(parsed), {"ok": True, "reason": None})
        self.assertEqual(DEMO["messages"][0]["key"], t.make_key(["match-a", 1]))

    def test_duplicate_keys_rejected_at_every_depth_before_dict(self):
        for raw in ['{"a":{"x":1,"x":2}}',
                    '{"a":{"b":{"x":1,"x":2}}}',
                    '{"a":[{"x":1,"x":2}]}',
                    '{"a":1,"a":2}']:
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                t.parse(raw)
        raw = json.dumps(DEMO["messages"][0]).replace('"v": 1', '"v": 1, "v": 1')
        with self.assertRaises(ValueError):
            t.parse(raw)

    def test_json_must_be_strict_and_an_object(self):
        for raw in ["[]", "1", "'x'", "null", '{"a": NaN}', '{"a": Infinity}', "{", ""]:
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                t.parse(raw)
        for bad in [None, 1, b"{}"]:
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                t.parse(bad)

    def test_parse_rejects_invalid_message_with_value_error(self):
        bad = _valid("market")
        bad["known_ms"] -= 1
        with self.assertRaises(ValueError):
            t.parse(json.dumps(bad))

    def test_known_before_recv_is_rejected(self):
        msg = DEMO["messages"][0]
        for field in ["known_ms", "recv_ms"]:
            bad = copy.deepcopy(msg)
            bad[field] = bad[field] - 1
            with self.subTest(field=field):
                got = t.validate(bad)
                self.assertEqual(got, {"ok": False, "reason": "clock_order"})
        earlier_source = copy.deepcopy(msg)
        earlier_source["src_ms"] = msg["src_ms"] - 1
        self.assertEqual(t.validate(earlier_source), {"ok": True, "reason": None})

    def test_time_fields_are_nonnegative_ints_not_bool(self):
        for field in ["src_ms", "recv_ms", "known_ms"]:
            for value in [True, 1.0, "1", -1, None]:
                bad = copy.deepcopy(DEMO["messages"][0])
                bad[field] = value
                with self.subTest(field=field, value=value):
                    self.assertFalse(t.validate(bad)["ok"])

    def test_envelope_fields_are_exact_and_identifiers_nonempty(self):
        msg = DEMO["messages"][0]
        for field in ["v", "run", "kind", "source", "key", "src_ms", "recv_ms",
                      "known_ms", "body"]:
            bad = copy.deepcopy(msg)
            del bad[field]
            with self.subTest(field=field):
                got = t.validate(bad)
                self.assertEqual(got, {"ok": False, "reason": "missing_field"})
        bad = copy.deepcopy(msg)
        bad["extra"] = 1
        self.assertEqual(t.validate(bad), {"ok": False, "reason": "unknown_field"})
        for field in ["run", "source", "key"]:
            for value in ["", 1, None]:
                bad = copy.deepcopy(msg)
                bad[field] = value
                with self.subTest(field=field, value=value):
                    self.assertFalse(t.validate(bad)["ok"])

    def test_version_kind_and_kind_restriction(self):
        for value in [0, 2, True, "1", None]:
            bad = copy.deepcopy(DEMO["messages"][0])
            bad["v"] = value
            with self.subTest(v=value):
                self.assertFalse(t.validate(bad)["ok"])
        for value in ["signal", "", None, "Market", 1]:
            bad = copy.deepcopy(DEMO["messages"][0])
            bad["kind"] = value
            with self.subTest(kind=value):
                self.assertFalse(t.validate(bad)["ok"])

    def test_all_six_kinds_accept_strict_sample(self):
        for kind in _bodies():
            with self.subTest(kind=kind):
                msg = _valid(kind)
                self.assertEqual(t.validate(msg), {"ok": True, "reason": None})
                self.assertEqual(t.parse(json.dumps(msg)), msg)

    def test_key_must_match_the_contractual_composition(self):
        for kind in _bodies():
            msg = _valid(kind)
            parts = _parts(kind, msg["body"], msg["src_ms"])
            self.assertEqual(json.loads(msg["key"]), parts)
            bad = copy.deepcopy(msg)
            bad["key"] = t.make_key(parts + ["extra"])
            with self.subTest(kind=kind):
                self.assertEqual(t.validate(bad),
                                 {"ok": False, "reason": "key_mismatch"})
            bad = copy.deepcopy(msg)
            bad["key"] = json.dumps(parts)
            self.assertFalse(t.validate(bad)["ok"], "non-compact key must fail")
            bad = copy.deepcopy(msg)
            bad["key"] = json.dumps(parts, separators=(", ", ": "))
            self.assertFalse(t.validate(bad)["ok"])

    def test_odds_and_resolve_keys_use_envelope_src_ms(self):
        for kind in ["odds", "resolve"]:
            msg = _valid(kind, src_ms=17)
            self.assertEqual(json.loads(msg["key"])[-1], 17)
            bad = copy.deepcopy(msg)
            bad["src_ms"] = 18
            with self.subTest(kind=kind):
                self.assertFalse(t.validate(bad)["ok"])


class BodyContractTests(unittest.TestCase):
    def test_body_field_sets_are_exact_for_every_kind(self):
        for kind in _bodies():
            with self.subTest(kind=kind):
                bad = _valid(kind)
                bad["body"]["extra"] = 1
                self.assertEqual(t.validate(bad),
                                 {"ok": False, "reason": "unknown_field"})
                for field in _bodies()[kind]:
                    bad = _valid(kind)
                    del bad["body"][field]
                    with self.subTest(kind=kind, field=field):
                        self.assertEqual(t.validate(bad),
                                         {"ok": False, "reason": "missing_field"})

    def test_cluster_key_required_and_only_null_fills_optional(self):
        bad = _valid("trade")
        del bad["body"]["cluster"]
        self.assertFalse(t.validate(bad)["ok"])
        for value in ["", 1, [], {}]:
            bad = _valid("trade")
            bad["body"]["cluster"] = value
            with self.subTest(value=value):
                self.assertFalse(t.validate(bad)["ok"])
        good = _valid("trade")
        good["body"]["cluster"] = None
        self.assertTrue(t.validate(good)["ok"])

    def test_fixed_boolean_fields_reject_integer_lookalikes(self):
        bools = {"market": ["open"], "trade": ["verified", "timing_only"],
                 "book": ["complete"], "resolve": ["closed", "verified"]}
        for kind, fields in bools.items():
            for field in fields:
                for value in [0, 1, "true", None]:
                    bad = _valid(kind)
                    bad["body"][field] = value
                    with self.subTest(kind=kind, field=field, value=value):
                        self.assertFalse(t.validate(bad)["ok"])

    def test_fixed_integer_fields_reject_boolean_and_float(self):
        ints = {"market": ["revision"], "trade": ["height", "log_index"],
                "book": ["book_seq"]}
        for kind, fields in ints.items():
            for field in fields:
                for value in [True, 1.0, "1", None]:
                    bad = _valid(kind)
                    bad["body"][field] = value
                    with self.subTest(kind=kind, field=field, value=value):
                        self.assertFalse(t.validate(bad)["ok"])
        for kind, field in [("market", "revision"), ("trade", "height"),
                            ("book", "book_seq")]:
            bad = _valid(kind)
            bad["body"][field] = 0
            self.assertFalse(t.validate(bad)["ok"], (kind, field))
        bad = _valid("trade")
        bad["body"]["log_index"] = -1
        self.assertFalse(t.validate(bad)["ok"])

    def test_ids_are_nonempty_strings(self):
        cases = [("market", "event"), ("market", "condition"),
                 ("market", "segment"), ("market", "rules"),
                 ("trade", "wallet"), ("trade", "token"), ("trade", "tx"),
                 ("trade", "chain"), ("trade", "block_hash"),
                 ("book", "epoch"), ("book", "token"), ("odds", "group"),
                 ("resolve", "rules"), ("health", "stream"),
                 ("health", "reason")]
        for kind, field in cases:
            for value in ["", 1, None]:
                bad = _valid(kind)
                bad["body"][field] = value
                with self.subTest(kind=kind, field=field, value=value):
                    self.assertFalse(t.validate(bad)["ok"])

    def test_negative_amounts_rejected(self):
        for field in ["min_u", "rate_u"]:
            bad = _valid("market")
            bad["body"][field] = -1
            self.assertFalse(t.validate(bad)["ok"])
        for field in ["price_u", "qty_u"]:
            bad = _valid("trade")
            bad["body"][field] = -1
            self.assertFalse(t.validate(bad)["ok"])

    def test_integers_outside_signed_64_range_rejected(self):
        for kind, field in [("market", "min_u"), ("trade", "price_u"),
                            ("book", "exchange_ms")]:
            bad = _valid(kind)
            bad["body"][field] = 2 ** 63
            self.assertFalse(t.validate(bad)["ok"], (kind, field))
        bad = _valid("market")
        bad["known_ms"] = 2 ** 63
        self.assertFalse(t.validate(bad)["ok"])

    def test_tokens_are_two_nonempty_strings_not_business_uniqueness(self):
        body = _valid("market")
        body["body"]["tokens"] = ["left", "left"]
        body["key"] = t.make_key(["match-a", 1])
        self.assertTrue(t.validate(body)["ok"], "business checks belong to T03")

    def test_tokens_and_decimal_shaped_arrays(self):
        for kind in ["market", "odds", "resolve"]:
            for value in [[], ["left"], ["left", "right", "third"],
                          "left,right", [1, 2], ["left", ""]]:
                bad = _valid(kind)
                bad["body"]["tokens"] = value
                with self.subTest(kind=kind, value=value):
                    self.assertFalse(t.validate(bad)["ok"])
        for value in [[2], [2, 2, 2], [2.0, 2], ["2", 2], [True, 2]]:
            bad = _valid("odds")
            bad["body"]["decimal_u"] = value
            with self.subTest(value=value):
                self.assertFalse(t.validate(bad)["ok"])
        bad = _valid("resolve")
        bad["body"]["payout_u"] = [1000000000]
        self.assertFalse(t.validate(bad)["ok"])

    def test_ask_bid_rows_are_pairs_of_nonnegative_ints(self):
        for field in ["asks", "bids"]:
            for value in [[[500000000]], [[500000000, 2, 3]],
                          [[500000000, True]], [[500000000, -1]],
                          [[500000000, 1.0]], [[500000000, "2"]],
                          [{"price_u": 500000000, "size_u": 2}],
                          [[True, 2]], "asks"]:
                bad = _valid("book")
                bad["body"][field] = value
                with self.subTest(field=field, value=value):
                    self.assertFalse(t.validate(bad)["ok"])
        good = _valid("book")
        good["body"]["asks"] = []
        good["body"]["bids"] = []
        self.assertTrue(t.validate(good)["ok"])

    def test_enum_fields(self):
        for value in ["BUY", "SELL"]:
            body = _valid("trade")
            body["body"]["side"] = value
            self.assertTrue(t.validate(body)["ok"])
        for value in ["buy", "", None, "BUY ", 1]:
            body = _valid("trade")
            body["body"]["side"] = value
            self.assertFalse(t.validate(body)["ok"])
        for value in ["up", "gap", "down"]:
            body = _valid("health")
            body["body"]["state"] = value
            body["key"] = t.make_key(["books", 1, value])
            self.assertTrue(t.validate(body)["ok"])
        body = _valid("health")
        body["body"]["state"] = "ok"
        self.assertFalse(t.validate(body)["ok"])

    def test_non_object_values_and_extra_nested_dicts_rejected(self):
        for value in [None, [], "body", 1]:
            bad = _valid("health")
            bad["body"] = value
            self.assertFalse(t.validate(bad)["ok"])
        bad = _valid("health")
        bad["body"]["nested"] = {"x": 1}
        self.assertEqual(t.validate(bad), {"ok": False, "reason": "unknown_field"})
        for value in [None, [], 1]:
            self.assertEqual(t.validate(value)["ok"], False)


if __name__ == "__main__":
    unittest.main()
