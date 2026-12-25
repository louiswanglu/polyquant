"""Independent V4 discovery and pre-trade evidence; never write V3 data."""

from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from http.client import HTTPException
import fcntl
import json
from pathlib import Path
import shutil
import sqlite3
import time

import pregame_candidates
import pregame_breadth as breadth
from books import now_ms
from sports_paths import analyze
from sports_study import membership, DAY
from v4_identity import repair
from v4_model import train
from v4_scan import collect, raw_db

DISCOVERY_ERRORS = (OSError, HTTPException) + pregame_candidates.BAD


def init(db):
    db.executescript("""
    CREATE TABLE IF NOT EXISTS lane(wallet TEXT PRIMARY KEY, priority INTEGER, origin TEXT,
        due INTEGER DEFAULT 0, attempts INTEGER DEFAULT 0, last_ms INTEGER, models TEXT, reason TEXT);
    CREATE TABLE IF NOT EXISTS history(wallet TEXT, stamp INTEGER, report TEXT, PRIMARY KEY(wallet,stamp));
    CREATE TABLE IF NOT EXISTS fixes(reason TEXT PRIMARY KEY, n INTEGER);
    """)
    pregame_candidates.init(db)
    breadth.init(db)


def reserved(wallet):
    # Fixed holdout partition is assigned before inspecting any historical results.
    return wallet[-1] in "0123"


def register(db, reverse, legacy):
    names = {}
    for wallet, row in reverse["wallets"].items():
        if reserved(wallet) or not row["buys"]:
            continue
        low = row["buys"] <= max(1,row["days"]) * 10 and not row["sells"]
        names[wallet] = (100 + min(row["events"],40) if low else 10, "reverse")
    # Seed the diagnostic lane from malformed rows, never historical profitability.
    for wallet, error in legacy:
        if not reserved(wallet):
            names.setdefault(wallet, (60 if error else 1, "identity" if error else "archive"))
    with db:
        db.executemany("""INSERT INTO lane(wallet,priority,origin) VALUES(?,?,?)
            ON CONFLICT(wallet) DO UPDATE SET priority=excluded.priority,origin=excluded.origin
            WHERE excluded.priority>lane.priority""", [(w,*v) for w,v in names.items()])


def study(wallet, root):
    evidence = []
    def normalize(rows):
        fixed, audit = repair(rows, cache_path=root/"identity.sqlite")
        for a in audit:
            a["raw"] = rows[a["index"]]
        evidence.extend(audit)
        return fixed
    report = analyze(wallet, pages=12, max_conditions=500, cache_path=root/"resolved.sqlite", normalize=normalize)
    report["identity"] = evidence
    return report


def research(db, root):
    count = db.execute("SELECT coalesce(sum(attempts),0) FROM lane").fetchone()[0]
    origin = ("identity", "reverse", "reverse", "archive", "reverse")[count % 5]
    item = db.execute("""SELECT wallet, attempts FROM lane WHERE due<=? AND attempts<30
        ORDER BY models IS NOT NULL DESC, (origin=?) DESC, priority DESC, due, wallet LIMIT 1""",
        (now_ms(),origin)).fetchone()
    if not item:
        return
    w, attempt = item
    try:
        r = study(w, root)
        models = train(r)
        reason = ",".join(r["reasons"]) or (None if models else "segment_gate")
        retry = DAY if models else 7*DAY
        if any(k in r["reasons"] for k in ("trade_page_error","market_error","pagination_error")):
            retry = min(24,2**attempt)*3600000
        with db:
            db.executemany("""INSERT INTO fixes VALUES(?,?) ON CONFLICT(reason)
                DO UPDATE SET n=n+excluded.n""", Counter(x["reason"] for x in r["identity"]).items())
            db.execute("INSERT INTO history VALUES(?,?,?)", (w,r["observed_ms"],json.dumps(r,allow_nan=False)))
            db.execute("""UPDATE lane SET attempts=attempts+1,last_ms=?,models=?,reason=?,due=?
                         WHERE wallet=?""", (r["observed_ms"],json.dumps(models) if models else None,
                                            reason,now_ms()+retry,w))
    except (ValueError, TypeError, KeyError, ArithmeticError, OSError, IndexError) as exc:
        with db:
            db.execute("UPDATE lane SET attempts=attempts+1,models=NULL,reason=?,due=? WHERE wallet=?",
                       (type(exc).__name__,now_ms()+3600000,w))
        print("research failed",type(exc).__name__,flush=True)


