"""T02 synthetic counterexamples for the isolated V8 SQLite store.

Only temporary databases; no network, ledger, clock or runtime data.
"""
import copy
import json
import os
import sqlite3
import tempfile
import unittest
from pathlib import Path

import v8_store as st
import v8_types as vt

ROOT = Path(__file__).resolve().parent.parent
DEMO = json.loads((ROOT / "docs" / "v8" / "05-demo-input.json").read_text(encoding="utf-8"))
MANIFEST = copy.deepcopy(DEMO["manifest"])
MESSAGES = copy.deepcopy(DEMO["messages"])
RUN = MANIFEST["run"]
T = 1800000000000
CAP = 100000 * 10 ** 9


def _conn(path):
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    return conn


class TempCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = os.path.join(self.tmp.name, "v8.sqlite3")
        self.manifest = copy.deepcopy(MANIFEST)

    def init_store(self):
        st.init(self.path, self.manifest)

    def rows(self, sql, args=()):
        conn = _conn(self.path)
        try:
            return [dict(row) for row in conn.execute(sql, args).fetchall()]
        finally:
            conn.close()

    def scalar(self, sql, args=()):
        conn = _conn(self.path)
        try:
            return conn.execute(sql, args).fetchone()[0]
        finally:
            conn.close()


class InitTests(TempCase):
    def test_init_creates_contract_tables_and_run(self):
        self.init_store()
        names = {r["name"] for r in self.rows(
            "SELECT name FROM sqlite_master WHERE type = 'table'")}
        self.assertTrue({"runs", "messages", "faults", "cursor", "targets",
                         "quotes", "fills", "decisions", "decision_clusters",
                         "settlements", "ext_cuts"} <= names, names)
        run = self.rows("SELECT run,schema_v,phase,manifest_json,created_ms FROM runs")
        self.assertEqual(len(run), 1)
        self.assertEqual(run[0]["run"], RUN)
        self.assertEqual(run[0]["schema_v"], 1)
        self.assertEqual(run[0]["phase"], "demo")
        self.assertEqual(json.loads(run[0]["manifest_json"]), self.manifest)
        self.assertEqual(run[0]["created_ms"], self.manifest["asof_ms"])
        self.assertEqual(self.scalar("SELECT count(*) FROM messages"), 0)
        self.assertEqual(self.scalar("SELECT count(*) FROM cursor"), 0)

    def test_same_manifest_twice_is_idempotent(self):
        self.init_store()
        self.init_store()
        self.assertEqual(self.scalar("SELECT count(*) FROM runs"), 1)

    def test_different_manifest_or_schema_is_refused(self):
        self.init_store()
        changed = copy.deepcopy(self.manifest)
        changed["asof_ms"] += 1
        with self.assertRaises(ValueError):
            st.init(self.path, changed)
        for value in (2, 0, True, "1"):
            manifest = copy.deepcopy(self.manifest)
            manifest["schema_v"] = value
            with self.subTest(schema_v=value):
                with self.assertRaises(ValueError):
                    st.init(self.path, manifest)
                with self.assertRaises(ValueError):
                    st.init(os.path.join(self.tmp.name, "other-%r.db" % (value,)), manifest)

    def test_foreign_database_and_tampered_schema_are_refused(self):
        other = os.path.join(self.tmp.name, "foreign.db")
        conn = sqlite3.connect(other)
        conn.execute("CREATE TABLE unrelated (x)")
        conn.commit()
        conn.close()
        with self.assertRaises(ValueError):
            st.init(other, self.manifest)
        self.init_store()
        conn = sqlite3.connect(self.path)
        conn.execute("UPDATE runs SET schema_v = 2")
        conn.commit()
        conn.close()
        with self.assertRaises(ValueError):
            st.init(self.path, self.manifest)
        with self.assertRaises(ValueError):
            st.load_after(self.path, 0, 1)

    def test_manifest_shape_is_checked_before_a_database_is_created(self):
        for key in ("run", "schema_v", "phase"):
            manifest = copy.deepcopy(self.manifest)
            del manifest[key]
            with self.subTest(missing=key):
                with self.assertRaises(ValueError):
                    st.init(self.path, manifest)
        for bad in ["", " ", 1, None]:
            manifest = copy.deepcopy(self.manifest)
            manifest["run"] = bad
            with self.assertRaises(ValueError):
                st.init(self.path, manifest)
        manifest = copy.deepcopy(self.manifest)
        manifest["asof_ms"] = True
        with self.assertRaises(ValueError):
            st.init(self.path, manifest)
        self.assertFalse(os.path.exists(self.path))


