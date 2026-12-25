"""Isolated per-attempt probes; never mutate orders, inventory, or cash.

Sample at seen+1m, seen+5m and scheduled kickoff-1m, within 30s.
Rejected-order what-ifs are independent $5 full sweeps capped at source+3c,
not jointly executable portfolio PnL. Only the original quote is admissible.
Use a dedicated SQLite connection. No network call holds a write transaction.
"""

from collections import defaultdict
from decimal import Decimal as D
from http.client import HTTPException
import json
import time

import books
import markets
from sports import snapshots
from sports_ledger import _entry, MAX_CHASE


WINDOW = 30_000
BOOK_LIMIT = 2
BATCH = 15
ERRORS = (OSError, HTTPException, ValueError, TypeError, KeyError, IndexError,
          AttributeError, ArithmeticError)


def init(db):
    db.executescript("""
        CREATE TABLE IF NOT EXISTS probe_cases(
            oid INTEGER PRIMARY KEY, condition TEXT, token TEXT, rejected INTEGER,
            next_ms INTEGER, resolved_ms INTEGER, payout INTEGER, hypothetical TEXT, evidence TEXT);
        CREATE INDEX IF NOT EXISTS probe_due ON probe_cases(next_ms);
        CREATE TABLE IF NOT EXISTS probe_marks(
            oid INTEGER, point TEXT, due INTEGER, state TEXT NOT NULL,
            mid TEXT, evidence TEXT, PRIMARY KEY(oid,point));
        CREATE INDEX IF NOT EXISTS probe_schedule ON probe_marks(state,due);
    """)


def _register(db):
    rows = db.execute("""SELECT id, status, body FROM orders o
        WHERE status IN ('pending','rejected','won','lost')
        AND NOT EXISTS (SELECT 1 FROM probe_cases p WHERE p.oid=o.id)
        ORDER BY id DESC LIMIT 200""").fetchall()
    with db:
        for oid, status, body in rows:
            row = json.loads(body)
            seen, start = row["seen_ms"], row.get("start_ms")
            # A rejected signal may only know the event slug, not numeric ID.
            start = start if type(start) is int else None
            due = max(seen, start or seen) if status in ("pending", "rejected") else None
            db.execute("INSERT OR IGNORE INTO probe_cases(oid,condition,token,rejected,next_ms) VALUES(?,?,?,?,?)",
                       (oid, row["condition"], row["token"], int(status == "rejected"), due))
            for name, at in (("1m", seen + 60000), ("5m", seen + 300000),
                             ("closing", start - 60000 if start else None)):
                state = "waiting" if at is not None and at >= seen else "unavailable"
                db.execute("INSERT OR IGNORE INTO probe_marks(oid,point,due,state) VALUES(?,?,?,?)",
                           (oid, name, at, state))


def _mid(book, condition, token):
    data = book["payload"]
    if (book["token"] != token or book["condition"] != condition or data["asset_id"] != token
            or data["market"].lower() != condition):
        raise ValueError("identity")
    sides = []
    for side, best in (("bids", max), ("asks", min)):
        levels = [(D(str(x["price"])), D(str(x["size"]))) for x in data[side]]
        if not levels or not all(0 < p < 1 and 0 < q < D("Infinity") for p, q in levels):
            raise ValueError("depth")
        sides.append(best(p for p, _ in levels))
    if sides[0] >= sides[1]:
        raise ValueError("crossed")
    return str(sum(sides) / 2)


def _markouts(db, now):
    with db:
        db.execute("UPDATE probe_marks SET state='expired' WHERE state='waiting' AND due<?", (now-WINDOW,))
    pairs = db.execute("""SELECT condition,token FROM probe_marks JOIN probe_cases USING(oid)
        WHERE state='waiting' AND due<=? GROUP BY condition,token ORDER BY min(due) LIMIT ?""",
                       (now, BOOK_LIMIT)).fetchall()
    for i, (condition, token) in enumerate(pairs):
        if i:
            time.sleep(0.5)
        targets = db.execute("""SELECT oid,point,due FROM probe_marks JOIN probe_cases USING(oid)
            WHERE state='waiting' AND due<=? AND condition=? AND token=?""",
                             (now, condition, token)).fetchall()
        raw = mid = None
        request = received = timestamp = 0
        try:
            book: dict = books.fetch(token, condition)
            raw = json.dumps(book, allow_nan=False)
            request, received = book["request_ms"], book["received_ms"]
            timestamp = int(book["payload"]["timestamp"])
            mid = _mid(book, condition, token)
        except ERRORS:
            pass
        with db:
            for oid, point, due in targets:
                state = "missing"
                if mid is not None:
                    if not due <= request <= received <= due + WINDOW:
                        state = "expired"
                    elif timestamp < due or not 0 <= received - timestamp <= 5000:
                        state = "stale"
                    else:
                        state = "ok"
                db.execute("""UPDATE probe_marks SET state=?,mid=?,evidence=?
                    WHERE oid=? AND point=? AND state='waiting'""",
                           (state, mid if state == "ok" else None, raw, oid, point))


