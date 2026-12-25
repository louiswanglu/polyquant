"""Time-causal sports book probes. Not a matching engine or a quote for orders.
Use one scheduler per database; callers supply wall times in Unix milliseconds.
All network calls happen outside transactions. Retain bounded diagnostic windows.
"""

from collections import Counter, defaultdict
from decimal import Decimal as D
from http.client import HTTPException
import json
import re
import time

import books
import markets
import sports


FRESH_MS = 5000
META_MS = 180000
MAX_FRAMES = 120
MAX_QUOTES = 2048
ERRORS = (OSError, HTTPException, ValueError, TypeError, KeyError, IndexError,
          AttributeError, ArithmeticError)
COND = re.compile(r"0x[0-9a-f]{64}")


def init(db):
    db.executescript("""
        CREATE TABLE IF NOT EXISTS v5b_frames(
            id INTEGER PRIMARY KEY, stamp INTEGER NOT NULL, errors INTEGER NOT NULL);
        CREATE TABLE IF NOT EXISTS v5b_targets(
            frame INTEGER, priority INTEGER, condition TEXT, token TEXT, start INTEGER, body TEXT,
            PRIMARY KEY(frame,condition,token));
        CREATE TABLE IF NOT EXISTS v5b_quotes(
            id INTEGER PRIMARY KEY, condition TEXT, token TEXT, stamp INTEGER, state TEXT, body TEXT);
        CREATE INDEX IF NOT EXISTS v5b_latest ON v5b_quotes(condition,token,stamp);
    """)


def _rate(m):
    if m.get("feesEnabled") is False:
        return "0"
    f = m.get("feeSchedule")
    if (m.get("feesEnabled") is True and isinstance(f, dict) and f.get("takerOnly") is True
            and type(f.get("exponent")) is int and f["exponent"] == 1
            and type(f.get("rate")) in (int,float,D)):
        rate = D(str(f["rate"]))
        if rate.is_finite() and 0 <= rate <= 1:
            return str(rate)
    return None


def _targets(m, c, stamp):
    start, group = sports.kickoff(m), sports.segment(m)
    if (not group or not start or stamp >= start or m.get("active") is not True
            or m.get("closed") is not False or m.get("acceptingOrders") is not True
            or m.get("live") is True or m.get("ended") is True):
        return []
    tokens = markets.array(m["clobTokenIds"])
    if not all(isinstance(t,str) and t.isascii() and 0 < len(t) <= 78
               and t.isdecimal() and 0 < int(t) < 2**256 and str(int(t)) == t for t in tokens):
        raise ValueError("invalid tokens")
    parsed = markets.parse(m,c,set(tokens),stamp)
    if len(parsed) != 2 or not parsed[0][4]:
        raise ValueError("ambiguous market identity")
    event = m["events"][0]
    if event.get("live") is True or event.get("ended") is True:
        return []
    rate = _rate(m)
    return [dict(condition=c,token=t,meta_ms=stamp,segment=group,event=str(e),start_ms=start,
                 outcome=outcome,fee_rate=rate) for _,t,_,_,e,_,outcome,_ in parsed]


def _frame(db, at):
    row = db.execute("SELECT id FROM v5b_frames WHERE stamp<=? AND stamp>? ORDER BY id DESC LIMIT 1",
                     (at,at-META_MS)).fetchone()
    return row[0] if row else None