def publish(db, root, reverse):
    path = root / "selection.json"
    old = json.loads(path.read_text()) if path.exists() else {}
    stamp = now_ms()
    blocked_path = root/"blocked.json"
    blocked = json.loads(blocked_path.read_text()) if blocked_path.exists() else {}
    controls = [(w,dict(observed_ms=reverse["finished_ms"])) for w,r in reverse["wallets"].items()
                if reserved(w) and r["buys"] and r["events"] >= 2 and blocked.get(w,0) <= stamp]
    controls.sort(key=lambda x: (x[0] not in old.get("control",{}), x[0]))
    chosen = [(w,dict(observed_ms=t,segments=json.loads(m))) for w,t,m in db.execute(
        "SELECT wallet,last_ms,models FROM lane WHERE models IS NOT NULL AND last_ms>? ORDER BY wallet",
        (stamp-2*DAY,)) if not reserved(w) and blocked.get(w,0) <= stamp]
    chosen.sort(key=lambda x: x[0] not in old.get("model",{}))
    total, scanned = db.execute("SELECT count(*),count(last_ms) FROM lane").fetchone()
    reasons = Counter()
    for reason, in db.execute("SELECT reason FROM lane WHERE reason IS NOT NULL"):
        reasons.update(reason.split(","))
    identity = dict(db.execute("SELECT reason,n FROM fixes"))
    state = dict(updated_ms=stamp, total=total, analyzed=scanned, reverse=len(reverse["wallets"]),
                 frame=reverse["events"], cutoff_ms=reverse["cutoff_ms"], identity=identity,
                 vetoes=dict(reasons.most_common(8)), approved=len(chosen),
                 discovery=pregame_candidates.stats(db,stamp), breadth=breadth.stats(db,stamp),
                 control=membership(old,"control",controls,stamp,cap=6),
                 model=membership(old,"model",chosen,stamp,cap=6))
    tmp = root/"selection.tmp"
    tmp.write_text(json.dumps(state,allow_nan=False))
    tmp.replace(path)
    return state


def research_batch(pending):
    """One public page, independent market checks and settlement. No database in worker."""
    primary = extra = settled = None
    try:
        settled = breadth.results(pending)
    except DISCOVERY_ERRORS as exc:
        print("breadth settlement:",type(exc).__name__,flush=True)
    try:
        rows, seen = pregame_candidates.public_page()
    except DISCOVERY_ERRORS as exc:
        print("public page:",type(exc).__name__,flush=True)
        return primary, extra, settled
    try:
        primary = pregame_candidates.candidates(rows,seen)
    except DISCOVERY_ERRORS as exc:
        print("wallet discovery:",type(exc).__name__,flush=True)
    try:
        extra = breadth.sample(rows,seen,pregame_candidates.PREFIX)
        breadth.probe(extra,ws=lambda r,t: breadth.ws_snapshot(Path("../v6/data/ws_books.sqlite"),r,t))
    except DISCOVERY_ERRORS as exc:
        print("breadth discovery:",type(exc).__name__,flush=True)
    return primary, extra, settled


def main():
    root = Path("data")
    with ((root/"study.lock").open("a") as lock,
          closing(sqlite3.connect(root/"research.sqlite")) as db,
          ThreadPoolExecutor(max_workers=1) as worker):
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        init(db)
        last = pending = None
        due = 0
        while not (root/"STOP").exists():
            if shutil.disk_usage(root).free < 20*1024**3 or sum(p.stat().st_size for p in root.glob("*.sqlite"))>4*1024**3:
                return
            if pending is not None and pending.done():
                try:
                    primary, extra, settled = pending.result()
                    stamp = now_ms()
                    if primary is not None:
                        pregame_candidates.record(db,primary,stamp)
                    else:
                        due = time.monotonic() + 300
                    if extra is not None:
                        breadth.record(db,extra,stamp)
                    if settled:
                        breadth.settle(db,settled,stamp)
                except DISCOVERY_ERRORS as exc:
                    print("pregame discovery:",type(exc).__name__,flush=True)
                    due = time.monotonic() + 300
                pending = None
            if pending is None and time.monotonic() >= due:
                pending = worker.submit(research_batch, breadth.due(db,now_ms()))
                due = time.monotonic() + 90
            page = root/"reverse.json"
            if not page.exists() or now_ms() - page.stat().st_mtime*1000 >= 12*3600000:
                collect(root,Path("/home/ubuntu/polyquant/data"))
            reverse = json.loads(page.read_text())
            if last != reverse["cutoff_ms"]:
                with raw_db(Path("../v3/data/study.sqlite")) as old:
                    register(db,reverse,old.execute("SELECT wallet,error FROM queue"))
                last = reverse["cutoff_ms"]
                publish(db,root,reverse)
            research(db,root)
            publish(db,root,reverse)
            time.sleep(15)


if __name__ == "__main__":
    main()