def _what_if(row, raw, payout, resolved):
    if not raw or row.get("fee_rate") is None or row.get("side") != "BUY":
        return None
    try:
        quote = json.loads(raw)
        snap, = snapshots([raw], {row["token"]}, resolved)
        if (snap["condition"] != row["condition"] or snap["exchange_ms"] < row["ts_ms"]
                or not row["seen_ms"] <= row["meta_ms"] <= snap["request_ms"]
                or (snap["request_ms"], snap["ts_ms"]) != (row["request_ms"], row["received_ms"])
                or snap["ts_ms"] >= resolved):
            return None
        minimum = D(str(quote["payload"]["min_order_size"]))
        source = D(row["price"])
        if not 0 < source < 1 or not 0 < minimum < D("Infinity"):
            return None
        # _entry adds MAX_CHASE; only move its cap, never use source as fill.
        cap_base = min(D("0.999999"), source + D("0.03") - MAX_CHASE)
        _, (shares, cost, fee) = _entry(dict(row, price=str(cap_base)), [snap])
        if shares >= minimum:
            return str(D(payout) * shares - cost - fee)
    except ERRORS:
        pass
    return None


def _settle(db, now):
    conditions = [r[0] for r in db.execute("""SELECT condition FROM probe_cases
        WHERE next_ms<=? GROUP BY condition ORDER BY min(next_ms) LIMIT ?""", (now, BATCH))]
    if not conditions:
        return
    # Persist the retry bound first. Missing or ambiguous replies cannot overwrite a result.
    with db:
        db.executemany("UPDATE probe_cases SET next_ms=? WHERE condition=? AND next_ms<=?",
                       [(now+300000, c, now) for c in conditions])
    by_id = defaultdict(list)
    try:
        batch, stamp = markets.fetch(conditions, True)
        for m in batch:
            by_id[m["conditionId"].lower()].append(m)
    except ERRORS:
        return
    for c in conditions:
        if len(by_id[c]) != 1:
            continue
        market = by_id[c][0]
        rows = db.execute("""SELECT p.oid,p.token,p.rejected,o.body,o.book,o.slug
            FROM probe_cases p JOIN orders o ON o.id=p.oid
            WHERE p.condition=? AND p.resolved_ms IS NULL""", (c,)).fetchall()
        for oid, token, rejected, body, book, slug in rows:
            try:
                row = json.loads(body)
                parsed, = markets.parse(market, c, {token}, stamp)
                event, payout = parsed[4], parsed[5]
                if not event or payout not in ("0", "1") or stamp <= row.get("fill_ms", row["seen_ms"]):
                    continue
                expected, actual = str(row["event"]), market["events"][0].get("slug")
                if expected != str(event) and not (expected == slug == actual and slug and slug != c):
                    continue
                if actual and slug and slug != actual:
                    continue
                net = _what_if(row, book, payout, stamp) if rejected else None
            except ERRORS:
                continue
            with db:
                db.execute("""UPDATE probe_cases SET next_ms=NULL,resolved_ms=?,payout=?,hypothetical=?,evidence=?
                    WHERE oid=? AND resolved_ms IS NULL""", (stamp, int(payout), net, parsed[7], oid))


def summary(db) -> dict:
    rejected, resolved, wins = db.execute("""SELECT count(*),count(payout),coalesce(sum(payout),0)
        FROM probe_cases WHERE rejected=1""").fetchone()
    amounts = [D(v) for v, in db.execute("SELECT hypothetical FROM probe_cases WHERE hypothetical IS NOT NULL")]
    marks = dict(db.execute("SELECT state,count(*) FROM probe_marks GROUP BY state"))
    return dict(rejected=rejected, resolved=resolved, wins=wins, hypothetical_n=len(amounts),
                hypothetical_net=str(sum(amounts)) if amounts else None, markouts=marks.get("ok", 0),
                missing=sum(n for s, n in marks.items() if s not in ("ok", "waiting")),
                waiting=marks.get("waiting", 0), mark_states=marks)


def tick(db, now_ms) -> dict:
    _register(db)
    _markouts(db, now_ms)
    _settle(db, now_ms)
    return summary(db)
