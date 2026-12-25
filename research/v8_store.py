"""V8 T02: isolated SQLite ledger, idempotent writes and sealed read cuts.

Pure input validation comes from v8_types. Only this module touches SQLite.
No network, wall clock, environment data or runtime ledger is used.

The fixed interface also requires read_window to reject an unknown cut; because
the card names no cut-creation call, this module exposes the minimal helper
seal_cut(db, cut_id, asof_ms) to persist the frozen cut later cards consume.
"""
import hashlib
import json
import sqlite3
from contextlib import contextmanager

import v8_types as vt

SCHEMA_V = 1
RUN = "run"
RESULT_TABLES = ("targets", "quotes", "fills", "decisions",
                 "decision_clusters", "settlements")

TABLE_FIELDS = {
    "targets": ("run", "target", "lane", "event", "condition", "token",
                "signal", "trigger_ms", "due_ms", "stop_ms", "horizon_ms",
                "ref_u", "segment"),
    "quotes": ("target", "status", "reason", "book_seq_ref", "check_ms",
               "age_ms", "coverage_ok"),
    "fills": ("target", "budget_u", "policy", "state", "cost_u", "fee_u",
              "shares_u", "worst_u", "reason"),
    "decisions": ("run", "arm", "capital_u", "event", "target", "at_ms",
                  "cluster", "segment", "budget_u", "cost_u", "shares_u",
                  "reason"),
    "decision_clusters": ("run", "arm", "capital_u", "event", "cluster",
                          "is_trigger"),
    "settlements": ("run", "arm", "capital_u", "event", "known_ms",
                    "payout_u", "pnl_u"),
}

TABLE_PK = {
    "targets": ("target",),
    "quotes": ("target",),
    "fills": ("target", "budget_u", "policy"),
    "decisions": ("run", "arm", "capital_u", "event"),
    "decision_clusters": ("run", "arm", "capital_u", "event", "cluster"),
    "settlements": ("run", "arm", "capital_u", "event"),
}

TABLE_TYPE = {
    "targets": {"run": "id", "target": "id", "lane": "id", "event": "id",
                "condition": "id", "token": "id", "signal": "nint",
                "trigger_ms": "uint", "due_ms": "uint", "stop_ms": "uint",
                "horizon_ms": "uint", "ref_u": "nint", "segment": "id"},
    "quotes": {"target": "id", "status": "id", "reason": "id",
               "book_seq_ref": "nint", "check_ms": "uint",
               "age_ms": "nint", "coverage_ok": "flag"},
    "fills": {"target": "id", "budget_u": "uint", "policy": "id",
              "state": "id", "cost_u": "nint", "fee_u": "nint",
              "shares_u": "nint", "worst_u": "nint", "reason": "id"},
    "decisions": {"run": "id", "arm": "id", "capital_u": "uint",
                  "event": "id", "target": "id", "at_ms": "uint",
                  "cluster": "id", "segment": "id", "budget_u": "uint",
                  "cost_u": "uint", "shares_u": "uint", "reason": "id"},
    "decision_clusters": {"run": "id", "arm": "id", "capital_u": "uint",
                          "event": "id", "cluster": "id",
                          "is_trigger": "flag"},
    "settlements": {"run": "id", "arm": "id", "capital_u": "uint",
                    "event": "id", "known_ms": "uint", "payout_u": "uint",
                    "pnl_u": "int"},
}

INT64_MIN = -(2 ** 63)
INT64_MAX = 2 ** 63 - 1