def _target(trigger_ms=1000, event="e1", token="left", signal=None, horizon_ms=0):
    condition = "c-" + event
    return {"run": RUN, "target": vt.make_key(
                [RUN, "market", event, condition, token, signal, horizon_ms, trigger_ms]),
            "lane": "market", "event": event, "condition": condition,
            "token": token, "signal": signal, "trigger_ms": trigger_ms,
            "due_ms": trigger_ms, "stop_ms": trigger_ms + 1500,
            "horizon_ms": horizon_ms, "ref_u": 500000000, "segment": "demo"}


def _quote(target, check_ms=1000):
    return {"target": target, "status": "FULL", "reason": "ok",
            "book_seq_ref": 1, "check_ms": check_ms, "age_ms": 0,
            "coverage_ok": 1}


def _fill(target):
    return {"target": target, "budget_u": 100000000000, "policy": "fixed-100",
            "state": "FULL", "cost_u": 100000000000, "fee_u": 0,
            "shares_u": 200000000000, "worst_u": 500000000, "reason": "ok"}


def _decision_pair(target, event="e1", arm="COPY", at_ms=1000,
                   cluster="k1", capital=CAP, is_trigger=1):
    decision = {"run": RUN, "arm": arm, "capital_u": capital, "event": event,
                "target": target, "at_ms": at_ms, "cluster": cluster,
                "segment": "demo", "budget_u": 101000000000,
                "cost_u": 100000000000, "shares_u": 200000000000,
                "reason": "opened"}
    member = {"run": RUN, "arm": arm, "capital_u": capital, "event": event,
              "cluster": cluster, "is_trigger": is_trigger}
    return decision, member


def _settlement(event="e1", arm="COPY", known_ms=4000,
                payout_u=200000000000, pnl_u=100000000000, capital=CAP):
    return {"run": RUN, "arm": arm, "capital_u": capital, "event": event,
            "known_ms": known_ms, "payout_u": payout_u, "pnl_u": pnl_u}


class BaseStoreTests(TempCase):
    def setUp(self):
        super().setUp()
        self.init_store()
        st.append_batch(self.path, "demo", copy.deepcopy(MESSAGES))

    def demo_cursor(self):
        got = self.rows("SELECT last_seq,watermark_ms FROM cursor WHERE stream = ?", ("demo",))
        self.assertEqual(len(got), 1)
        return got[0]


