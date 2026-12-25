"""Forward-only watchlist diagnostics. No lane, roster or trading-table writes."""
from collections import Counter, defaultdict
from contextlib import closing
import json
import sqlite3
from decimal import Decimal as D
from http.client import HTTPException

import books
import markets
import sports
import sports_feed
from v4_identity import _identity

DAY = 86400000
EXTRA = set("nba wnba nhl nfl mlb atp wta tennis lol val valorant ncaab ncaaf".split())
KINDS = {"moneyline", "totals", "spreads", "spread", "child_moneyline"}
BAD = (TypeError, KeyError, ArithmeticError, ValueError, AttributeError, IndexError)
ERRORS = BAD + (OSError, HTTPException)


def init(db):
    db.executescript("""
        CREATE TABLE IF NOT EXISTS breadth_seen(
          wallet TEXT, event TEXT, segment TEXT, stamp INTEGER, token TEXT, PRIMARY KEY(wallet,event));
        CREATE INDEX IF NOT EXISTS breadth_recent ON breadth_seen(stamp);
        CREATE INDEX IF NOT EXISTS breadth_event ON breadth_seen(event,stamp);
        CREATE TABLE IF NOT EXISTS breadth_probes(event TEXT PRIMARY KEY,segment TEXT,stamp INTEGER,cents INTEGER);
        CREATE TABLE IF NOT EXISTS breadth_probe_detail(event TEXT PRIMARY KEY,stamp INTEGER,source TEXT,reason TEXT);
        CREATE TABLE IF NOT EXISTS breadth_probe_timing(
          event TEXT NOT NULL,stamp INTEGER NOT NULL,attempt INTEGER NOT NULL,
          source TEXT NOT NULL,reason TEXT NOT NULL,cents INTEGER,
          confirmed_ms INTEGER,trade_ms INTEGER,trade_seen_ms INTEGER,
          request_ms INTEGER,received_ms INTEGER,checked_ms INTEGER,exchange_ms INTEGER,
          token TEXT,ws_state TEXT,ws_reason TEXT,ws_exchange_ms INTEGER,ws_updated_ms INTEGER,
          PRIMARY KEY(event,stamp,attempt));
        CREATE TABLE IF NOT EXISTS breadth_forward(
          event TEXT PRIMARY KEY, eid TEXT, slug TEXT, segment TEXT, condition TEXT, token TEXT,
          stamp INTEGER, start INTEGER, price REAL, checked INTEGER DEFAULT 0, won INTEGER, resolved INTEGER);
        CREATE INDEX IF NOT EXISTS breadth_pending ON breadth_forward(won,checked);
        CREATE TABLE IF NOT EXISTS breadth_runs(stamp INTEGER PRIMARY KEY, requested INTEGER,
          nonpregame INTEGER, invalid INTEGER, pairs INTEGER);
    """)
    columns = {row[1] for row in db.execute("PRAGMA table_info(breadth_probe_timing)")}
    for name, kind in (("token", "TEXT"), ("ws_state", "TEXT"), ("ws_reason", "TEXT"),
                       ("ws_exchange_ms", "INTEGER"), ("ws_updated_ms", "INTEGER")):
        if name not in columns:
            db.execute("ALTER TABLE breadth_probe_timing ADD COLUMN %s %s" % (name, kind))
    columns = {row[1] for row in db.execute("PRAGMA table_info(breadth_seen)")}
    if "token" not in columns:
        db.execute("ALTER TABLE breadth_seen ADD COLUMN token TEXT")


