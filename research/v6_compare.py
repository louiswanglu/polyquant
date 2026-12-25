"""Read-only V6 reconciliation: Rust observations vs V5 confirmations and Rust vs Python paper orders."""

from collections import Counter
from contextlib import closing
from decimal import Decimal as D
from statistics import median
import sqlite3


def read(db, sql):
    with closing(db.cursor()) as cur:
        return cur.execute(sql).fetchall()


def compare(direct_path, v5_path, v6_path):
    result = {"direct": {"observations": 0, "linked": 0, "unmapped": 0,
                          "wallet_counts": 0, "latency_ms": None},
              "orders": {"rust": {}, "python_v5": {}, "rust_verified": 0}}
    try:
        d = sqlite3.connect(direct_path.as_uri() + "?mode=ro", uri=True)
        v5 = sqlite3.connect(v5_path.as_uri() + "?mode=ro", uri=True)
        try:
            keys = {tuple(r[:4]) for r in read(d, "SELECT json_extract(body,'$.tx'), json_extract(body,'$.wallet'), json_extract(body,'$.token'), json_extract(body,'$.side') FROM observations WHERE source='chain' AND channel='rows'" )}
            rows = read(v5, "SELECT json_extract(body,'$.tx'), json_extract(body,'$.wallet'), json_extract(body,'$.token'), json_extract(body,'$.side'), json_extract(body,'$.seen_ms') FROM observations WHERE source='chain' AND channel='rows'" )
            result["direct"]["observations"] = len(keys)
            result["direct"]["linked"] = sum(tuple(r[:4]) in keys for r in rows)
            result["direct"]["wallet_counts"] = len({k[1] for k in keys})
        finally:
            v5.close(); d.close()
    except (sqlite3.Error, ValueError, TypeError):
        pass
    try:
        v6 = sqlite3.connect(v6_path.as_uri() + "?mode=ro", uri=True)
        try:
            for pool, in read(v6, "SELECT DISTINCT pool FROM orders ORDER BY pool"):
                counts = dict(read(v6, f"SELECT status,COUNT(*) FROM orders WHERE pool='{pool}' GROUP BY status"))
                result["orders"]["rust"][pool] = counts
            result["orders"]["python_v5"] = dict(read(v6, "SELECT json_extract(body,'$.status'), COUNT(*) FROM orders WHERE pool='direct' GROUP BY 1"))
        finally: v6.close()
    except (sqlite3.Error, ValueError, TypeError):
        pass
    return result
