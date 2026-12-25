"""Read-only wallet supply diagnostics. Never changes cohorts or uses outcomes as trades."""
from collections import Counter, defaultdict
from contextlib import closing
from decimal import Decimal
import json
from pathlib import Path
import sqlite3
import sys

from books import now_ms
from v4_model import train

DAY = 86400000


def audit(db, at):
    counts = Counter()
    events = defaultdict(set)
    # Latest completed research only. Never resurrect superseded models on retry failure.
    for wallet, raw, stamp in db.execute("""SELECT l.wallet,h.report,h.stamp FROM lane l
            LEFT JOIN history h ON l.wallet=h.wallet AND l.last_ms=h.stamp"""):
        counts["lane"] += 1
        if raw is None or not at-2*DAY < stamp <= at:
            counts["missing_or_stale"] += 1
            continue
        r = json.loads(raw)
        if (wallet[-1] in "0123" or r.get("wallet")!=wallet or r.get("observed_ms")!=stamp
                or r.get("complete") is not True or r.get("reasons")!=[]
                or r.get("anomaly_count")!=0 or not .90<=r.get("coverage",0)<=1):
            counts["quality_veto"] += 1
            continue
        counts["clean"] += 1
        approved = train(r)
        if approved:
            counts["approved_wallets"] += 1
        for key, data in r["segments"].items():
            p = data["profile"]
            rows = data["samples"]
            if (set(p["reasons"]) - {"insufficient_resolved_events"} or p["invalid_events"]
                    or not len(rows) <= p["events"] <= len(rows)*1.25
                    or p["resolved_events"] != len(rows) or p["retained_events"] < .90*len(rows)
                    or any(p[x+"_events"] > .10*p["events"] for x in ("early_sell","reverse","overlap","cross_market"))):
                counts["segment_veto"] += 1
                continue
            if len({str(x["event"]) for x in rows})!=len(rows):
                counts["duplicate_events"] += 1
                continue
            group = "approved" if key in approved else ("sparse" if len(rows)<30 else "not_approved")
            counts[group+"_segments"] += 1
            for row in rows:
                if at-30*DAY<=row["ts_ms"]<stamp:
                    event = str(row["event"])
                    events[group].add(event)
                    if Decimal(row["price"])>=Decimal("0.75"):
                        events[group+"_favorites"].add(event)
    return dict(asof_ms=at, counts=dict(counts), distinct={k:len(s) for k,s in events.items()},
                sparse_incremental=len(events["sparse"]-events["approved"]),
                sparse_favorite_incremental=len(events["sparse_favorites"]-events["approved"]))


if __name__=="__main__":
    with closing(sqlite3.connect(Path(sys.argv[1]).resolve().as_uri()+"?mode=ro",uri=True)) as db:
        print(json.dumps(audit(db,now_ms()),sort_keys=True))