def sample(rows, seen, prefixes, lookup=markets.fetch):
    """One bounded follow-up query. Diversify across leagues before secondary lines."""
    groups = defaultdict(list)
    leagues = defaultdict(dict)
    for raw in rows:
        try:
            slug = raw["event_slug"].lower()
            league = slug.partition("-")[0]
            if league not in EXTRA | prefixes or raw["side"] != "BUY":
                continue
            wallet = sports_feed._hex(raw["proxy_wallet"], 40)
            if wallet[-1] in "0123":
                continue
            page = dict(data=[raw], pagination=dict(has_more=False))
            row, = sports_feed._parse(page, wallet, seen).values()
            if seen-row["ts_ms"] > 120000:
                continue
            groups[row["condition"]].append((league,slug,row))
            leagues[league][row["condition"]] = None
        except BAD:
            continue
    ranked = [(i, league, cid) for league, ids in leagues.items() for i,cid in enumerate(ids)]
    wanted = [cid for _,_,cid in sorted(ranked)[:15]]
    stats = Counter(requested=len(wanted))
    if not wanted:
        return seen, [], stats
    data, at = lookup(wanted,False)
    if not isinstance(data,list) or not seen <= at <= seen+30000:
        raise ValueError("stale market lookup")
    identities = defaultdict(list)
    tokens = Counter()
    for m in data:
        evidence = _identity(m)
        identities[evidence["conditionId"]].append(m)
        tokens.update(evidence["clobTokenIds"])
    hits = []
    for cid in wanted:
        try:
            m, = identities[cid]
            ev, = m["events"]
            ids = _identity(m)["clobTokenIds"]
            league, slug, _ = groups[cid][0]
            kind = m.get("sportsMarketType")
            if (not ev.get("id") or any(tokens[t]!=1 for t in ids)
                    or ev["slug"].lower()!=slug or kind not in KINDS):
                raise ValueError("unverified event")
            segment = sports.segment(m)
            if not segment:
                if league not in EXTRA or not m["slug"].lower().startswith(league+"-"):
                    raise ValueError("unclassified market")
                segment = league+":"+kind
            start = sports.kickoff(m)
            if (not start or start<=at+60000 or m.get("active") is not True
                    or m.get("acceptingOrders") is not True or m.get("closed") is not False
                    or any(x.get(k) is True for x in (m,ev) for k in ("live","ended"))):
                stats["nonpregame"] += 1
                continue
            for _, name, row in groups[cid]:
                if name==slug and row["token"] in ids and 0 < D(row["price"]) < 1:
                    hits.append(dict(row, slug=slug, event=slug.removesuffix("-more-markets"),
                                     eid=str(ev["id"]), segment=segment, start=start,min_size=m.get("orderMinSize")))
        except BAD:
            stats["invalid"] += 1
    return at, hits, stats


def ws_snapshot(path,row,confirmed):
    """Read an already verified snapshot; never change subscriptions or the WS database."""
    diagnostic = row["_ws_observe"] = {}
    with closing(sqlite3.connect(path.resolve().as_uri()+"?mode=ro",uri=True,timeout=.1)) as db:
        columns={item[1] for item in db.execute("PRAGMA table_info(books)")}
        reason="reason" if "reason" in columns else "NULL"
        record=db.execute("""SELECT body,epoch,seq,updated_ms,exch_ms,valid,"""+reason+""" FROM books
            WHERE token=? AND condition=?""",(row["token"],row["condition"])).fetchone()
        if record:
            diagnostic.update(ws_state="present" if record[5]==1 else "invalid",
                              ws_reason=record[6] if isinstance(record[6],str) else None,
                              ws_exchange_ms=record[4] if type(record[4]) is int else None,
                              ws_updated_ms=record[3] if type(record[3]) is int else None)
        else:
            diagnostic.update(ws_state="absent")
    if not record:
        return None
    raw,epoch,seq,received,exchange,valid,reason = record
    if valid!=1:
        return None
    book=json.loads(raw)
    if (not epoch or seq<=0 or book["epoch"]!=epoch or book["seq"]!=seq
            or int(book["timestamp"])!=exchange or not confirmed<=exchange<=received):
        diagnostic.update(ws_state="rejected",ws_reason="time_or_sequence",
                          confirmed_ms=confirmed if type(confirmed) is int else None)
        return None
    book["min_order_size"]=row.get("min_size")
    return dict(payload=book,request_ms=confirmed,received_ms=received,checked_ms=books.now_ms())