def refresh(db, conditions, now_ms):
    """Replace the active set. A missing/cancelled market revokes older coverage."""
    wanted = {}
    for raw in conditions:
        if isinstance(raw,str) and COND.fullmatch(raw.lower()):
            wanted.setdefault(raw.lower(), len(wanted))
            if len(wanted) == 40:
                break
    targets, errors, stamp = [], 0, now_ms
    for i in range(0,len(wanted),15):
        chunk = list(wanted)[i:i+15]
        try:
            if i:
                time.sleep(0.5)
            data, seen = markets.fetch(chunk,False)
            if not isinstance(data,list) or type(seen) is not int or seen < stamp:
                raise ValueError("invalid observation")
            stamp = seen
            grouped = defaultdict(list)
            for m in data:
                c = m["conditionId"].lower()
                if c not in chunk:
                    errors += 1
                    continue
                grouped[c].append(m)
        except ERRORS:
            errors += 1
            continue
        for c, rows in grouped.items():
            try:
                m, = rows
                targets.extend(_targets(m,c,stamp))
            except ERRORS:
                errors += 1
    counts = Counter(t["token"] for t in targets)
    conflicts = {t["condition"] for t in targets if counts[t["token"]] > 1}
    errors += len(conflicts)
    kept = [(wanted[t["condition"]],t["condition"],t["token"],t["start_ms"],json.dumps(t))
            for t in targets if t["condition"] not in conflicts and t["start_ms"] > stamp]
    with db:
        frame = db.execute("INSERT INTO v5b_frames(stamp,errors) VALUES(?,?)", (stamp,errors)).lastrowid
        assert frame is not None
        db.executemany("INSERT INTO v5b_targets VALUES(?,?,?,?,?,?)",[(frame,*t) for t in kept])
        db.execute("DELETE FROM v5b_targets WHERE frame<=?",(frame-MAX_FRAMES,))
        db.execute("DELETE FROM v5b_frames WHERE id<=?",(frame-MAX_FRAMES,))
    return dict(requested=len(wanted),markets=len(kept)//2,active=len(kept),errors=errors,observed_ms=stamp)


def _quote(target, raw, now):
    c, token = target["condition"],target["token"]
    p = raw["payload"]
    if (raw["token"] != token or raw["condition"] != c or p["asset_id"] != token
            or p["market"].lower() != c):
        raise ValueError("identity")
    sent, seen, exchange = raw["request_ms"],raw["received_ms"],int(p["timestamp"])
    if (type(sent) is not int or type(seen) is not int or not now <= sent <= seen
            or not 0 < exchange <= seen):
        raise ValueError("clock")
    bids, asks = [], []
    for name, side in (("bids",bids),("asks",asks)):
        for level in p[name]:
            price, qty = D(str(level["price"])),D(str(level["size"]))
            if not (0 < price < 1 and 0 < qty < D("Infinity")):
                raise ValueError("depth")
            side.append((price,qty))
    if not asks:
        raise ValueError("empty_asks")
    ask, bid = min(asks)[0],max(bids)[0] if bids else None
    if bid and bid >= ask:
        raise ValueError("crossed_book")
    depth = sum(price*qty for price,qty in asks if price <= ask+D("0.02"))
    state = "fresh" if (seen-exchange<=FRESH_MS and seen<target["start_ms"]
                        and seen-target["meta_ms"]<META_MS) else "stale"
    return dict(target,request_ms=sent,received_ms=seen,exchange_ms=exchange,age_ms=seen-exchange,
                latency_ms=seen-sent,best_ask=str(ask),best_bid=str(bid) if bid else None,
                depth_usd=str(depth),state=state,diagnostic_only=True)


def sample(db, now_ms):
    """Least recently sampled first. Errors also consume turns."""
    frame = _frame(db,now_ms)
    selected = db.execute("""SELECT t.body FROM v5b_targets t WHERE frame=? AND start>?
        ORDER BY (SELECT max(id) FROM v5b_quotes q WHERE q.token=t.token AND q.condition=t.condition),
            t.priority,t.token LIMIT 2""", (frame,now_ms)).fetchall()
    stats = Counter()
    for body, in selected:
        t = json.loads(body)
        c, token = t["condition"],t["token"]
        try:
            quote = _quote(t,books.fetch(token,c),now_ms)
        except ERRORS as exc:
            reason = str(exc) if str(exc) in {"identity", "book identity mismatch", "depth",
                    "clock", "empty_asks", "crossed_book", "invalid timestamp"} else type(exc).__name__
            quote = dict(t,state="error",error=reason,received_ms=max(now_ms,books.now_ms()))
        stats[quote["state"]] += 1
        with db:
            key = db.execute("INSERT INTO v5b_quotes(condition,token,stamp,state,body) VALUES(?,?,?,?,?)",
                             (c,token,quote["received_ms"],quote["state"],json.dumps(quote))).lastrowid
            assert key is not None
            db.execute("DELETE FROM v5b_quotes WHERE id<=?",(key-MAX_QUOTES,))
    return dict(sampled=len(selected),fresh=stats["fresh"],stale=stats["stale"],errors=stats["error"])


def lookup(db, condition, token, at_ms):
    """Latest observed quote only. Never search past a newer failure/stale response."""
    c = condition.lower()
    record = db.execute("""SELECT body FROM v5b_targets WHERE frame=? AND condition=?
        AND token=? AND start>?""", (_frame(db,at_ms),c,token,at_ms)).fetchone()
    if not record:
        return None
    meta = json.loads(record[0])
    row = db.execute("""SELECT body FROM v5b_quotes WHERE condition=? AND token=?
        AND stamp<=? ORDER BY id DESC LIMIT 1""",(c,token,at_ms)).fetchone()
    if not row:
        return None
    q = json.loads(row[0])
    if (q["state"] != "fresh" or q["meta_ms"] != meta["meta_ms"]
            or not 0 <= at_ms-q["exchange_ms"] <= FRESH_MS):
        return None
    return q


def summary(db,now_ms):
    """Counts cover retained samples at reception, not all-time or currently tradable."""
    active = db.execute("SELECT count(*) FROM v5b_targets WHERE frame=? AND start>?",
                        (_frame(db,now_ms),now_ms)).fetchone()[0]
    stats = dict(db.execute("SELECT state,count(*) FROM v5b_quotes WHERE stamp<=? GROUP BY state",(now_ms,)))
    reasons = dict(db.execute("""SELECT json_extract(body,'$.error'),count(*) FROM v5b_quotes
        WHERE stamp<=? AND state='error' GROUP BY 1""", (now_ms,)))
    meta = db.execute("SELECT coalesce(sum(errors),0) FROM v5b_frames WHERE stamp<=?",(now_ms,)).fetchone()[0]
    return dict(active=active,sampled=sum(stats.values()),fresh=stats.get("fresh",0),
                stale=stats.get("stale",0),errors=stats.get("error",0)+meta,metadata_errors=meta,
                quote_error_types=reasons)
