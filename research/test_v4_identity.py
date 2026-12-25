import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import v4_identity as identity


SHORT = "0x" + "A" * 62
FULL = "0x00" + "a" * 62


def row(**changes) -> dict:
    data = dict(condition_id=SHORT, token_id="123", event_slug="fixture", outcome_index=0,
                outcome="Home", transaction_hash="0x"+"5"*64)
    return dict(data, **changes)


def market(**changes) -> dict:
    data = dict(conditionId=FULL, clobTokenIds=json.dumps(["123", "456"]),
                outcomes=["Home", "Away"], events=[{"slug": "fixture", "id": "1"}])
    return dict(data, **changes)


class IdentityTests(unittest.TestCase):
    def test_empty_standard_or_malformed_never_queries(self):
        good = row(condition_id=FULL)
        self.assertEqual(identity.repair([], self.fail), ([], []))
        self.assertEqual(identity.repair([good], self.fail), ([good], []))
        rows = [row(condition_id=v) for v in (None, "0x", "garbage", "0xF ", FULL+"a")]
        rows += [row(token_id=t) for t in (None, 123, "123&limit=1", "00123")]
        result, audit = identity.repair(rows, self.fail)
        self.assertEqual(result, rows)
        self.assertEqual(len(audit), len(rows))
        self.assertTrue(all(e["canonical"] is None for e in audit))

    def test_incomplete_trade_side_identity_skips_lookup(self):
        rows = [row(event_slug="", outcome="", outcome_index=999), row(outcome=None),
                row(outcome_index=999), row(outcome_index=False), row(event_slug="   ")]
        result, audit = identity.repair(rows, self.fail)
        self.assertEqual(result, rows)
        self.assertEqual(audit[0]["invalid_fields"], ["event_slug", "outcome", "outcome_index"])
        self.assertEqual([e["reason"] for e in audit], ["invalid_event_slug", "invalid_outcome",
                         "invalid_outcome_index", "invalid_outcome_index", "invalid_event_slug"])
        self.assertTrue(all(e["source"] is None for e in audit))

    def test_normalization_is_copy_only_and_bound_to_each_trade(self):
        rows = [row(), row(event_slug="other"), row(token_id="456", outcome_index=1, outcome="Away"),
                row(condition_id=FULL)]
        def lookup(tokens):
            self.assertEqual(tokens, ["123", "456"])
            return [market()]
        result, audit = identity.repair(rows, lookup)
        self.assertEqual([r["condition_id"] for r in result], [FULL, SHORT, FULL, FULL])
        self.assertEqual(rows[0]["condition_id"], SHORT)
        self.assertEqual([e["reason"] for e in audit], ["verified", "event_mismatch", "verified"])
        self.assertEqual((audit[0]["original"], audit[0]["canonical"], audit[0]["tx"]),
                         (SHORT, FULL, rows[0]["transaction_hash"]))
        json.dumps(audit, allow_nan=False)

    def test_mismatch_fails_closed(self):
        for r in [row(condition_id="0x1"), row(event_slug=None), row(outcome="Away"),
                  row(outcome_index=1), row(outcome_index=False), row(outcome_index="0")]:
            result, audit = identity.repair([r], lambda _: [market()])
            self.assertEqual(result, [r])
            self.assertIsNone(audit[0]["canonical"])
        for bad in [market(conditionId=SHORT), market(events=[]), market(events=[{},{}]),
                    market(clobTokenIds=["123","123"]), market(clobTokenIds=["456","789"]),
                    market(outcomes=["Home", "Home"]), market(outcomes="bad"), market(outcomes=["Home"])]:
            result, audit = identity.repair([row()], lambda _: [bad])
            self.assertEqual(result, [row()])
            self.assertNotEqual(audit[0]["reason"], "verified")

    def test_ambiguity_and_partial_failure(self):
        for page in ([], None, [market(),market()], [market(),{}], [market(),market(conditionId="0x"+"c"*64)]):
            self.assertEqual(identity.repair([row()], lambda _:page)[0], [row()])
        with patch("v4_identity.time.sleep"), patch("v4_identity.urlopen") as get:
            response = get.return_value.__enter__.return_value
            response.read.return_value = json.dumps([market(closed=True)])
            get.side_effect = [get.return_value, TimeoutError()]
            result, audit = identity.repair([row()])
            self.assertEqual(get.call_count, 2)
            for req, flag in zip(get.call_args_list, ["true", "false"]):
                self.assertIn("closed="+flag, req.args[0].full_url)
                self.assertIn("clob_token_ids=123", req.args[0].full_url)
            self.assertEqual(result, [row()])
            self.assertEqual(audit[0]["reason"], "lookup_error")

    def test_conflicting_pairs_for_one_condition(self):
        rows = [row(), row(token_id="789")]
        result, audit = identity.repair(rows, lambda _: [market(),market(clobTokenIds=["789","100"])])
        self.assertEqual(result, rows)
        self.assertTrue(all(a["reason"] == "conflicting_identity" for a in audit))

    def test_batched_lookup(self):
        batches = []
        def get(tokens):
            batches.append(len(tokens))
            return [market(conditionId=f"0x{int(t):064x}", clobTokenIds=[t, str(int(t)+10000)]) for t in tokens]
        rows = [row(token_id=str(i),condition_id=f"0x{i:062x}") for i in range(1,2*identity.BATCH + 2)]
        result, audit = identity.repair(rows, get)
        self.assertEqual(batches, [identity.BATCH,identity.BATCH,1])
        self.assertTrue(all(e["condition_id"] == f"0x{i:064x}" for i, e in enumerate(result, 1)))
        self.assertEqual(len(audit), len(rows))

    def test_cache_rechecks_identity_and_time(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / "cache.sqlite"
            with patch("v4_identity._now",return_value=100):
                identity.repair([row(outcome="other")], lambda _: [market()], path)
                result, audit = identity.repair([row()], lambda _: [market()], path)
                self.assertEqual(audit[0]["source"], "lookup")
            with patch("v4_identity._now",return_value=200):
                result, audit = identity.repair([row(), row(event_slug="other"), row(condition_id="0x1")], self.fail, path)
                self.assertEqual([e["reason"] for e in audit], ["verified","event_mismatch","condition_mismatch"])
                self.assertEqual((audit[0]["source"],audit[0]["observed_ms"]), ("cache",100))
            for at in (50, 100+identity.CACHE_MS):
                with patch("v4_identity._now",return_value=at):
                    self.assertEqual(identity.repair([row()],lambda _: [],path)[0], [row()])