SCHEMA = (
    """CREATE TABLE runs (run TEXT NOT NULL PRIMARY KEY,
       schema_v INTEGER NOT NULL, phase TEXT NOT NULL,
       manifest_json TEXT NOT NULL, created_ms INTEGER NOT NULL)""",
    """CREATE TABLE messages (seq INTEGER PRIMARY KEY, run TEXT NOT NULL,
       source TEXT NOT NULL, kind TEXT NOT NULL, key TEXT NOT NULL,
       src_ms INTEGER NOT NULL, recv_ms INTEGER NOT NULL,
       known_ms INTEGER NOT NULL, body_json TEXT NOT NULL,
       UNIQUE (run, source, kind, key), FOREIGN KEY (run) REFERENCES runs(run))""",
    """CREATE TABLE faults (run TEXT NOT NULL, seq INTEGER NOT NULL,
       reason TEXT NOT NULL, event TEXT, detail_code TEXT NOT NULL,
       PRIMARY KEY (run, seq, reason), FOREIGN KEY (run) REFERENCES runs(run))""",
    """CREATE TABLE cursor (run TEXT NOT NULL, stream TEXT NOT NULL,
       last_seq INTEGER NOT NULL, watermark_ms INTEGER NOT NULL,
       PRIMARY KEY (run, stream), FOREIGN KEY (run) REFERENCES runs(run))""",
    """CREATE TABLE targets (run TEXT NOT NULL, target TEXT NOT NULL PRIMARY KEY,
       lane TEXT NOT NULL, event TEXT NOT NULL, condition TEXT NOT NULL,
       token TEXT NOT NULL, signal INTEGER, trigger_ms INTEGER NOT NULL,
       due_ms INTEGER NOT NULL, stop_ms INTEGER NOT NULL,
       horizon_ms INTEGER NOT NULL, ref_u INTEGER, segment TEXT NOT NULL,
       FOREIGN KEY (run) REFERENCES runs(run))""",
    """CREATE TABLE quotes (target TEXT NOT NULL PRIMARY KEY,
       status TEXT NOT NULL, reason TEXT NOT NULL, book_seq_ref INTEGER,
       check_ms INTEGER NOT NULL, age_ms INTEGER, coverage_ok INTEGER NOT NULL,
       FOREIGN KEY (target) REFERENCES targets(target))""",
    """CREATE TABLE fills (target TEXT NOT NULL, budget_u INTEGER NOT NULL,
       policy TEXT NOT NULL, state TEXT NOT NULL, cost_u INTEGER,
       fee_u INTEGER, shares_u INTEGER, worst_u INTEGER, reason TEXT NOT NULL,
       PRIMARY KEY (target, budget_u, policy),
       FOREIGN KEY (target) REFERENCES targets(target))""",
    """CREATE TABLE decisions (run TEXT NOT NULL, arm TEXT NOT NULL,
       capital_u INTEGER NOT NULL, event TEXT NOT NULL, target TEXT NOT NULL,
       at_ms INTEGER NOT NULL, cluster TEXT NOT NULL, segment TEXT NOT NULL,
       budget_u INTEGER NOT NULL, cost_u INTEGER NOT NULL,
       shares_u INTEGER NOT NULL, reason TEXT NOT NULL,
       PRIMARY KEY (run, arm, capital_u, event),
       FOREIGN KEY (run) REFERENCES runs(run),
       FOREIGN KEY (target) REFERENCES targets(target))""",
    """CREATE TABLE decision_clusters (run TEXT NOT NULL, arm TEXT NOT NULL,
       capital_u INTEGER NOT NULL, event TEXT NOT NULL, cluster TEXT NOT NULL,
       is_trigger INTEGER NOT NULL,
       PRIMARY KEY (run, arm, capital_u, event, cluster),
       FOREIGN KEY (run, arm, capital_u, event)
         REFERENCES decisions(run, arm, capital_u, event))""",
    """CREATE TABLE settlements (run TEXT NOT NULL, arm TEXT NOT NULL,
       capital_u INTEGER NOT NULL, event TEXT NOT NULL,
       known_ms INTEGER NOT NULL, payout_u INTEGER NOT NULL,
       pnl_u INTEGER NOT NULL,
       PRIMARY KEY (run, arm, capital_u, event),
       FOREIGN KEY (run, arm, capital_u, event)
         REFERENCES decisions(run, arm, capital_u, event))""",
    """CREATE TABLE ext_cuts (run TEXT NOT NULL, cut_id TEXT NOT NULL,
       input_seq INTEGER NOT NULL, asof_ms INTEGER NOT NULL,
       generation INTEGER NOT NULL, versions_json TEXT NOT NULL,
       state TEXT NOT NULL, PRIMARY KEY (run, cut_id),
       FOREIGN KEY (run) REFERENCES runs(run))""",
    # Internal implementation state for immutable read cuts; not a report table.
    """CREATE TABLE _cut_marks (run TEXT NOT NULL, cut_id TEXT NOT NULL,
       table_name TEXT NOT NULL, max_rowid INTEGER NOT NULL,
       PRIMARY KEY (run, cut_id, table_name),
       FOREIGN KEY (run, cut_id) REFERENCES ext_cuts(run, cut_id))""",
    "CREATE INDEX idx_messages_known ON messages(run, kind, known_ms, seq)",
    "CREATE INDEX idx_targets_due ON targets(run, due_ms)",
    "CREATE INDEX idx_decisions_at ON decisions(run, arm, capital_u, at_ms)",
)