class AppendTests(BaseStoreTests):
    def test_append_assigns_increasing_seq_and_is_idempotent(self):
        got = st.append_batch(self.path, "demo", copy.deepcopy(MESSAGES))
        self.assertEqual(got, {"inserted": 0, "duplicate": 3, "conflict": 0})
        self.assertEqual(self.scalar("SELECT count(*) FROM messages"), 3)
        loaded = st.load_after(self.path, 0, 10)
        self.assertEqual([r["seq"] for r in loaded], [1, 2, 3])
        for row, original in zip(loaded, MESSAGES):
            self.assertEqual({k: v for k, v in row.items() if k != "seq"}, original)
            self.assertEqual(row["seq"], loaded.index(row) + 1)

    def test_load_after_is_strictly_by_seq_and_limited(self):
        self.assertEqual([r["seq"] for r in st.load_after(self.path, 0, 2)], [1, 2])
        self.assertEqual([r["seq"] for r in st.load_after(self.path, 1, 9)], [2, 3])
        self.assertEqual(st.load_after(self.path, 3, 9), [])
        self.assertEqual(st.load_after(self.path, 0, 0), [])
        for seq, limit in [(-1, 1), (0, -1), (True, 1), (0, True), (1.0, 1)]:
            with self.subTest(seq=seq, limit=limit), self.assertRaises(ValueError):
                st.load_after(self.path, seq, limit)

    def test_invalid_or_foreign_run_batch_rolls_back_the_whole_batch(self):
        bad = copy.deepcopy(MESSAGES[0])
        bad["known_ms"] -= 1
        self.assertFalse(vt.validate(bad)["ok"])
        with self.assertRaises(ValueError):
            st.append_batch(self.path, "demo", [copy.deepcopy(MESSAGES[1]), bad])
        foreign = copy.deepcopy(MESSAGES[0])
        foreign["run"] = "other-run"
        with self.assertRaises(ValueError):
            st.append_batch(self.path, "demo", [copy.deepcopy(MESSAGES[1]), foreign])
        self.assertEqual(self.scalar("SELECT count(*) FROM messages"), 3)
        self.assertEqual(self.demo_cursor()["last_seq"], 3)
        self.assertEqual(self.scalar("SELECT count(*) FROM faults"), 0)

    def test_cursor_last_seq_and_watermark_follow_new_messages_only(self):
        got = self.demo_cursor()
        self.assertEqual(got["last_seq"], 3)
        self.assertEqual(got["watermark_ms"], max(m["known_ms"] for m in MESSAGES))
        st.append_batch(self.path, "demo", copy.deepcopy(MESSAGES))
        self.assertEqual(self.demo_cursor(), got)
        later = copy.deepcopy(MESSAGES[1])
        later["body"]["book_seq"] = 2
        later["key"] = vt.make_key(["match-a", "left", "a", 2])
        later["src_ms"] = T + 10
        later["recv_ms"] = T + 10
        later["known_ms"] = T + 10
        self.assertTrue(vt.validate(later)["ok"])
        self.assertEqual(st.append_batch(self.path, "demo", [later]),
                         {"inserted": 1, "duplicate": 0, "conflict": 0})
        got = self.demo_cursor()
        self.assertEqual(got["last_seq"], 4)
        self.assertEqual(got["watermark_ms"], T + 10)
        self.assertEqual([r["seq"] for r in st.load_after(self.path, 0, 10)],
                         [1, 2, 3, 4])

    def test_conflict_keeps_first_row_and_records_one_fault(self):
        bad = copy.deepcopy(MESSAGES[1])
        bad["body"]["asks"] = [[500000000, 1]]
        self.assertTrue(vt.validate(bad)["ok"])
        got = st.append_batch(self.path, "demo", [bad])
        self.assertEqual(got, {"inserted": 0, "duplicate": 0, "conflict": 1})
        loaded = st.load_after(self.path, 0, 10)
        self.assertEqual(loaded[1]["body"], MESSAGES[1]["body"])
        self.assertEqual(self.scalar("SELECT count(*) FROM messages"), 3)
        faults = self.rows("SELECT run,seq,reason,event,detail_code FROM faults")
        self.assertEqual(len(faults), 1)
        self.assertEqual(faults[0]["run"], RUN)
        self.assertEqual(faults[0]["seq"], 2)
        self.assertEqual(faults[0]["reason"], "conflict")
        self.assertIsNone(faults[0]["event"])
        self.assertIsInstance(faults[0]["detail_code"], str)
        # Repeating the same conflicting input does not create another fact.
        self.assertEqual(st.append_batch(self.path, "demo", [bad])["conflict"], 1)
        self.assertEqual(self.scalar("SELECT count(*) FROM faults"), 1)
        self.assertEqual(self.demo_cursor()["last_seq"], 3)

    def test_duplicate_ignores_receipt_times_but_changed_content_but_conflicts(self):
        dup = copy.deepcopy(MESSAGES[0])
        dup["recv_ms"] += 10
        dup["known_ms"] += 20
        self.assertTrue(vt.validate(dup)["ok"])
        self.assertEqual(st.append_batch(self.path, "demo", [dup]),
                         {"inserted": 0, "duplicate": 1, "conflict": 0})
        self.assertEqual(self.demo_cursor()["last_seq"], 3)
        changed_source_time = copy.deepcopy(MESSAGES[0])
        changed_source_time["src_ms"] -= 1
        self.assertTrue(vt.validate(changed_source_time)["ok"])
        self.assertEqual(st.append_batch(self.path, "demo", [changed_source_time]),
                         {"inserted": 0, "duplicate": 0, "conflict": 1})
        changed_body = copy.deepcopy(MESSAGES[0])
        changed_body["body"]["min_u"] = 2000000000
        self.assertTrue(vt.validate(changed_body)["ok"])
        self.assertEqual(st.append_batch(self.path, "demo", [changed_body]),
                         {"inserted": 0, "duplicate": 0, "conflict": 1})
        loaded = st.load_after(self.path, 0, 10)
        self.assertEqual(loaded[0]["body"], MESSAGES[0]["body"])

    def test_same_content_from_another_source_is_a_distinct_message(self):
        other = copy.deepcopy(MESSAGES[0])
        other["source"] = "demo-other"
        self.assertEqual(st.append_batch(self.path, "demo", [other]),
                         {"inserted": 1, "duplicate": 0, "conflict": 0})
        self.assertEqual(self.scalar("SELECT count(*) FROM messages"), 4)

    def test_write_in_tx_requires_and_uses_the_callers_transaction(self):
        path = os.path.join(self.tmp.name, "tx.db")
        st.init(path, copy.deepcopy(self.manifest))
        conn = sqlite3.connect(path, isolation_level=None)
        self.addCleanup(conn.close)
        conn.execute("PRAGMA foreign_keys = ON")
        with self.assertRaises(ValueError):
            st.write_in_tx(conn, "demo", copy.deepcopy(MESSAGES))
        conn.execute("BEGIN IMMEDIATE")
        got = st.write_in_tx(conn, "demo", copy.deepcopy(MESSAGES))
        self.assertEqual(got["inserted"], 3)
        reader = sqlite3.connect(path)
        self.addCleanup(reader.close)
        self.assertEqual(reader.execute("SELECT count(*) FROM messages").fetchone()[0], 0)
        self.assertEqual(conn.execute("SELECT count(*) FROM messages").fetchone()[0], 3)
        conn.execute("ROLLBACK")
        self.assertEqual(reader.execute("SELECT count(*) FROM messages").fetchone()[0], 0)
        conn.execute("BEGIN IMMEDIATE")
        st.write_in_tx(conn, "demo", copy.deepcopy(MESSAGES))
        conn.execute("COMMIT")
        self.assertEqual(reader.execute("SELECT count(*) FROM messages").fetchone()[0], 3)
        self.assertEqual(reader.execute("SELECT last_seq FROM cursor WHERE stream='demo'").fetchone()[0], 3)

    def test_cursor_failure_during_append_rolls_back_messages(self):
        conn = sqlite3.connect(self.path)
        conn.execute("CREATE TRIGGER no_cursor BEFORE INSERT ON cursor "
                     "BEGIN SELECT RAISE(ABORT, 'inject'); END")
        conn.commit()
        conn.close()
        newer = copy.deepcopy(MESSAGES[1])
        newer["body"]["book_seq"] = 2
        newer["key"] = vt.make_key(["match-a", "left", "a", 2])
        newer["src_ms"] = T + 10
        newer["recv_ms"] = T + 10
        newer["known_ms"] = T + 10
        with self.assertRaises(sqlite3.DatabaseError):
            st.append_batch(self.path, "demo-new", [newer])
        self.assertEqual(self.scalar("SELECT count(*) FROM messages"), 3)
        self.assertEqual(self.demo_cursor()["last_seq"], 3)
        self.assertEqual(self.scalar("SELECT count(*) FROM cursor"), 1)