def evaluate_depth(row,confirmed,q):
    book = q["payload"]
    stamp = q["received_ms"]
    now = q.get("checked_ms",stamp)
    exchange = int(book["timestamp"])
    if book["asset_id"]!=row["token"] or book["market"].lower()!=row["condition"]:
        return None,"identity"
    if not confirmed<=q["request_ms"]<=stamp<=now or exchange>stamp:
        return None,"clock"
    if now>confirmed+10000 or now+60000>=row["start"]:
        return None,"timeout"
    if now-exchange>1500:
        return None,"stale"
    if exchange<confirmed:
        return None,"before_confirmation"
    source = D(row["price"])
    cap = source + min(D("0.02"),source*D("0.03"))
    used, total, shares = set(), D(0), D(0)
    if not book.get("min_order_size"):
        return None,"minimum"
    minimum = D(str(book["min_order_size"]))
    if not minimum.is_finite() or minimum<=0:
        return None,"minimum"
    if not book["asks"]:
        return None,"empty"
    for level in book["asks"]:
        p, size = D(str(level["price"])), D(str(level["size"]))
        if not (p.is_finite() and size.is_finite() and 0<p<1 and 0<size<=10**12) or p in used:
            return None,"invalid"
        used.add(p)
        if p<=cap:
            total += p*size/4
            shares += size/4
    if not shares:
        return 0,"chase"
    if shares<minimum:
        return 0,"thin"
    return int(total*100),"ok"


def depth(row, confirmed, fetch=books.fetch):
    return evaluate_depth(row,confirmed,fetch(row["token"],row["condition"]))[0]


def _probe_trace(trace,source,reason,row,confirmed,q=None,cents=None,diagnostic=None):
    # Observation only. Never raises or influences the quote decision.
    if trace is None:
        return
    item=dict(source=source,reason=reason,cents=cents if type(cents) is int else None)
    try:
        if type(confirmed) is int:
            item["confirmed_ms"]=confirmed
        item["token"]=row.get("token") if isinstance(row.get("token"),str) else None
        if diagnostic:
            for key in ("ws_state","ws_reason","ws_exchange_ms","ws_updated_ms"):
                value=diagnostic.get(key)
                if value is None or type(value) in (str,int):
                    item[key]=value
    except BAD:
        pass
    if q is not None:
        try:
            payload=q["payload"]
            now=q.get("checked_ms",q["received_ms"])
            values=dict(confirmed_ms=confirmed,trade_ms=row.get("ts_ms"),
                        trade_seen_ms=row.get("seen_ms"),request_ms=q.get("request_ms"),
                        received_ms=q.get("received_ms"),checked_ms=now,
                        exchange_ms=int(payload["timestamp"]))
            if all(v is None or type(v) is int for v in values.values()):
                item.update(values)
        except BAD:
            pass
    trace.append(item)


def quote(row,confirmed,fetch,ws,trace=None):
    # First valid quote wins, including zero depth. Never select a better later price.
    result=(None,"rest","unavailable")
    for source in (("ws","rest","ws") if ws else ("rest",)):
        q=None
        diagnostic=None
        try:
            if source=="ws":
                q=ws(row,confirmed)
                diagnostic=row.pop("_ws_observe",None)
                if not q:
                    _probe_trace(trace,"ws","no_snapshot",row,confirmed,diagnostic=diagnostic)
                    continue
            else:
                q=fetch(row["token"],row["condition"])
            cents,reason=evaluate_depth(row,confirmed,q)
            _probe_trace(trace,source,reason,row,confirmed,q,cents,diagnostic=diagnostic)
            if cents is not None:
                return cents,source,reason
            if source=="rest":
                result=(None,source,reason)
        except (OSError,HTTPException,sqlite3.Error):
            diagnostic=row.pop("_ws_observe",None) if source=="ws" else None
            _probe_trace(trace,source,"unavailable",row,confirmed,q,diagnostic=diagnostic)
            if source=="rest":result=(None,source,"unavailable")
        except BAD:
            diagnostic=row.pop("_ws_observe",None) if source=="ws" else None
            _probe_trace(trace,source,"invalid",row,confirmed,q,diagnostic=diagnostic)
            if source=="rest":result=(None,source,"invalid")
    return result