class StoreError(ValueError):
    """A refusal with a stable code (also a ValueError)."""


def _canon(value):
    try:
        return json.dumps(value, ensure_ascii=False, sort_keys=True,
                          separators=(",", ":"), allow_nan=False)
    except (TypeError, ValueError) as exc:
        raise StoreError("json") from exc


def _manifest_text(manifest):
    if type(manifest) is not dict:
        raise StoreError("manifest")
    for field in ("run", "schema_v", "phase", "asof_ms"):
        if field not in manifest:
            raise StoreError("manifest_" + field)
    if type(manifest["schema_v"]) is not int or manifest["schema_v"] != SCHEMA_V:
        raise StoreError("schema_v")
    if type(manifest["run"]) is not str or not manifest["run"].strip():
        raise StoreError("manifest_run")
    if type(manifest["phase"]) is not str or not manifest["phase"].strip():
        raise StoreError("manifest_phase")
    if type(manifest["asof_ms"]) is not int or manifest["asof_ms"] < 0:
        raise StoreError("manifest_asof_ms")
    return _canon(manifest)


def _tables(conn):
    return {row[0] for row in conn.execute(
        "SELECT name FROM sqlite_master WHERE type = 'table'")}


def _verify(conn):
    names = _tables(conn)
    needed = {"runs", "messages", "faults", "cursor", "targets", "quotes",
              "fills", "decisions", "decision_clusters", "settlements",
              "ext_cuts", "_cut_marks"}
    if "runs" not in names:
        raise StoreError("not_initialised")
    if not needed <= names:
        raise StoreError("incomplete_schema")
    rows = conn.execute("SELECT run,schema_v,phase,manifest_json,created_ms "
                        "FROM runs").fetchall()
    if len(rows) != 1:
        raise StoreError("runs")
    row = rows[0]
    if hasattr(row, "keys"):
        data = {"run": row["run"], "schema_v": row["schema_v"],
                "phase": row["phase"], "manifest_json": row["manifest_json"],
                "created_ms": row["created_ms"]}
    else:
        data = {"run": row[0], "schema_v": row[1], "phase": row[2],
                "manifest_json": row[3], "created_ms": row[4]}
    if data["schema_v"] != SCHEMA_V:
        raise StoreError("schema_v")
    if type(data["manifest_json"]) is not str:
        raise StoreError("manifest")
    return data


def _open(path):
    return sqlite3.connect(path, isolation_level=None)


@contextmanager
def _write(path):
    conn = _open(path)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("BEGIN IMMEDIATE")
        try:
            yield conn
        except BaseException:
            try:
                conn.execute("ROLLBACK")
            except sqlite3.Error:
                pass
            raise
        else:
            conn.execute("COMMIT")
    finally:
        conn.close()