class CommitResultsTests(BaseStoreTests):
    def test_commit_results_persists_rows_and_is_idempotent(self):
        target = _target()
        rows = {"targets": [target], "quotes": [_quote(target["target"])],
                "fills": [_fill(target["target"])]}
        self.assertIsNone(st.commit_results(self.path, "demo", 3, T, rows))
        self.assertEqual(self.scalar("SELECT count(*) FROM targets"), 1)
        self.assertEqual(self.scalar("SELECT count(*) FROM quotes"), 1)
        self.assertEqual(self.scalar("SELECT count(*) FROM fills"), 1)
        self.assertIsNone(st.commit_results(self.path, "demo", 3, T, rows))
        self.assertEqual(self.scalar("SELECT count(*) FROM targets"), 1)
        self.assertEqual(self.scalar("SELECT count(*) FROM quotes"), 1)
        self.assertEqual(self.scalar("SELECT count(*) FROM fills"), 1)
        # foreign_keys is connection-local; _write enables it for its connection.

    def test_unknown_table_extra_field_and_bad_types_are_refused(self):
        target = _target()
        with self.assertRaises(ValueError):
            st.commit_results(self.path, "demo", 3, T, {"books": []})
        bad_target = dict(target, extra=1)
        with self.assertRaises(ValueError):
            st.commit_results(self.path, "demo", 3, T, {"targets": [bad_target]})
        bad_quote = _quote(target["target"])
        del bad_quote["reason"]
        with self.assertRaises(ValueError):
            st.commit_results(self.path, "demo", 3, T,
                              {"targets": [target], "quotes": [bad_quote]})
        bad_flag = _quote(target["target"])
        bad_flag["coverage_ok"] = 2
        with self.assertRaises(ValueError):
            st.commit_results(self.path, "demo", 3, T,
                              {"targets": [target], "quotes": [bad_flag]})
        bad_int = dict(target, horizon_ms=True)
        with self.assertRaises(ValueError):
            st.commit_results(self.path, "demo", 3, T, {"targets": [bad_int]})
        self.assertEqual(self.scalar("SELECT count(*) FROM targets"), 0)
        self.assertEqual(self.scalar("SELECT count(*) FROM quotes"), 0)

    def test_same_primary_key_with_new_content_rolls_back_the_whole_batch(self):
        target = _target()
        quote = _quote(target["target"])
        st.commit_results(self.path, "demo", 3, T,
                          {"targets": [target], "quotes": [quote]})
        new_target = _target(trigger_ms=2000, token="right")
        changed = copy.deepcopy(quote)
        changed["status"] = "MISSING"
        with self.assertRaises(ValueError):
            st.commit_results(self.path, "demo", 3, T,
                              {"targets": [new_target], "quotes": [changed]})
        self.assertEqual(self.scalar("SELECT count(*) FROM targets"), 1)
        self.assertEqual(self.scalar("SELECT status FROM quotes"), "FULL")
        self.assertEqual(self.scalar("SELECT count(*) FROM quotes"), 1)

    def test_cursor_can_only_move_forward_and_not_past_messages(self):
        target = _target()
        st.commit_results(self.path, "demo", 3, T, {"targets": [target]})
        for last_seq, watermark in [(2, T), (3, T - 1), (4, T)]:
            with self.subTest(last_seq=last_seq, watermark=watermark), \
                    self.assertRaises(ValueError):
                st.commit_results(self.path, "demo", last_seq, watermark, {})
        self.assertEqual(self.demo_cursor(), {"last_seq": 3, "watermark_ms": T})
        st.commit_results(self.path, "demo", 3, T + 1, {})
        self.assertEqual(self.demo_cursor(), {"last_seq": 3, "watermark_ms": T + 1})

    def test_cursor_failure_after_fact_writes_rolls_back_both(self):
        conn = sqlite3.connect(self.path)
        conn.execute("CREATE TRIGGER no_watermark BEFORE UPDATE ON cursor "
                     "BEGIN SELECT RAISE(ABORT, 'inject'); END")
        conn.commit()
        conn.close()
        target = _target()
        with self.assertRaises(sqlite3.DatabaseError):
            st.commit_results(self.path, "demo", 3, T, {"targets": [target]})
        self.assertEqual(self.scalar("SELECT count(*) FROM targets"), 0)
        self.assertEqual(self.demo_cursor(), {"last_seq": 3, "watermark_ms": T})
        conn = sqlite3.connect(self.path)
        conn.execute("DROP TRIGGER no_watermark")
        conn.commit()
        conn.close()
        st.commit_results(self.path, "demo", 3, T, {"targets": [target]})
        self.assertEqual(self.scalar("SELECT count(*) FROM targets"), 1)

    def test_quotes_and_fills_need_a_target_and_rows_need_this_run(self):
        quote = _quote("missing-target")
        with self.assertRaises(sqlite3.IntegrityError):
            st.commit_results(self.path, "demo", 3, T, {"quotes": [quote]})
        wrong_run = _target()
        wrong_run["run"] = "some-other-run"
        with self.assertRaises(ValueError):
            st.commit_results(self.path, "demo", 3, T, {"targets": [wrong_run]})
        self.assertEqual(self.scalar("SELECT count(*) FROM quotes"), 0)
        self.assertEqual(self.scalar("SELECT count(*) FROM targets"), 0)

    def test_decisions_require_exactly_one_matching_trigger_cluster(self):
        target = _target()["target"]
        decision, member = _decision_pair(target)
        with self.assertRaises(ValueError):
            st.commit_results(self.path, "demo", 3, T, {
                "targets": [_target()], "decisions": [decision]})
        self.assertEqual(self.scalar("SELECT count(*) FROM decisions"), 0)
        for arm, members in [
                ("NO_TRIGGER", [dict(member, is_trigger=0)]),
                ("TWO_TRIGGERS", [member, dict(member, cluster="k2", is_trigger=1)]),
                ("WRONG_CLUSTER", [dict(member, is_trigger=0),
                                   dict(member, cluster="k2", is_trigger=1)])]:
            decision, arm_member = _decision_pair(target, arm=arm)
            members = [dict(m, arm=arm) for m in members]
            with self.subTest(arm=arm), self.assertRaises(ValueError):
                st.commit_results(self.path, "demo", 3, T, {
                    "targets": [_target()], "decisions": [decision],
                    "decision_clusters": members})
            self.assertEqual(self.scalar("SELECT count(*) FROM decisions"), 0)
        decision, member = _decision_pair(target)
        st.commit_results(self.path, "demo", 3, T, {
            "targets": [_target()], "decisions": [decision],
            "decision_clusters": [member]})
        self.assertEqual(self.scalar("SELECT count(*) FROM decisions"), 1)
        self.assertEqual(self.scalar("SELECT count(*) FROM decision_clusters"), 1)
        orphan = dict(member, arm="NO_DECISION", event="e9")
        with self.assertRaises(sqlite3.IntegrityError):
            st.commit_results(self.path, "demo", 3, T, {"decision_clusters": [orphan]})


