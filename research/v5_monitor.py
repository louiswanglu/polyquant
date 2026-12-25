"""V5 independent telemetry: never write to the baseline ledgers or create orders."""

from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import argparse
from decimal import Decimal as D
import fcntl
from http.client import HTTPException
import json
from pathlib import Path
import shutil
import sqlite3
import time
from urllib.request import Request, urlopen

from books import now_ms
from v4_scan import raw_db
import v5_audit
import v5_books
import v5_feed
import v5_pairs
import polygon
import v4_identity
import sports


DATA = Path("/home/ubuntu/polyquant/data")
V4 = Path("../v4/data")
ROOT = Path("data")
DB = ROOT / "forward.sqlite"
ERRORS = (OSError, HTTPException, TypeError, ValueError, KeyError, IndexError, ArithmeticError, sqlite3.Error)
LEAGUES = set("cs2 dota2 epl lal ucl ita bun fl1 uel mls por efl ere egy1 idn1 pt2 enl".split())


def init(db):
    v5_feed.init(db)
    v5_books.init(db)
    db.executescript("""
        CREATE TABLE IF NOT EXISTS run(id INTEGER PRIMARY KEY, enrolled INTEGER, height INTEGER, hash TEXT);
        CREATE TABLE IF NOT EXISTS polls(id INTEGER PRIMARY KEY,wallet TEXT,stamp INTEGER,state TEXT,
            rtt INTEGER,cache_s INTEGER,head_ms INTEGER,decision INTEGER,backfill INTEGER,pages INTEGER);
        CREATE TABLE IF NOT EXISTS observations(id INTEGER PRIMARY KEY,source TEXT,channel TEXT,
            stamp INTEGER,age INTEGER,warm INTEGER,body TEXT);
        CREATE TABLE IF NOT EXISTS faults(id INTEGER PRIMARY KEY,stamp INTEGER,kind TEXT,detail TEXT);
        CREATE INDEX IF NOT EXISTS source_stamp ON observations(source,stamp);
        CREATE TABLE IF NOT EXISTS unresolved(token TEXT PRIMARY KEY,due INTEGER,condition TEXT,
            title TEXT,segment TEXT,resolved INTEGER);
    """)
    with db:
        db.execute("INSERT OR IGNORE INTO run VALUES(1,?,NULL,NULL)",(now_ms(),))
    return db.execute("SELECT enrolled FROM run").fetchone()[0]


def fault(db, kind, error):
    with db:
        db.execute("INSERT INTO faults(stamp,kind,detail) VALUES(?,?,?)",
                   (now_ms(),kind,error if isinstance(error,str) else type(error).__name__))
        db.execute("DELETE FROM faults WHERE id <= (SELECT max(id)-200 FROM faults)")


def record(db, source, channel, row):
    at = row["seen_ms"]
    hit = v5_books.lookup(db,row["condition"],row["token"],at) if row.get("condition") and channel=="rows" else None
    body = dict(row, warm_quote=hit)
    db.execute("INSERT INTO observations(source,channel,stamp,age,warm,body) VALUES(?,?,?,?,?,?)",
               (source,channel,at,at-row["ts_ms"],int(hit is not None),json.dumps(body,allow_nan=False)))


def ingest(db, wallet, enrolled, response):
    with db:
        batch = v5_feed.poll(db,wallet,enrolled,response=response)
        stamp = batch["seen_ms"]
        db.execute("INSERT INTO polls(wallet,stamp,state,rtt,cache_s,head_ms,decision,backfill,pages) VALUES(?,?,?,?,?,?,?,?,?)",
                   (wallet,stamp,batch["state"],stamp-batch["request_ms"],batch["age_s"],batch["head_ms"],
                    batch["decision_ms"],batch["backfilled"],batch["pages"]))
        for key in ("rows", "late", "prior"):
            for r in batch[key]:
                channel = "baseline" if batch["baseline"] else key
                if key == "prior" and batch["state"] in ("continuous", "recovered") and r["seen_ms"] == stamp:
                    channel = "timeout"
                record(db,"wallet",channel,dict(r, page_state=batch["state"]))
    return batch["state"]