@contextmanager
def _read(path):
    conn = _open(path)
    conn.row_factory = sqlite3.Row
    try:
        yield conn
    finally:
        conn.close()


def init(db, manifest):
    """Create an empty v1 ledger or verify an identical existing one."""
    text = _manifest_text(manifest)
    conn = _open(db)
    conn.row_factory = sqlite3.Row
    try:
        names = _tables(conn)
        if names:
            existing = _verify(conn)
            if existing["manifest_json"] != text:
                raise StoreError("manifest_mismatch")
            if existing["phase"] != manifest["phase"]:
                raise StoreError("manifest_mismatch")
            return None
        conn.execute("BEGIN IMMEDIATE")
        try:
            for statement in SCHEMA:
                conn.execute(statement)
            conn.execute(
                "INSERT INTO runs(run,schema_v,phase,manifest_json,created_ms) "
                "VALUES (?,?,?,?,?)",
                (manifest["run"], SCHEMA_V, manifest["phase"], text,
                 manifest["asof_ms"]))
        except BaseException:
            conn.execute("ROLLBACK")
            raise
        conn.execute("COMMIT")
        return None
    finally:
        conn.close()


def _message_out(row):
    return {"seq": row["seq"], "v": 1, "run": row["run"],
            "kind": row["kind"], "source": row["source"], "key": row["key"],
            "src_ms": row["src_ms"], "recv_ms": row["recv_ms"],
            "known_ms": row["known_ms"],
            "body": json.loads(row["body_json"])}


def _check_stream(stream):
    if type(stream) is not str or not stream:
        raise StoreError("stream")


def _check_seq(seq, name="seq"):
    if type(seq) is not int or seq < 0 or seq > INT64_MAX:
        raise StoreError(name)


def load_after(db, seq, limit):
    """Messages with seq strictly after the cursor, ordered by seq."""
    _check_seq(seq)
    _check_seq(limit, "limit")
    with _read(db) as conn:
        _verify(conn)
        rows = conn.execute(
            "SELECT seq,run,kind,source,key,src_ms,recv_ms,known_ms,body_json "
            "FROM messages WHERE seq > ? ORDER BY seq LIMIT ?",
            (seq, limit)).fetchall()
        return [_message_out(row) for row in rows]


