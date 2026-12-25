"""Independent V4 paper ledger. One quote per source signal, independent budgets."""

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import closing
from decimal import Decimal as D
import fcntl
from http.client import HTTPException
import json
from pathlib import Path
import shutil
import sqlite3
import time

from books import now_ms
import sports_feed
import sports_live_paper as paper
from sports_ledger import STAKE
from v4_compare import compare, POOLS
from v4_identity import repair
from v4_model import score


ERRORS = (OSError, HTTPException, ValueError, KeyError, TypeError, ArithmeticError, IndexError)
DAY = 86_400_000


def init(db):
    enrolled = paper.init(db, dict(version=4, strict={}, shadow={}, cutoff_ms=0), dynamic=True)
    db.executescript("""
        CREATE TABLE IF NOT EXISTS audits(wallet TEXT, seen INTEGER, evidence TEXT);
        CREATE TABLE IF NOT EXISTS quarantine(wallet TEXT PRIMARY KEY, until_ms INTEGER, reason TEXT);
    """)
    with db:
        for k, body in db.execute("SELECT id,body FROM orders WHERE status='queued'").fetchall():
            db.execute("UPDATE orders SET body=?,status='rejected' WHERE id=?",
                       (json.dumps(paper.reject(json.loads(body), "interrupted")), k))
    return enrolled


def selection(root, now):
    s = json.loads((root / "selection.json").read_text())
    model, controls = s.pop("model"), s.pop("control")
    if set(model) & set(controls):
        raise ValueError("cohort overlap")
    if not 0 <= now - s["updated_ms"] <= 900000:
        s["stale"] = True
        model, controls = {}, {}
    return s, dict(model=model, unfiltered=model, control=controls)


def fetch(wallet, root):
    page, received = sports_feed.fetch(wallet)
    data, audit = repair(page["data"], cache_path=root/"forward_identity.sqlite")
    # A fix can only become tradable after its confirmation, never at the raw timestamp.
    return dict(page, data=data), now_ms() if audit else received, audit, received


def accept(db, config, wallet, enrolled, response):
    page, seen, audit, received = response
    if audit:
        with db:
            db.execute("INSERT INTO audits VALUES(?,?,?)", (wallet, received, json.dumps(audit)))
    bad = next((a for a in audit if a["reason"] != "verified"), None)
    if bad:
        with db:
            db.execute("INSERT OR REPLACE INTO quarantine VALUES(?,?,?)",
                       (wallet, seen+6*3600000, bad["reason"]))
        return
    with db:
        data = sports_feed.poll(db, wallet, enrolled, response=(page, seen))
        paper.ingest(db, config, wallet, data, pools=POOLS)


def depth(raw):
    levels = [(D(str(a["price"])),D(str(a["size"]))) for a in raw["payload"]["asks"]]
    if not levels:
        return "0"
    cap = min(p for p, _ in levels) + D("0.02")
    return str(sum(p*q for p,q in levels if p <= cap))


def decision(db, pool, row, quote):
    # Do not copy a rejected quote's counterfactual fills into the ledger.
    if quote["status"] != "pending":
        return paper.reject(row, quote["reason"])
    frozen = row["screen"]
    event = row["event"]
    if not (frozen["observed_ms"] <= frozen["published_ms"] < row["ts_ms"]
            and row["ts_ms"]-frozen["observed_ms"] <= 2*DAY):
        return paper.reject(row, "outside_cohort")
    if D(row["source_usd"]) < STAKE or max(D(row["price"]), D(quote["price_vwap"])) >= D("0.90"):
        return paper.reject(row, "common_price_or_size")
    if row["exchange_ms"] < row["ts_ms"]:
        return paper.reject(row, "pre_signal_book")
    if pool != "control":
        model = frozen["segments"].get(row["segment"])
        if not model or model["observed_ms"] != frozen["observed_ms"]:
            return paper.reject(row, "outside_segment")
        if any(str(s["event"]) == event for m in frozen["segments"].values() for s in m["samples"]):
            return paper.reject(row, "training_overlap")
        signal = score(model,row["price"],row["fee_rate"],row["source_usd"])
        execution = score(model,quote["price_vwap"],row["fee_rate"],row["source_usd"])
        row.update(source_evaluation=signal, evaluation=execution, probability=execution["probability"],
                   evaluated_price=quote["price_vwap"])
        if pool == "model" and not (signal["eligible"] and execution["eligible"]):
            return paper.reject(row, "score_veto")
    if db.execute("""SELECT 1 FROM orders WHERE pool=? AND event_id=?
                  AND status IN ('pending','won','lost')""",(pool,event)).fetchone():
        return paper.reject(row, "duplicate_event")
    veto = paper.risk(db,pool,row)
    if veto:
        return paper.reject(row,veto)
    return {**quote, **row, "status":"pending"}