class CutAndReadWindowTests(BaseStoreTests):
    def seed_window(self):
        a = _target(1000, "e1")
        b = _target(2000, "e1", "right")
        c = _target(3000, "e2")
        targets = [a, b, c]
        quotes = [_quote(t["target"], t["trigger_ms"]) for t in targets]
        fills = [_fill(t["target"]) for t in targets]
        d1, m1 = _decision_pair(a["target"], "e1", "COPY", 1000)
        d2, m2 = _decision_pair(b["target"], "e1", "FAST", 2000)
        d3, m3 = _decision_pair(c["target"], "e2", "COPY", 3000)
        settlements = [_settlement("e1", "COPY", 4000),
                       _settlement("e1", "FAST", 5000),
                       _settlement("e2", "COPY", 4500)]
        st.commit_results(self.path, "demo", 3, T, {
            "targets": targets, "quotes": quotes, "fills": fills,
            "decisions": [d1, d2, d3], "decision_clusters": [m1, m2, m3],
            "settlements": settlements})
        return a["target"], b["target"], c["target"]

    def test_read_window_filters_by_target_trigger_and_decision_at(self):
        a, b, c = self.seed_window()
        st.seal_cut(self.path, "cut-1", 4000)
        got = st.read_window(self.path, 1000, 3000, 4000, "cut-1")
        self.assertEqual({t["target"] for t in got["targets"]}, {a, b})
        self.assertEqual([t["trigger_ms"] for t in got["targets"]], [1000, 2000])
        self.assertEqual({q["target"] for q in got["quotes"]}, {a, b})
        self.assertEqual({f["target"] for f in got["fills"]}, {a, b})
        self.assertEqual({(d["arm"], d["event"]) for d in got["decisions"]},
                         {("COPY", "e1"), ("FAST", "e1")})
        self.assertEqual({(d["arm"], d["event"]) for d in got["decision_clusters"]},
                         {("COPY", "e1"), ("FAST", "e1")})
        self.assertEqual({(s["arm"], s["event"]) for s in got["settlements"]},
                         {("COPY", "e1")})
        self.assertEqual(got["messages"], [])
        self.assertEqual(set(got), {"messages", "faults", "targets", "quotes",
                                    "fills", "decisions", "decision_clusters",
                                    "settlements"})

    def test_read_window_requires_existing_matching_frozen_cut_and_bounds(self):
        self.seed_window()
        with self.assertRaises(ValueError):
            st.read_window(self.path, 1000, 3000, 4000, "absent")
        st.seal_cut(self.path, "cut-1", 4000)
        for args in [(1000, 3000, 4001, "cut-1"), (1000, 4001, 4000, "cut-1"),
                     (3000, 1000, 4000, "cut-1"), (-1, 3000, 4000, "cut-1"),
                     (True, 3000, 4000, "cut-1"), (1000, 3000, 4000, "")]:
            with self.subTest(args=args), self.assertRaises(ValueError):
                st.read_window(self.path, *args)
        self.assertEqual(st.read_window(self.path, 3000, 3000, 4000, "cut-1")["targets"], [])

    def test_tampered_cut_state_or_versions_is_refused(self):
        self.seed_window()
        st.seal_cut(self.path, "cut-1", 4000)
        conn = sqlite3.connect(self.path)
        conn.execute("UPDATE ext_cuts SET state = ? WHERE cut_id = ?", ("draft", "cut-1"))
        conn.commit()
        conn.close()
        with self.assertRaises(ValueError):
            st.read_window(self.path, 1000, 3000, 4000, "cut-1")
        conn = sqlite3.connect(self.path)
        conn.execute("UPDATE ext_cuts SET state = ? WHERE cut_id = ?", ("sealed", "cut-1"))
        conn.execute("UPDATE ext_cuts SET versions_json = ? WHERE cut_id = ?",
                     ('{"schema_v":1}', "cut-1"))
        conn.commit()
        conn.close()
        with self.assertRaises(ValueError):
            st.read_window(self.path, 1000, 3000, 4000, "cut-1")

    def test_old_cut_stays_frozen_after_new_rows_and_new_cut_sees_them(self):
        a, b, c = self.seed_window()
        st.seal_cut(self.path, "cut-1", 4000)
        before = st.read_window(self.path, 1000, 3000, 4000, "cut-1")
        extra = _target(1500, "e3")
        st.commit_results(self.path, "demo", 3, T, {
            "targets": [extra], "quotes": [_quote(extra["target"], 1500)]})
        after = st.read_window(self.path, 1000, 3000, 4000, "cut-1")
        self.assertEqual(after, before)
        st.seal_cut(self.path, "cut-2", 5000)
        newer = st.read_window(self.path, 1000, 3000, 5000, "cut-2")
        self.assertIn(extra["target"], {t["target"] for t in newer["targets"]})

    def test_cut_input_seq_caps_message_visibility_until_a_new_cut(self):
        window = (1799999999000, 1800000000000)
        st.seal_cut(self.path, "cut-1", T + 100)
        before = st.read_window(self.path, window[0], window[1], T + 100, "cut-1")
        self.assertEqual([m["seq"] for m in before["messages"]], [1])
        self.assertEqual(before["messages"][0]["body"], MESSAGES[0]["body"])
        new = copy.deepcopy(MESSAGES[0])
        new["body"]["revision"] = 2
        new["key"] = vt.make_key(["match-a", 2])
        new["src_ms"] = new["recv_ms"] = new["known_ms"] = 1799999999500
        self.assertTrue(vt.validate(new)["ok"])
        self.assertEqual(st.append_batch(self.path, "demo", [new])["inserted"], 1)
        after = st.read_window(self.path, window[0], window[1], T + 100, "cut-1")
        self.assertEqual(after, before)
        st.seal_cut(self.path, "cut-2", T + 100)
        newer = st.read_window(self.path, window[0], window[1], T + 100, "cut-2")
        self.assertEqual([m["seq"] for m in newer["messages"]], [1, 4])

    def test_late_conflict_after_cut_does_not_change_old_cut_faults(self):
        st.seal_cut(self.path, "cut-1", 4000)
        before = st.read_window(self.path, 0, 4000, 4000, "cut-1")
        self.assertEqual(before["faults"], [])
        bad = copy.deepcopy(MESSAGES[1])
        bad["body"]["asks"] = [[500000000, 1]]
        self.assertTrue(vt.validate(bad)["ok"])
        self.assertEqual(st.append_batch(self.path, "demo", [bad])["conflict"], 1)
        after = st.read_window(self.path, 0, 4000, 4000, "cut-1")
        self.assertEqual(after, before)
        self.assertEqual(self.scalar("SELECT count(*) FROM faults"), 1)
        st.seal_cut(self.path, "cut-2", 4000)
        newer = st.read_window(self.path, 0, 4000, 4000, "cut-2")
        self.assertEqual(len(newer["faults"]), 1)

    def test_seal_cut_is_idempotent_and_never_rewrites_a_cut(self):
        self.seed_window()
        st.seal_cut(self.path, "cut-1", 4000)
        st.seal_cut(self.path, "cut-1", 4000)
        self.assertEqual(self.scalar("SELECT count(*) FROM ext_cuts"), 1)
        st.commit_results(self.path, "demo", 3, T, {"targets": [_target(1500, "e3")]})
        with self.assertRaises(ValueError):
            st.seal_cut(self.path, "cut-1", 4000)
        with self.assertRaises(ValueError):
            st.seal_cut(self.path, "cut-1", 5000)
        self.assertEqual(self.scalar("SELECT count(*) FROM ext_cuts"), 1)


if __name__ == "__main__":
    unittest.main()