def advance(db, chain, markets, wallets, enrolled):
    """Checkpoint verified blocks in order. Arrival is our read, not the archive time."""
    height, previous = db.execute("SELECT height,hash FROM run").fetchone()
    tip = chain.execute("SELECT height,hash FROM verified_blocks ORDER BY height DESC LIMIT 1").fetchone()
    if not tip:
        return
    if height is None:
        with db:
            db.execute("UPDATE run SET height=?,hash=?",tip)
        return
    if chain.execute("SELECT hash FROM verified_blocks WHERE height=?",(height,)).fetchone() != (previous,):
        raise ValueError("checkpoint mismatch")
    if tip[0] == height:
        return
    stop = min(tip[0],height+32)
    blocks = chain.execute("SELECT height,hash,seen_ms FROM verified_blocks WHERE height>? AND height<=? ORDER BY height",
                           (height,stop)).fetchall()
    if len(blocks) != stop-height or stop <= height:
        raise ValueError("block gap")
    headers = {h:(digest,seen) for h,digest,seen in blocks}
    values = chain.execute("""SELECT height,block_hash,wallet,tx,idx,token,side,ts,size,price,seen_ms
        FROM matches INDEXED BY matches_height WHERE height>? AND height<=?""",(height,stop))
    selected = []
    for h, digest, w, tx, idx, token, side, ts, size, price, seen in values:
        if w not in wallets:
            continue
        expected, checked = headers[h]
        if digest != expected:
            raise ValueError("block identity mismatch")
        selected.append(dict(wallet=w,tx=tx,idx=idx,token=token,side=side,ts_ms=ts*1000,
                             size=size,price=price,height=h,block_hash=digest,archive_ms=max(checked,seen)))
    received = now_ms()
    for r in selected:
        pairs = set(markets.execute("SELECT DISTINCT condition FROM markets WHERE token=? AND observed_ms<=? LIMIT 2",
                                    (r["token"],received)))
        pairs.update(db.execute("""SELECT DISTINCT condition FROM v5b_targets t JOIN v5b_frames f ON t.frame=f.id
                                WHERE t.token=? AND f.stamp<=? LIMIT 2""",(r["token"],received)))
        cached = db.execute("SELECT condition,title FROM unresolved WHERE token=? AND resolved<=?",
                            (r["token"],received)).fetchone()
        if cached:
            pairs.add((cached[0],))
            r["title"] = cached[1]
        r.update(condition=next(iter(pairs))[0] if len(pairs)==1 else None,seen_ms=now_ms())
    with db:
        for r in selected:
            if r["archive_ms"] > r["seen_ms"] or r["ts_ms"] > r["archive_ms"]:
                channel = "clock"
            elif not r["condition"]:
                channel = "unmapped"
                db.execute("INSERT OR IGNORE INTO unresolved(token,due) VALUES(?,?)",(r["token"],r["seen_ms"]))
            elif r["ts_ms"] <= enrolled or r["seen_ms"]-r["ts_ms"]>60000:
                channel = "prior"
            else:
                channel = "rows"
            record(db,"chain",channel,r)
        db.execute("UPDATE run SET height=?,hash=?",(stop,headers[stop][0]))


def direct(db, wallets, enrolled):
    # Own short rolling buffer: no dependence on the older observer’s shutdown time.
    with closing(sqlite3.connect(ROOT/"chain.sqlite",timeout=8)) as chain, raw_db(DATA/"markets.sqlite") as markets:
        if int(polygon.rpc("eth_chainId",[]),16)!=137:
            raise ValueError("chain id")
        progress = polygon.advance(chain,8)
        advance(db,chain,markets,wallets,enrolled)
        processed = db.execute("SELECT height FROM run").fetchone()[0]
        if processed is not None and progress:
            with chain:
                chain.execute("DELETE FROM matches WHERE height<?",(processed-64,))
                chain.execute("DELETE FROM verified_blocks WHERE height<?",(processed-64,))
        return progress