def probe(batch, fetch=books.fetch, ws=None):
    confirmed,hits,_ = batch
    # One token per event; select before seeing depth or outcome. Never choose the best result.
    seen = set()
    for row in sorted(hits,key=lambda x:(x["ts_ms"],x["tx"],x["token"],x["wallet"])):
        if row["event"] in seen:
            continue
        if len(seen)>=2:
            break
        seen.add(row["event"])
        trace=[]
        row["cents"],row["probe_source"],row["probe_reason"]=quote(row,confirmed,fetch,ws,trace)
        row["probe_trace"]=trace


def record(db, batch, now):
    at, hits, stats = batch
    if not 0 <= now-at <= 300000:
        raise ValueError("expired breadth sample")
    with db:
        db.execute("DELETE FROM breadth_runs WHERE stamp<?",(now-DAY,))
        db.execute("DELETE FROM breadth_seen WHERE stamp<?",(now-30*DAY,))
        before = db.total_changes
        selected = []
        for r in sorted(hits,key=lambda x:(x["ts_ms"],x["tx"],x["token"],x["wallet"])):
            if r["start"] <= now+60000 or not r["event"]:
                continue
            # The actual commit time, not publication or discovery time, gates future rows.
            added = db.execute("INSERT OR IGNORE INTO breadth_seen(wallet,event,segment,stamp,token) VALUES(?,?,?,?,?)",
                               (r["wallet"], r["event"], r["segment"], now, r.get("token"))).rowcount
            if not added:
                continue
            prior = db.execute("""SELECT count(*) FROM breadth_seen WHERE wallet=? AND segment=?
                AND stamp>=? AND stamp<?""", (r["wallet"],r["segment"],now-7*DAY,r["ts_ms"])).fetchone()[0]
            if prior>=2 and not db.execute("SELECT 1 FROM breadth_seen WHERE event=? AND stamp<? LIMIT 1",
                                           (r["event"],now)).fetchone():
                selected.append((r["event"],r["eid"],r["slug"],r["segment"],r["condition"],
                                 r["token"],now,r["start"],float(r["price"])))
        pairs = db.total_changes-before
        db.execute("DELETE FROM breadth_probes WHERE stamp<?",(now-30*DAY,))
        db.execute("DELETE FROM breadth_probe_detail WHERE stamp<?",(now-30*DAY,))
        db.execute("DELETE FROM breadth_probe_timing WHERE stamp<?",(now-30*DAY,))
        for r in hits:
            if "cents" not in r:
                continue
            added = db.execute("INSERT OR IGNORE INTO breadth_probes VALUES(?,?,?,?)",
                (r["event"],r["segment"],at,r["cents"])).rowcount
            if added:
                db.execute("INSERT INTO breadth_probe_detail VALUES(?,?,?,?)",
                    (r["event"],at,r["probe_source"],r["probe_reason"]))
                for attempt,tr in enumerate(r.get("probe_trace",[]),1):
                    db.execute("""INSERT OR IGNORE INTO breadth_probe_timing
                        (event,stamp,attempt,source,reason,cents,confirmed_ms,trade_ms,
                         trade_seen_ms,request_ms,received_ms,checked_ms,exchange_ms,
                         token,ws_state,ws_reason,ws_exchange_ms,ws_updated_ms)
                        VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                        (r["event"],at,attempt,str(tr.get("source")),str(tr.get("reason")),
                         tr.get("cents"),tr.get("confirmed_ms"),tr.get("trade_ms"),
                         tr.get("trade_seen_ms"),tr.get("request_ms"),tr.get("received_ms"),
                         tr.get("checked_ms"),tr.get("exchange_ms"),tr.get("token"),
                         tr.get("ws_state"),tr.get("ws_reason"),tr.get("ws_exchange_ms"),
                         tr.get("ws_updated_ms")))
        db.executemany("""INSERT OR IGNORE INTO breadth_forward
            (event,eid,slug,segment,condition,token,stamp,start,price) VALUES(?,?,?,?,?,?,?,?,?)""",selected)
        db.execute("INSERT OR IGNORE INTO breadth_runs VALUES(?,?,?,?,?)",
                   (at,stats["requested"],stats["nonpregame"],stats["invalid"],pairs))


def due(db, now):
    return db.execute("""SELECT event,eid,slug,condition,token,start FROM breadth_forward
        WHERE won IS NULL AND start BETWEEN ? AND ? AND checked<? ORDER BY checked,start,event LIMIT 15""",
        (now-14*DAY,now,now-900000)).fetchall()


def results(pending, lookup=markets.fetch):
    if not pending:
        return []
    data, at = lookup([r[3] for r in pending],True)
    grouped = defaultdict(list)
    for m in data:
        grouped[m["conditionId"].lower()].append(m)
    out = []
    for event,eid,slug,cid,token,start in pending:
        won = None
        try:
            m, = grouped[cid]
            ev, = m["events"]
            ids = _identity(m)["clobTokenIds"]
            prices = markets.array(m["outcomePrices"])
            statuses = [m[k] for k in ("resolutionStatus","umaResolutionStatus") if m.get(k)]
            if (str(ev["id"])==eid and ev["slug"].lower()==slug and at>=start and m.get("closed") is True
                    and statuses and set(statuses)=={"resolved"} and prices in (["0","1"],["1","0"])):
                won = int(prices[ids.index(token)])
        except BAD:
            pass
        out.append((at,won,at if won is not None else None,event))
    return out


def settle(db, rows, now):
    with db:
        db.executemany("""UPDATE breadth_forward SET checked=?,won=?,resolved=?
            WHERE event=? AND won IS NULL AND start<=?""",
            [(*r,r[0]) for r in rows if r[0] <= now])


def stats(db, now):
    last, pages, requested, live, invalid, pairs = db.execute("""SELECT max(stamp),count(*),
        sum(requested),sum(nonpregame),sum(invalid),sum(pairs) FROM breadth_runs WHERE stamp BETWEEN ? AND ?""",
        (now-DAY,now)).fetchone()
    by_segment = {}
    for seg,n,wallets,repeat in db.execute("""SELECT segment,sum(n),count(*),sum(n>=2) FROM
        (SELECT wallet,segment,count(*) n FROM breadth_seen WHERE stamp BETWEEN ? AND ? GROUP BY wallet,segment)
        GROUP BY segment ORDER BY sum(n) DESC""",(now-7*DAY,now)):
        by_segment[seg] = dict(pairs=n,wallets=wallets,repeat=repeat)
    for seg,n,done,wins,price in db.execute("""SELECT segment,count(*),count(won),sum(won),
        avg(price) FILTER(WHERE won IS NOT NULL) FROM breadth_forward GROUP BY segment"""):
        by_segment.setdefault(seg,dict(pairs=0,wallets=0,repeat=0)).update(
            forward=n,settled=done,hit=wins/done if done>=100 else None,source=price if done>=100 else None)
    probes = db.execute("""SELECT segment,count(*),count(cents),sum(cents>=50000),sum(cents>=100000)
          FROM breadth_probes WHERE stamp BETWEEN ? AND ? GROUP BY segment""",(now-7*DAY,now))
    for seg,n,valid,medium,large in probes:
        by_segment.setdefault(seg,dict(pairs=0,wallets=0,repeat=0)).update(
            probes=n,valid=valid,medium=medium or 0,large=large or 0)
    details=db.execute("""SELECT coalesce(d.source,'legacy'),coalesce(d.reason,'legacy'),count(*)
        FROM breadth_probes p LEFT JOIN breadth_probe_detail d ON d.event=p.event AND d.stamp=p.stamp
        WHERE p.stamp BETWEEN ? AND ? GROUP BY 1,2 ORDER BY 3 DESC""",(now-7*DAY,now))
    return dict(last=last,pages=pages,requested=requested or 0,live=live or 0,invalid=invalid or 0,
                quality=[dict(source=x,reason=y,n=n) for x,y,n in details],
                pairs=pairs or 0,segments=by_segment)
