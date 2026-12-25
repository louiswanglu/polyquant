"""Read-only arrival audit. No candidate creation, fills or wallet identifiers in output."""
from collections import defaultdict
from contextlib import closing
from decimal import Decimal as D
import json
from pathlib import Path
import sqlite3
import threading

LIMIT = 5000
HOUR = 3600000
_lock = threading.Lock()
_cached = None


def distribution(ages):
    ages = sorted(ages)
    n = len(ages)
    def p(q):
        return ages[(n*q+99)//100-1] if ages else None
    return dict(n=n, p50=p(50), p95=p(95), late=sum(a>12000 for a in ages))


def sensitivity(rows):
    """Aggregate only matched records. Never expose raw addresses or transaction IDs."""
    markets, wallets, blocks = defaultdict(list), defaultdict(list), set()
    for wallet,condition,block,delta in rows:
        markets[condition].append(delta)
        wallets[wallet].append(delta)
        blocks.add(block)
    market_medians = [distribution(values)["p50"] for values in markets.values()]
    largest = max(map(len,wallets.values()),default=0)
    # If leaders tie, remove all of them instead of picking a favorable exclusion.
    rest = [x for values in wallets.values() if len(values)<largest for x in values]
    return dict(wallets=len(wallets),conditions=len(markets),blocks=len(blocks),
                top_share=largest/len(rows) if rows else None,
                market_p50=distribution(market_medians)["p50"],
                outside_n=len(rest),outside_p50=distribution(rest)["p50"])


def compare(records, start, now):
    """Window by source timestamp, giving both observers 60 seconds to report."""
    by_feed = defaultdict(dict)
    conflicts = set()
    invalid = 0
    for feed,stamp,body in records:
        try:
            r=json.loads(body)
            if r["side"]!="BUY":
                continue
            ts=r["ts_ms"]
            if not start <= ts <= now-60000 or stamp>now:
                continue
            if ts>stamp or r["seen_ms"]!=stamp:
                raise ValueError("clock")
            if feed=="cache" and not ts-86400000<=r["timing_resolved_ms"]<ts:
                raise ValueError("unavailable mapping")
            tx=r["tx"].lower()
            idx = r.get("idx")
            if feed!="wallet" and (type(idx) is not int or idx<0):
                raise ValueError("missing log index")
            key=(tx,idx) if feed!="wallet" else (tx,r["wallet"],r["token"])
            ident=(ts,r["wallet"].lower(),r["token"],(r.get("condition") or "").lower(),
                   (r.get("block_hash") or "").lower(),r.get("height"),D(r["size"]))
            price=D(r["price"])
            if (not tx or not ident[1] or not ident[2] or not ident[-1].is_finite() or ident[-1]<=0
                    or not price.is_finite() or not 0<price<=1):
                raise ValueError("invalid observation")
            old=by_feed[feed].get(key)
            if old and (old[0]!=ident or old[1]!=price):
                conflicts.add((feed,key))
            if not old or old[2]>stamp:
                by_feed[feed][key]=(ident,price,stamp)
        except (ValueError,ArithmeticError,KeyError,TypeError,AttributeError):
            invalid+=1
    for source,key in conflicts:
        by_feed[source].pop(key,None)
    delays={k:distribution(row[2]-row[0][0] for row in by_feed[k].values())
            for k in ("wallet","chain","direct","cache","unmapped")}
    pairs,scope={},{}
    for name in ("direct","cache"):
        deltas=[]
        grouped=[]
        mismatch=missing=0
        for key,(ident,price,stamp) in by_feed[name].items():
            other=by_feed["chain"].get(key)
            if not other:
                continue
            if not all(ident[3:6]) or not all(other[0][3:6]):
                missing+=1
                continue
            if (other[0]!=ident or abs(other[1]-price)>D("1e-17")
                    or key in by_feed["unmapped"]):
                mismatch+=1
                continue
            deltas.append(other[2]-stamp)
            grouped.append((ident[1],ident[3],ident[4],other[2]-stamp))
        scope[name]=sensitivity(grouped)
        pairs[name]=dict(n=len(deltas),ahead=sum(x>0 for x in deltas),
                         saved_ms=distribution(deltas)["p50"],mismatch=mismatch,missing=missing)
    return dict(start=start,asof=now,delays=delays,pairs=pairs,sensitivity=scope,invalid=invalid,conflicts=len(conflicts))


def read_window(direct, source, now):
    epoch=int(direct.execute("SELECT v FROM meta WHERE k='timing_start'").fetchone()[0])
    start=max(epoch,now-HOUR)
    # Use timestamp indices; do not retain SQLite readers while formatting the page.
    records=[]
    truncated=False
    for label,db,sql,args in (
        ("direct",direct,"SELECT stamp,body FROM observations WHERE channel='rows' AND stamp BETWEEN ? AND ?",()),
        ("cache",direct,"SELECT stamp,body FROM timing_only WHERE stamp BETWEEN ? AND ?",()),
        ("wallet",source,"SELECT stamp,body FROM observations WHERE source=? AND channel='rows' AND stamp BETWEEN ? AND ?",("wallet",)),
        ("chain",source,"SELECT stamp,body FROM observations WHERE source=? AND channel='rows' AND stamp BETWEEN ? AND ?",("chain",)),
        ("unmapped",source,"SELECT stamp,body FROM observations WHERE source=? AND channel='unmapped' AND stamp BETWEEN ? AND ?",("chain",))):
        rows=db.execute(sql+" ORDER BY stamp DESC LIMIT ?",(*args,start,now,LIMIT+1)).fetchall()
        truncated |= len(rows)>LIMIT
        records.extend((label,t,b) for t,b in rows[:LIMIT])
    result=compare(records,start,now)
    result["truncated"]=truncated
    result["height_gap"]=int(direct.execute("SELECT v FROM meta WHERE k='height'").fetchone()[0])-int(source.execute("SELECT height FROM run").fetchone()[0])
    return result


def snapshot(now):
    global _cached
    def read_only(path):
        return closing(sqlite3.connect(Path(path).resolve().as_uri()+"?mode=ro",uri=True,timeout=.25))
    with _lock:
        if _cached and 0<=now-_cached["asof"]<30000:
            return _cached
        try:
            with read_only("data/direct.sqlite") as direct, read_only("../v5/data/forward.sqlite") as source:
                _cached=read_window(direct,source,now)
            return _cached
        except (sqlite3.Error,ValueError,OSError,TypeError,IndexError):
            return None