def resolve(db):
    """Enrich up to 15 unknown tokens. Never backdate an observation or quote."""
    now = now_ms()
    pending = db.execute("""SELECT token FROM unresolved WHERE due<=?
                            ORDER BY due,token LIMIT 15""",(now,)).fetchall()
    if not pending:
        return
    tokens = [t for t, in pending]
    with db:
        db.executemany("UPDATE unresolved SET due=? WHERE token=?",[(now+600000,t) for t in tokens])
    matches = {}
    for market in v4_identity._lookup(tokens):
        evidence = v4_identity._identity(market)
        for token in set(tokens).intersection(evidence["clobTokenIds"]):
            if token in matches:
                raise ValueError("ambiguous token identity")
            matches[token] = (evidence["conditionId"],market.get("question"),sports.segment(market))
    observed = now_ms()
    with db:
        for token, (condition,title,segment) in matches.items():
            db.execute("UPDATE unresolved SET condition=?,title=?,segment=?,resolved=?,due=NULL WHERE token=?",
                       (condition,title,segment,observed,token))


def conditions(db, trades, public=()):
    # Slugs prioritize the watch list only; Gamma confirms exact identity.
    def target(raw):
        slug = (raw.get("event_slug") or raw.get("slug") or "").lower()
        return raw.get("condition_id") if slug.split("-")[0] in LEAGUES else None
    wallet = [target(json.loads(b).get("raw",{})) for b, in db.execute(
        "SELECT body FROM observations ORDER BY id DESC LIMIT 1000")]
    recent = [target(json.loads(b)) for b, in trades.execute(
        "SELECT raw FROM trades ORDER BY rowid DESC LIMIT 8000")]
    mapped = [c for c, in db.execute("SELECT condition FROM unresolved WHERE segment IS NOT NULL ORDER BY resolved DESC LIMIT 6")]
    first = list(dict.fromkeys(mapped+[c for c in wallet if c]))[:10]
    fresh = [target(raw) for raw in public]
    return list(dict.fromkeys(first + [c for c in fresh+recent if c]))[:40]


def warm(db, refresh):
    if refresh:
        public = []
        try:
            req = Request("https://data-api.polymarket.com/v2/trades?limit=1000",
                          headers={"User-Agent":"polyquant/v5-markets"})
            with urlopen(req,timeout=8) as reply:
                public=json.load(reply)["data"]
            if not isinstance(public,list) or not all(isinstance(x,dict) for x in public):
                public=[]
        except ERRORS as exc:
            fault(db,"markets",exc)
        with raw_db(DATA/"trades.sqlite") as trades:
            requested = conditions(db,trades,public)
        v5_books.refresh(db,requested,now_ms())
    return v5_books.sample(db,now_ms())


def reference(db):
    with raw_db(V4/"paper.sqlite") as old:
        stats = v5_audit.audit(old)
        rows = [json.loads(b) for b, in old.execute("""SELECT body FROM source
            WHERE decision NOT IN ('gap','baseline','late') ORDER BY id DESC LIMIT 500""")]
    stamp = now_ms()
    v4pairs = v5_pairs.compare(rows,DATA,stamp)
    live = [json.loads(b) for b, in db.execute("""SELECT body FROM observations
        WHERE source='wallet' AND channel IN ('rows','timeout') ORDER BY id DESC LIMIT 500""")]
    return dict(v4=stats, historical=v4pairs, live=v5_pairs.compare(live,DATA,now_ms()),checked_ms=now_ms())