def write_in_tx(db, stream, items):
    """Idempotent message write in the caller transaction; never commits."""
    if not isinstance(db, sqlite3.Connection):
        raise StoreError("connection_required")
    if not db.in_transaction:
        raise StoreError("transaction_required")
    _check_stream(stream)
    if type(items) not in (list, tuple):
        raise StoreError("items")
    data = _verify(db)
    run = data["run"]
    checked = []
    for msg in items:
        verdict = vt.validate(msg)
        if not verdict["ok"]:
            raise StoreError(verdict["reason"])
        if msg["run"] != run:
            raise StoreError("run_mismatch")
        checked.append(msg)
    inserted = duplicate = conflict = 0
    seen = {}
    next_seq = db.execute("SELECT COALESCE(MAX(seq),0) FROM messages").fetchone()[0]
    new_last_seq = None
    new_watermark = None
    for msg in checked:
        ident = (msg["run"], msg["source"], msg["kind"], msg["key"])
        body_json = _canon(msg["body"])
        found = seen.get(ident)
        if found is None:
            row = db.execute(
                "SELECT seq,src_ms,body_json FROM messages "
                "WHERE run=? AND source=? AND kind=? AND key=?",
                ident).fetchone()
            if row is not None:
                found = {"seq": row[0], "src_ms": row[1], "body_json": row[2]}
        if found is not None:
            seen[ident] = found
            if found["src_ms"] == msg["src_ms"] and found["body_json"] == body_json:
                duplicate += 1
            else:
                conflict += 1
                event = msg["body"].get("event")
                if type(event) is not str:
                    event = None
                db.execute(
                    "INSERT OR IGNORE INTO faults(run,seq,reason,event,detail_code) "
                    "VALUES (?,?,?,?,?)",
                    (run, found["seq"], "conflict", event, "content_changed"))
            continue
        next_seq += 1
        db.execute(
            "INSERT INTO messages(seq,run,source,kind,key,src_ms,recv_ms,known_ms,body_json) "
            "VALUES (?,?,?,?,?,?,?,?,?)",
            (next_seq, msg["run"], msg["source"], msg["kind"], msg["key"],
             msg["src_ms"], msg["recv_ms"], msg["known_ms"], body_json))
        seen[ident] = {"seq": next_seq, "src_ms": msg["src_ms"],
                       "body_json": body_json}
        inserted += 1
        new_last_seq = next_seq
        if new_watermark is None or msg["known_ms"] > new_watermark:
            new_watermark = msg["known_ms"]
    if inserted:
        row = db.execute(
            "SELECT last_seq,watermark_ms FROM cursor WHERE run=? AND stream=?",
            (run, stream)).fetchone()
        if row is None:
            db.execute("INSERT INTO cursor(run,stream,last_seq,watermark_ms) "
                       "VALUES (?,?,?,?)", (run, stream, new_last_seq, new_watermark))
        else:
            last_seq = max(row[0], new_last_seq)
            watermark_ms = max(row[1], new_watermark)
            if (last_seq, watermark_ms) != (row[0], row[1]):
                db.execute("UPDATE cursor SET last_seq=?, watermark_ms=? "
                           "WHERE run=? AND stream=?",
                           (last_seq, watermark_ms, run, stream))
    return {"inserted": inserted, "duplicate": duplicate, "conflict": conflict}


def append_batch(db, stream, items):
    """Validate, write or isolate conflicts, then advance the cursor atomically."""
    _check_stream(stream)
    with _write(db) as conn:
        return write_in_tx(conn, stream, items)


def _is_uint(value):
    return type(value) is int and 0 <= value <= INT64_MAX


def _is_int(value):
    return type(value) is int and INT64_MIN <= value <= INT64_MAX


def _typed(kind, value):
    if kind == "id":
        if type(value) is not str or not value.strip():
            raise StoreError("bad_field")
        return value
    if kind == "uint":
        if not _is_uint(value):
            raise StoreError("bad_field")
        return value
    if kind == "int":
        if not _is_int(value):
            raise StoreError("bad_field")
        return value
    if kind == "nint":
        if value is None:
            return None
        if not _is_uint(value):
            raise StoreError("bad_field")
        return value
    if kind == "flag":
        if type(value) is bool:
            return int(value)
        if type(value) is int and value in (0, 1):
            return value
        raise StoreError("bad_field")
    raise AssertionError(kind)


def _normalize(table, row):
    fields = TABLE_FIELDS[table]
    if type(row) is not dict:
        raise StoreError("row")
    if set(row) != set(fields):
        raise StoreError("row_fields")
    out = {}
    for field in fields:
        out[field] = _typed(TABLE_TYPE[table][field], row[field])
    if table == "targets":
        parts = [out["run"], out["lane"], out["event"], out["condition"],
                 out["token"], out["signal"], out["horizon_ms"], out["trigger_ms"]]
        try:
            expected = vt.make_key(parts)
        except ValueError:
            raise StoreError("target_key") from None
        if out["target"] != expected:
            raise StoreError("target_key")
    if table == "decisions":
        try:
            decoded = json.loads(out["target"])
        except (ValueError, TypeError):
            raise StoreError("target_key") from None
        if (type(decoded) is not list or not decoded
                or decoded[0] != out["run"]):
            raise StoreError("target_run")
    return out


