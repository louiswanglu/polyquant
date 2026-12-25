"""Bounded sports research queue. No authority over real orders."""

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import closing
from decimal import Decimal as D
import fcntl
import json
from pathlib import Path
import re
import shutil
import sqlite3
import time
from urllib.request import Request, urlopen

from books import now_ms
from sports_confidence import evaluate, bucket_key
from sports_paths import analyze
from sports_tiers import explore


DAY = 86_400_000
MAX_WALLETS = 10_000
TRIALS = MAX_WALLETS * 7 * 18 * 30  # screening budget, not independent validation


def init(db):
    db.executescript("""
        CREATE TABLE IF NOT EXISTS queue(wallet TEXT PRIMARY KEY, priority INTEGER, due INTEGER,
            attempts INTEGER DEFAULT 0, error TEXT, last_ms INTEGER, summary TEXT);
        CREATE TABLE IF NOT EXISTS reports(wallet TEXT, stamp INTEGER, body TEXT,
            PRIMARY KEY(wallet, stamp));
        CREATE TABLE IF NOT EXISTS discovery(id INTEGER PRIMARY KEY, stamp INTEGER, error TEXT);
    """)


def enqueue(db, priorities):
    left = MAX_WALLETS - db.execute("SELECT count(*) FROM queue").fetchone()[0]
    entries = [(w, n) for w, n in priorities.items() if re.fullmatch(r"0x[0-9a-f]{40}", w)]
    with db:
        for wallet, priority in sorted(entries, key=lambda item: (-item[1], item[0])):
            if left <= 0:
                break
            left -= db.execute("INSERT OR IGNORE INTO queue(wallet,priority,due) VALUES(?,?,0)",
                               (wallet, priority)).rowcount


def seed(db, frozen, watch):
    priorities = {}
    for p in frozen["profiles"]:
        w = p["wallet"]
        priorities[w] = max(priorities.get(w, 0), min(p["events"], 100))
    priorities.update({w: 500 for w in watch})
    enqueue(db, priorities)


def discover(db):
    # Rolling public sample only; no claim of exhaustive market coverage.
    req = Request("https://data-api.polymarket.com/v2/trades?limit=1000",
                  headers={"User-Agent": "polyquant/sports-discovery"})
    with urlopen(req, timeout=12) as response:
        rows = json.load(response)["data"]
    priorities = {}
    for r in rows:
        slug = (r.get("event_slug") or "").lower()
        if r.get("side") == "BUY" and re.match(r"^(epl|lal|ucl|ita|bun|fl1|cs2|dota2|uel|mls|por|efl|ere)-", slug):
            priorities[r["proxy_wallet"].lower()] = 0
    enqueue(db, priorities)


def summarize(report):
    leaders, approved = [], {}
    for name, data in report["segments"].items():
        samples, p = data["samples"], data["profile"]
        gate = set(report["reasons"]) | set(p["reasons"])
        if not report["complete"] or report["coverage"] < 0.8 or not p["candidate"]:
            gate.add("path_gate")
        # Use the upper cent of each bucket and a reference rate, then retest
        # the executable VWAP with its actual fee schedule before filling.
        buckets = {int(D(s["price"]) * 20) for s in samples if bucket_key(s["price"])} or {18}
        for k in sorted(buckets):
            price = str(D(k) / 20 + D("0.04"))
            result = evaluate(samples, price, "0.05", trials=TRIALS)
            reasons = sorted(gate | set(result["reasons"]))
            leaders.append(dict(result, wallet=report["wallet"], segment=f"{name} @ {price}",
                                eligible=not reasons and result["eligible"], reasons=reasons))
            if not reasons and result["eligible"]:
                entry = approved.setdefault(name, dict(samples=samples, buckets=[]))
                entry["buckets"].append(result["bucket"])
    if not leaders:
        leaders.append(dict(wallet=report["wallet"], segment="—", n=0, win_rate=None, lower=None, edge=None,
                            reasons=report["reasons"] or ["no_segment"], eligible=False))
    return dict(leaders=leaders, approved=approved, observed_ms=report["observed_ms"], trials=TRIALS)


def select_batch(db, now, limit):
    """Alternate coverage lanes, not profit-ranked. One writer schedules all work."""
    rows = db.execute("""SELECT wallet,priority,attempts FROM queue
        WHERE due<=? AND attempts<30 ORDER BY due,random()""", (now,)).fetchall()
    offset = db.execute("SELECT coalesce(sum(attempts),0) FROM queue").fetchone()[0]
    selected = []
    for i in range(min(limit, len(rows))):
        # Explicit watch names first; then give each discovery lane a turn.
        preferred = [r for r in rows if r[1] >= 500]
        lane = (offset+i) % 5
        if not preferred:
            preferred = [r for r in rows if (r[2]>0, r[1]==0, r[1]==1, r[1]>=2, True)[lane]]
        target = (preferred or rows)[0]
        selected.append(target)
        rows.remove(target)
    return selected


def research(item, cache):
    wallet, priority, count = item
    depth = 600 if priority >= 500 or count else 120
    return analyze(wallet, pages=15 if depth == 600 else 5, max_conditions=depth, cache_path=cache)