def execute(db):
    todo = db.execute("SELECT DISTINCT source_id FROM orders WHERE status='queued' ORDER BY source_id").fetchall()
    for ref, in todo:
        jobs = db.execute("SELECT id,pool,body FROM orders WHERE source_id=? AND status='queued' ORDER BY id",
                          (ref,)).fetchall()
        first, evidence = json.loads(jobs[0][2]), []
        first.pop("screen")
        try:
            quote = paper.price_order(db, "shared", {}, first, evidence, quote_only=True)
            if quote["status"] == "pending":
                raw = json.loads(evidence[0])
                first.update(depth_usd=depth(raw), exchange_ms=int(raw["payload"]["timestamp"]))
        except ERRORS as exc:
            quote = paper.reject(first,"quote_error:"+type(exc).__name__)
        with db:
            for key,pool,body in jobs:
                row = dict(first, screen=json.loads(body)["screen"])
                result = decision(db,pool,row,quote)
                db.execute("UPDATE orders SET status=?,body=?,book=?,event_id=? WHERE id=?",
                           (result["status"],json.dumps(result,allow_nan=False),
                            evidence[0] if evidence else None,result["event"],key))


def snapshot(db, roster, info, enrolled):
    orders = []
    for k,pool,body in db.execute("SELECT id,pool,body FROM orders ORDER BY id"):
        r = json.loads(body)
        r.pop("raw",None)
        r.pop("screen",None)
        orders.append(dict(r,id=k,pool=pool))
    result = compare(orders)
    for pool,group in result["groups"].items():
        cash, exposure, _ = paper.account(db,pool)
        group.update(cash=str(cash), exposure=str(exposure), wallets=len(roster[pool]))
    latest = [dict(r,pool=r["pool"]) for r in orders[-40:][::-1]]
    watched = set(roster["control"]) | set(roster["model"])
    heartbeats = [t for w,t in db.execute("SELECT wallet,last_ok_ms FROM watch") if w in watched and t]
    funnel,recent = paper.stats(db)
    return dict(result, orders=latest, recent=recent, funnel=funnel, study=info, enrolled_ms=enrolled,
                now_ms=now_ms(), active=sum(now_ms()-t<120000 for t in heartbeats),
                quarantined=db.execute("SELECT count(*) FROM quarantine WHERE until_ms>?", (now_ms(),)).fetchone()[0],
                errors=[r[0] for r in db.execute("SELECT message FROM errors ORDER BY id DESC LIMIT 4")])


def run(db, root, once=False):
    enrolled = init(db)
    next_settlement = 0
    worker = settlement = None
    with ThreadPoolExecutor(max_workers=4) as feeds, ThreadPoolExecutor(max_workers=2) as jobs:
        while not (root/"STOP").exists():
            if shutil.disk_usage(root).free < 20*1024**3 or (root/"paper.sqlite").stat().st_size > 2*1024**3:
                return
            stamp = now_ms()
            info, roster = selection(root, stamp)
            blocked = dict(db.execute("SELECT wallet,until_ms FROM quarantine WHERE until_ms>?",(stamp,)))
            wallets = (set(roster["model"]) | set(roster["control"])) - blocked.keys()
            with db:
                db.executemany("INSERT OR IGNORE INTO watch(wallet) VALUES(?)", [(w,) for w in wallets])
            if settlement and (settlement.done() or once):
                try:
                    settlement.result()
                except ERRORS as exc:
                    paper.record_error(db,"settle",exc)
                settlement = None
            if not settlement and stamp >= next_settlement:
                settlement = jobs.submit(paper.run_worker,root/"paper.sqlite",paper.settle)
                next_settlement = stamp+60000
            requests = {feeds.submit(fetch,w,root):w for w in wallets}
            for future in as_completed(requests):
                w = requests[future]
                try:
                    accept(db,roster,w,enrolled,future.result())
                except ERRORS as exc:
                    paper.record_error(db,w[:8],exc)
                if worker is not None and worker.done():
                    worker.result()
                    worker = None
                if worker is None and db.execute("SELECT 1 FROM orders WHERE status='queued' LIMIT 1").fetchone():
                    worker = jobs.submit(paper.run_worker,root/"paper.sqlite",execute)
            if worker and (worker.done() or once):
                worker.result()
                worker = None
            if not worker and db.execute("SELECT 1 FROM orders WHERE status='queued' LIMIT 1").fetchone():
                worker = jobs.submit(paper.run_worker,root/"paper.sqlite",execute)
            if once:
                for task in (worker,settlement):
                    if task:
                        task.result()
            db.execute("BEGIN")
            with db:
                state = snapshot(db,roster,info,enrolled)
                blocked = dict(db.execute("SELECT wallet,until_ms FROM quarantine WHERE until_ms>?", (stamp,)))
            for filename, obj in (("blocked",blocked),("status",state)):
                tmp = root/(filename+".tmp")
                tmp.write_text(json.dumps(obj,allow_nan=False))
                tmp.replace(root/(filename+".json"))
            if once:
                return
            time.sleep(8)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--once",action="store_true")
    args = parser.parse_args()
    root = Path("data")
    with (root/"paper.lock").open("a") as lock, closing(sqlite3.connect(root/"paper.sqlite",timeout=20)) as db:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        run(db,root,args.once)