def live_pairs(db, enrolled):
    # Pair the actual collector reads, not the older archive timestamps.
    samples = {}
    for source, body in db.execute("""SELECT source,body FROM observations WHERE channel NOT IN
            ('baseline','clock','late') AND NOT (source='wallet' AND channel='prior')
            ORDER BY id DESC LIMIT 5000"""):
        r = json.loads(body)
        if r["ts_ms"] <= enrolled:
            continue
        key = tuple(r[k] for k in ("wallet","tx","token","side"))
        samples.setdefault(key,{}).setdefault(source,[]).append(r)
    deltas, first, ages = [], Counter(), []
    for both in samples.values():
        if len(both) != 2:
            first[next(iter(both))+"_only"] += 1
            continue
        if any(len(rows)!=1 for rows in both.values()):
            first["ambiguous"] += 1
            continue
        a,b = both["wallet"][0],both["chain"][0]
        if (a["ts_ms"] != b["ts_ms"] or D(a["size"]) != D(b["size"])
                or abs(D(a["price"])-D(b["price"]))>D("1e-10")):
            first["mismatch"] += 1
            continue
        delta = a["seen_ms"]-b["seen_ms"]
        deltas.append(delta)
        first["chain_first" if delta>0 else "wallet_first" if delta<0 else "tie"] += 1
        ages.append(min(a["seen_ms"],b["seen_ms"]) - a["ts_ms"])
    return dict(first, matched=len(deltas), wallet_minus_chain=v5_audit._summary(deltas),
                earliest=v5_audit._summary(ages))


def snapshot(db, wallets, enrolled, report):
    stamp = now_ms()
    polls = db.execute("SELECT wallet,state,rtt,cache_s,decision-stamp,stamp,backfill FROM polls ORDER BY id DESC LIMIT 5000").fetchall()
    active = {w for w,_,_,_,_,at,_ in polls if at>stamp-120000} & set(wallets)
    stats = dict(states=dict(Counter(r[1] for r in polls)),count=len(polls),
                 request=v5_audit._summary([r[2] for r in polls]),
                 recovery=v5_audit._summary([r[4] for r in polls if r[4]>0]),
                 cache=v5_audit._summary([1000*r[3] for r in polls if r[3] is not None]),
                 backfill=sum(r[6] for r in polls))
    sources = {}
    for source in ("chain", "wallet"):
        rows = db.execute("""SELECT channel,age,warm FROM observations WHERE source=?
            AND channel<>'baseline' ORDER BY stamp DESC LIMIT 5000""", (source,)).fetchall()
        sources[source] = dict(channels=dict(Counter(r[0] for r in rows)),warm=sum(r[2] for r in rows),
                               delay=v5_audit._summary([age for channel,age,_ in rows if channel!="clock"]))
    recent = []
    for source,channel,age,body in db.execute("""SELECT source,channel,age,body FROM observations
            WHERE channel<>'baseline' ORDER BY stamp DESC LIMIT 20"""):
        r=json.loads(body)
        title = r.get("raw",{}).get("title") or r.get("title")
        if channel == "unmapped":
            found = db.execute("SELECT title FROM unresolved WHERE token=? AND resolved IS NOT NULL", (r["token"],)).fetchone()
            if found:
                title = "事后核实 · " + str(found[0])
        recent.append(dict(source=source,channel=channel,age=age,side=r["side"],price=r["price"],
                           seen=r["seen_ms"], title=title,warm=bool(r["warm_quote"])))
    return dict(now=stamp,enrolled=enrolled,wallets=len(wallets),active=len(active),polls=stats,
                height=db.execute("SELECT height FROM run").fetchone()[0],sources=sources,
                pairs=live_pairs(db,enrolled),books=v5_books.summary(db,stamp),recent=recent,
                errors=db.execute("SELECT stamp,kind,detail FROM faults ORDER BY id DESC LIMIT 6").fetchall(),
                reference=report)


