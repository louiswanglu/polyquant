"""Sample pregame participants without consulting winners; external archives stay read-only."""

from contextlib import closing
import fcntl
import json
from pathlib import Path
import sqlite3

from books import now_ms
from v4_discovery import discover, event_count


def raw_db(path):
    return closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=12))


def collect(root, archive):
    with (root / "scan.lock").open("a") as handle, raw_db(archive/"trades.sqlite") as trades, \
            raw_db(archive/"markets.sqlite") as markets:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        cutoff = now_ms()
        total = event_count(markets, cutoff)
        wallets = {}
        for offset in range(0, total, 20):
            for item in discover(trades, markets, cutoff, limit=20, offset=offset):
                w = item["wallet"]
                p = wallets.setdefault(w, dict(events=set(), days=set(), buys=0, sells=0))
                p["events"].update(item["event_ids"])
                p["days"].update(item["day_ids"])
                for side in ("buys", "sells"):
                    p[side] += item[side]
        for p in wallets.values():
            p["events"], p["days"] = len(p["events"]), len(p["days"])
        result = dict(cutoff_ms=cutoff, finished_ms=now_ms(), events=total, wallets=wallets)
        tmp = root/"reverse.tmp"
        tmp.write_text(json.dumps(result))
        tmp.replace(root/"reverse.json")
        print(dict(events=total, addresses=len(wallets), repeat=sum(p["events"]>=2 for p in wallets.values())), flush=True)


if __name__ == "__main__":
    collect(Path("data"), Path("/home/ubuntu/polyquant/data"))