def store_report(db, item, started, future):
    wallet, priority, count = item
    try:
        r = future.result()
        if r["wallet"] != wallet or not started <= r["observed_ms"] <= now_ms():
            raise ValueError("report mismatch")
        summary = summarize(r)
        summary["candidate"] = explore(r)
        summary["cache_hits"] = r.get("cache_hits", 0)
        problems = set(r["reasons"])
        failure = next((s for s in ("market_error", "trade_page_error", "pagination_error",
                                   "invalid_trade_rows") if s in problems), None)
        if failure:
            # Repeated malformed responses must not dominate the scan queue.
            retry = min(24, 2**min(count,5)) * 3600000
        elif priority >= 500 or summary["approved"] or summary["candidate"]:
            retry = DAY
        elif not count and problems & {"history_truncated", "low_metadata_coverage"} and not any(
                s.startswith("high_") for s in problems):
            retry = 6*3600000
        else:
            retry = 7*DAY
        with db:
            db.execute("INSERT INTO reports VALUES(?,?,?)", (wallet, r["observed_ms"], json.dumps(r, allow_nan=False)))
            db.execute("""UPDATE queue SET attempts=attempts+1,last_ms=?,summary=?,error=?,due=?
                          WHERE wallet=?""", (r["observed_ms"], json.dumps(summary, allow_nan=False),
                                              failure, now_ms()+retry, wallet))
    except (OSError, ValueError, IndexError, ArithmeticError, KeyError, TypeError, sqlite3.Error) as exc:
        with db:
            db.execute("UPDATE queue SET error=?,due=?,attempts=attempts+1 WHERE wallet=?",
                       (type(exc).__name__, now_ms()+3600000, wallet))
        print("analysis failure", type(exc).__name__, flush=True)


def membership(previous, pool, entries, stamp, cap=8):
    """Only a new admission or a new wallet report resets its effective time."""
    old = previous.get(pool, {}) if 0 <= stamp-previous.get("updated_ms", -DAY) <= 900000 else {}
    selected = {}
    for wallet, evidence in entries[:cap]:
        prior = old.get(wallet, {})
        since = prior.get("admitted_ms", stamp)
        same = prior.get("observed_ms") == evidence["observed_ms"]
        published = prior.get("published_ms", stamp) if same else stamp
        selected[wallet] = dict(evidence, admitted_ms=since, published_ms=published)
    return selected


def publish(db, root):
    stamp = now_ms()
    target = root / "research.json"
    prior = json.loads(target.read_text()) if target.exists() else {}
    total, analyzed, errors = db.execute("SELECT count(*),count(summary),count(error) FROM queue").fetchone()
    types = dict(db.execute("SELECT error,count(*) FROM queue WHERE error IS NOT NULL GROUP BY error"))
    leaders, eligible, candidates = [], {}, []
    hits = 0
    for w, body, error in db.execute("SELECT wallet,summary,error FROM queue WHERE summary IS NOT NULL ORDER BY last_ms DESC,wallet"):
        s = json.loads(body)
        hits += s.get("cache_hits", 0)
        if error or not 0 <= stamp - s["observed_ms"] < 7*DAY:
            continue
        leaders.append(max(s["leaders"], key=lambda x: (x["eligible"], x["n"], x["lower"] or 0)))
        if stamp - s["observed_ms"] >= 2*DAY:
            continue
        if s["approved"]:
            eligible[w] = dict(segments=s["approved"], observed_ms=s["observed_ms"], trials=s["trials"])
        if s.get("candidate"):
            candidates.append((w, dict(segments=s["candidate"], observed_ms=s["observed_ms"])))
    leaders.sort(key=lambda x: (x["eligible"], x["n"], x["lower"] or 0), reverse=True)
    chosen = [(r["wallet"], eligible[r["wallet"]]) for r in leaders if r["wallet"] in eligible]
    # Maintain cohort membership until expiry/removal rather than favoring recent reports.
    candidates.sort(key=lambda x: (x[0] not in prior.get("explorers", {}), x[1]["observed_ms"], x[0]))
    last = db.execute("SELECT stamp,error FROM discovery WHERE id=1").fetchone()
    state = dict(total=total, analyzed=analyzed, errors=errors, updated_ms=stamp, eligible=len(eligible),
                 discovery=last, leaders=leaders[:12], pool=membership(prior,"pool",chosen,stamp),
                 candidate_count=len(candidates), cache_hits=hits, error_types=types,
                 explorers=membership(prior,"explorers",candidates,stamp))
    tmp = root / "research.tmp"
    tmp.write_text(json.dumps(state, allow_nan=False))
    tmp.replace(target)
    return state


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--root", type=Path, default=Path("data"))
    p.add_argument("--seed", type=Path)
    p.add_argument("--once", action="store_true")
    args = p.parse_args()
    root = args.root
    with (root / "research.lock").open("a") as lock, closing(sqlite3.connect(root / "study.sqlite")) as db:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        init(db)
        if args.seed:
            seed(db, json.loads(args.seed.read_text()), json.loads((root / "roster.json").read_text())["shadow"])
        while not (root / "STOP").exists():
            if shutil.disk_usage(root).free < 20*1024**3 or sum(
                    f.stat().st_size for f in root.glob("*.sqlite")) >= 4*1024**3:
                return
            last = db.execute("SELECT stamp FROM discovery WHERE id=1").fetchone()
            if not last or now_ms() - last[0] >= 300000:
                error = None
                try:
                    discover(db)
                except (OSError, TypeError, KeyError, ValueError) as exc:
                    error = type(exc).__name__
                    print("discovery failure", error, flush=True)
                with db:
                    db.execute("INSERT OR REPLACE INTO discovery VALUES(1,?,?)", (now_ms(), error))
            started = now_ms()
            batch = select_batch(db, started, 1 if args.once else 2)
            with ThreadPoolExecutor(max_workers=2) as workers:
                jobs = {workers.submit(research, item, root / "cache.sqlite"): item for item in batch}
                for job in as_completed(jobs):
                    store_report(db, jobs[job], started, job)
                    if not args.once:
                        publish(db, root)
            if args.once:
                state = publish(db, root)
                print({k:v for k,v in state.items() if k not in ("leaders", "pool", "explorers")})
                return
            if not batch:
                publish(db, root)
            time.sleep(10 if batch else 30)


if __name__ == "__main__":
    main()