def roster():
    # Read current V4 cohort, never inject a hand-picked address.
    s=json.loads((V4/"selection.json").read_text())
    if not 0 <= now_ms()-s["updated_ms"] <= 900000:
        raise ValueError("expired selection")
    return sorted(set(s["control"]) | set(s["model"]))[:12]


def task(kind, *args):
    with closing(sqlite3.connect(DB, timeout=8)) as db:
        if kind == "feed":
            return ingest(db,*args)
        if kind == "books":
            try:
                resolve(db)
            except ERRORS as exc:
                fault(db,"identity",exc)
            return warm(db,*args)
        if kind == "chain":
            return direct(db,*args)
        if kind == "report":
            return reference(db)
        raise ValueError("unknown job")


def run(once=False):
    with closing(sqlite3.connect(DB,timeout=8)) as db, ThreadPoolExecutor(max_workers=4) as feeds, \
            ThreadPoolExecutor(max_workers=3) as workers:
        enrolled = init(db)
        wallets = []
        report = {}
        pending, failures = {}, Counter()
        due: dict[str,float] = {}
        last_chain = {}
        next_publish = next_meta = 0
        with db:
            db.execute("""INSERT OR IGNORE INTO unresolved(token,due)
                SELECT DISTINCT json_extract(body,'$.token'),0 FROM observations WHERE channel='unmapped'""")
        while not (ROOT/"STOP").exists():
            if shutil.disk_usage(ROOT).free < 20*1024**3 or DB.stat().st_size > 1024**3:
                print("storage limit: stopped", flush=True)
                return
            tick = time.monotonic()
            if tick >= next_publish:
                try:
                    wallets = roster()
                except ERRORS as exc:
                    wallets = []
                    fault(db,"roster",exc)
            for wallet in wallets:
                if wallet not in pending and due.get(wallet,0)<=tick:
                    pending[wallet] = feeds.submit(task,"feed",wallet,enrolled,None)
            if "chain" not in pending and due.get("chain",0)<=tick:
                pending["chain"] = workers.submit(task,"chain",set(wallets),enrolled)
            if "books" not in pending and due.get("books",0)<=tick:
                refresh = tick >= next_meta
                pending["books"] = workers.submit(task,"books",refresh)
                if refresh:
                    next_meta=tick+75
            if "report" not in pending and due.get("report",0)<=tick:
                pending["report"] = workers.submit(task,"report")
            for name, job in list(pending.items()):
                if not once and not job.done():
                    continue
                try:
                    value = job.result()
                    if name=="report":
                        report=value
                    if name=="chain" and value:
                        last_chain=dict(value,stamp=now_ms())
                    failures[name]=0
                except ERRORS as exc:
                    failures[name]+=1
                    fault(db, name if name in ("report","chain","books") else "wallet",exc)
                # v26: poll the on-chain source every second (it is a batched
                # JSON-RPC read, cheap) and wallet feeds every other second.
                # Previously every source waited 5s after completion, which
                # put a floor under measured source latency.
                due[name]=time.monotonic()+({"report":60,"chain":1,"books":3}.get(name,2)
                    if not failures[name] else min(300,5*2**min(failures[name],6)))
                del pending[name]
            if tick>=next_publish:
                db.execute("BEGIN")
                with db:
                    state=snapshot(db,wallets,enrolled,report)
                    state["chain_progress"]=last_chain
                tmp=ROOT/"status.tmp"
                tmp.write_text(json.dumps(state,allow_nan=False))
                tmp.replace(ROOT/"status.json")
                if once:
                    print({k:state[k] for k in ("wallets","active","height","books","errors")})
                    return
                next_publish=tick+5
            time.sleep(0.25)


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--once",action="store_true")
    args=parser.parse_args()
    with (ROOT/"monitor.lock").open("a") as lock:
        fcntl.flock(lock,fcntl.LOCK_EX | fcntl.LOCK_NB)
        run(args.once)