def _row_select(table):
    return "SELECT " + ",".join(TABLE_FIELDS[table]) + " FROM " + table


def _pk_where(table):
    return " AND ".join(col + " = ?" for col in TABLE_PK[table])


def _check_clusters(conn, keys):
    for key in sorted(keys):
        decision = conn.execute(
            "SELECT cluster FROM decisions WHERE run=? AND arm=? AND capital_u=? "
            "AND event=?", key).fetchone()
        if decision is None:
            raise StoreError("decision_missing")
        members = conn.execute(
            "SELECT cluster,is_trigger FROM decision_clusters "
            "WHERE run=? AND arm=? AND capital_u=? AND event=?", key).fetchall()
        triggers = [m[0] for m in members if m[1] == 1]
        if len(triggers) != 1 or triggers[0] != decision[0]:
            raise StoreError("decision_clusters")


def _apply_rows(conn, rows):
    normalized = {}
    for table in RESULT_TABLES:
        items = rows.get(table, [])
        if type(items) is not list:
            raise StoreError("rows")
        normalized[table] = [_normalize(table, row) for row in items]
    for table in RESULT_TABLES:
        columns = TABLE_FIELDS[table]
        where = _pk_where(table)
        for row in normalized[table]:
            key = tuple(row[col] for col in TABLE_PK[table])
            existing = conn.execute(
                _row_select(table) + " WHERE " + where, key).fetchone()
            if existing is None:
                conn.execute(
                    "INSERT INTO " + table + "(" + ",".join(columns) + ") VALUES ("
                    + ",".join("?" for _ in columns) + ")",
                    tuple(row[col] for col in columns))
            elif dict(existing) != row:
                raise StoreError("result_conflict")
    keys = set()
    for table in ("decisions", "decision_clusters"):
        for row in normalized[table]:
            keys.add((row["run"], row["arm"], row["capital_u"], row["event"]))
    _check_clusters(conn, keys)


def commit_results(db, stream, last_seq, watermark_ms, rows):
    """Consume results and advance the same cursor in one transaction."""
    _check_stream(stream)
    _check_seq(last_seq, "last_seq")
    _check_seq(watermark_ms, "watermark_ms")
    if type(rows) is not dict:
        raise StoreError("rows")
    if any(table not in RESULT_TABLES for table in rows):
        raise StoreError("unknown_table")
    for table in rows:
        if type(rows[table]) is not list:
            raise StoreError("rows")
    with _write(db) as conn:
        data = _verify(conn)
        run = data["run"]
        cursor = conn.execute(
            "SELECT last_seq,watermark_ms FROM cursor WHERE run=? AND stream=?",
            (run, stream)).fetchone()
        if cursor is not None:
            if last_seq < cursor[0]:
                raise StoreError("cursor_rewind")
            if watermark_ms < cursor[1]:
                raise StoreError("watermark_rewind")
        max_seq = conn.execute("SELECT COALESCE(MAX(seq),0) FROM messages").fetchone()[0]
        if last_seq > max_seq:
            raise StoreError("last_seq_beyond_input")
        known = conn.execute(
            "SELECT COALESCE(MAX(known_ms),0) FROM messages WHERE seq <= ?",
            (last_seq,)).fetchone()[0]
        if watermark_ms < known:
            raise StoreError("watermark_before_known")
        for table in RESULT_TABLES:
            for row in rows.get(table, []):
                if type(row) is dict and "run" in TABLE_FIELDS[table]:
                    if row.get("run") != run:
                        raise StoreError("run_mismatch")
        _apply_rows(conn, rows)
        if cursor is None:
            conn.execute("INSERT INTO cursor(run,stream,last_seq,watermark_ms) "
                         "VALUES (?,?,?,?)", (run, stream, last_seq, watermark_ms))
        else:
            conn.execute("UPDATE cursor SET last_seq=?, watermark_ms=? "
                         "WHERE run=? AND stream=?",
                         (last_seq, watermark_ms, run, stream))
        return None


def _versions_text(manifest_json):
    digest = hashlib.sha256(manifest_json.encode("utf-8")).hexdigest()
    return _canon({"schema_v": SCHEMA_V, "manifest_digest": digest})


def _marks(conn):
    marks = {table: conn.execute(
        "SELECT COALESCE(MAX(rowid),0) FROM " + table).fetchone()[0]
        for table in RESULT_TABLES}
    marks["faults"] = conn.execute(
        "SELECT COALESCE(MAX(rowid),0) FROM faults").fetchone()[0]
    return marks


def seal_cut(db, cut_id, asof_ms):
    """Freeze the current run cut; same request is idempotent, changed content refused."""
    if type(cut_id) is not str or not cut_id:
        raise StoreError("cut_id")
    _check_seq(asof_ms, "asof_ms")
    with _write(db) as conn:
        data = _verify(conn)
        run = data["run"]
        input_seq = conn.execute(
            "SELECT COALESCE(MAX(seq),0) FROM messages").fetchone()[0]
        versions = _versions_text(data["manifest_json"])
        marks = _marks(conn)
        existing = conn.execute(
            "SELECT input_seq,asof_ms,generation,versions_json,state "
            "FROM ext_cuts WHERE run=? AND cut_id=?", (run, cut_id)).fetchone()
        if existing is not None:
            stored_marks = dict(conn.execute(
                "SELECT table_name,max_rowid FROM _cut_marks WHERE run=? AND cut_id=?",
                (run, cut_id)).fetchall())
            if (existing[0], existing[1], existing[2], existing[3], existing[4],
                    stored_marks) != (input_seq, asof_ms, 1, versions, "sealed", marks):
                raise StoreError("cut_exists")
            return None
        conn.execute(
            "INSERT INTO ext_cuts(run,cut_id,input_seq,asof_ms,generation, "
            "versions_json,state) VALUES (?,?,?,?,?,?,?)",
            (run, cut_id, input_seq, asof_ms, 1, versions, "sealed"))
        for table, mark in marks.items():
            conn.execute(
                "INSERT INTO _cut_marks(run,cut_id,table_name,max_rowid) VALUES (?,?,?,?)",
                (run, cut_id, table, mark))
        return None


def _check_window(start_ms, end_ms, asof_ms):
    for value, name in ((start_ms, "start_ms"), (end_ms, "end_ms"),
                        (asof_ms, "asof_ms")):
        _check_seq(value, name)
    if end_ms < start_ms:
        raise StoreError("window_order")
    if end_ms > asof_ms:
        raise StoreError("window_after_asof")


def read_window(db, start_ms, end_ms, asof_ms, cut_id):
    """Read a frozen cut window grouped by logical table name."""
    _check_window(start_ms, end_ms, asof_ms)
    if type(cut_id) is not str or not cut_id:
        raise StoreError("cut_id")
    with _read(db) as conn:
        data = _verify(conn)
        run = data["run"]
        cut = conn.execute(
            "SELECT input_seq,asof_ms,generation,versions_json,state "
            "FROM ext_cuts WHERE run=? AND cut_id=?", (run, cut_id)).fetchone()
        if cut is None:
            raise StoreError("cut_not_found")
        if cut["state"] != "sealed":
            raise StoreError("cut_state")
        if cut["asof_ms"] != asof_ms:
            raise StoreError("cut_asof")
        if cut["versions_json"] != _versions_text(data["manifest_json"]):
            raise StoreError("cut_version")
        marks = dict(conn.execute(
            "SELECT table_name,max_rowid FROM _cut_marks WHERE run=? AND cut_id=?",
            (run, cut_id)).fetchall())
        if set(marks) != set(RESULT_TABLES) | {"faults"}:
            raise StoreError("cut_marks")
        input_seq = cut["input_seq"]
        max_seq = conn.execute("SELECT COALESCE(MAX(seq),0) FROM messages").fetchone()[0]
        if input_seq > max_seq:
            raise StoreError("cut_input_seq")
        result = {}
        messages = conn.execute(
            "SELECT seq,run,kind,source,key,src_ms,recv_ms,known_ms,body_json "
            "FROM messages WHERE known_ms >= ? AND known_ms < ? AND seq <= ? "
            "ORDER BY seq", (start_ms, end_ms, input_seq)).fetchall()
        result["messages"] = [_message_out(row) for row in messages]
        result["faults"] = [dict(row) for row in conn.execute(
            "SELECT run,seq,reason,event,detail_code FROM faults "
            "WHERE seq <= ? AND rowid <= ? ORDER BY rowid",
            (input_seq, marks["faults"])).fetchall()]
        result["targets"] = [dict(row) for row in conn.execute(
            "SELECT " + ",".join(TABLE_FIELDS["targets"]) + " FROM targets "
            "WHERE trigger_ms >= ? AND trigger_ms < ? AND rowid <= ? "
            "ORDER BY trigger_ms, target",
            (start_ms, end_ms, marks["targets"])).fetchall()]
        result["quotes"] = [dict(row) for row in conn.execute(
            "SELECT " + ",".join(TABLE_FIELDS["quotes"]) + " FROM quotes q "
            "WHERE q.rowid <= ? AND q.target IN (SELECT target FROM targets "
            "WHERE trigger_ms >= ? AND trigger_ms < ? AND rowid <= ?) "
            "ORDER BY q.rowid",
            (marks["quotes"], start_ms, end_ms, marks["targets"])).fetchall()]
        result["fills"] = [dict(row) for row in conn.execute(
            "SELECT " + ",".join(TABLE_FIELDS["fills"]) + " FROM fills f "
            "WHERE f.rowid <= ? AND f.target IN (SELECT target FROM targets "
            "WHERE trigger_ms >= ? AND trigger_ms < ? AND rowid <= ?) "
            "ORDER BY f.rowid",
            (marks["fills"], start_ms, end_ms, marks["targets"])).fetchall()]
        result["decisions"] = [dict(row) for row in conn.execute(
            "SELECT " + ",".join(TABLE_FIELDS["decisions"]) + " FROM decisions "
            "WHERE at_ms >= ? AND at_ms < ? AND rowid <= ? "
            "ORDER BY at_ms, run, arm, capital_u, event",
            (start_ms, end_ms, marks["decisions"])).fetchall()]
        result["decision_clusters"] = [dict(row) for row in conn.execute(
            "SELECT " + ",".join(TABLE_FIELDS["decision_clusters"]) + " FROM decision_clusters dc "
            "WHERE dc.rowid <= ? AND EXISTS (SELECT 1 FROM decisions d "
            "WHERE d.run=dc.run AND d.arm=dc.arm AND d.capital_u=dc.capital_u "
            "AND d.event=dc.event AND d.at_ms >= ? AND d.at_ms < ? "
            "AND d.rowid <= ?) "
            "ORDER BY dc.rowid",
            (marks["decision_clusters"], start_ms, end_ms,
             marks["decisions"])).fetchall()]
        result["settlements"] = [dict(row) for row in conn.execute(
            "SELECT " + ",".join("s." + f for f in TABLE_FIELDS["settlements"])
            + " FROM settlements s JOIN decisions d "
            "ON d.run=s.run AND d.arm=s.arm AND d.capital_u=s.capital_u "
            "AND d.event=s.event "
            "WHERE s.known_ms <= ? AND s.rowid <= ? AND d.rowid <= ? "
            "AND d.at_ms >= ? AND d.at_ms < ? "
            "ORDER BY s.known_ms, s.rowid",
            (asof_ms, marks["settlements"], marks["decisions"],
             start_ms, end_ms)).fetchall()]
        return result
