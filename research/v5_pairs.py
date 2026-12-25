"""Read-only V5 diagnostics; archived observations can never create V5 signals."""

from contextlib import closing
from decimal import Decimal as D
from pathlib import Path
import sqlite3
from statistics import median


LIMIT = 500
STALE_MS = 120_000
EPSILON = D("1e-10")


def _sample(rows, now):
    groups = {}
    counts = dict(input_n=0, duplicates=0, invalid=0, future=0)
    for r in rows:
        counts["input_n"] += 1
        try:
            ts, seen = r["ts_ms"], r["seen_ms"]
            if type(ts) is not int or type(seen) is not int or ts < 0 or ts > seen:
                raise ValueError
            if seen > now:
                counts["future"] += 1
                continue
            tx, wallet, token, side = r["tx"], r["wallet"], r["token"], r["side"]
            if not all(isinstance(v, str) and v for v in (tx,wallet,token)) or side not in ("BUY","SELL"):
                raise ValueError
            size, price = D(r["size"]), D(r["price"])
            if not (0 < size < D("Infinity") and 0 < price <= 1):
                raise ValueError
        except (KeyError, ValueError, TypeError, ArithmeticError):
            counts["invalid"] += 1
            continue
        fills = groups.setdefault((tx.lower(), wallet.lower(), token, side), {})
        fill = (ts, size, price)
        if fill in fills:
            counts["duplicates"] += 1
        fills[fill] = min(seen, fills.get(fill, seen))
    selected = sorted(groups, key=lambda k: (min(groups[k].values()), k), reverse=True)[:LIMIT]
    counts["sample_n"] = len(selected)
    counts["unique_n"] = len(groups)
    sample = {k: next(iter(groups[k].items())) for k in selected if len(groups[k]) == 1}
    counts["ambiguous"] = len(selected) - len(sample)
    counts["comparable_n"] = len(sample)
    return counts, sample


def _check_index(db, name, first):
    # These names are fixed by src/bin/collect.rs and research/polygon.py. A
    # schema change must fail closed rather than scan a multi-gigabyte archive.
    row = db.execute(f"PRAGMA index_info({name})").fetchone()
    if not row or row[2] != first:
        raise ValueError("index_unavailable")


def _tip(db, chain, now):
    if not chain:
        _check_index(db, "by_time", "ts")
        rows = db.execute("""SELECT ts,first_seen_ms FROM trades INDEXED BY by_time
                             WHERE ts<=? ORDER BY ts DESC LIMIT 128""", (now//1000,))
        for ts, seen in rows:
            if 0 <= ts*1000 <= seen <= now:
                return ts*1000, seen
        return None, None
    _check_index(db, "matches_height", "height")
    columns = list(db.execute("PRAGMA table_info(verified_blocks)"))
    if not any(c[1] == "height" and c[2].upper() == "INTEGER" and c[5] == 1 for c in columns):
        raise ValueError("unindexed_checkpoint")
    blocks = db.execute("SELECT height,hash,seen_ms FROM verified_blocks ORDER BY rowid DESC LIMIT 64")
    checkpoint = None
    for height, block_hash, verified in blocks:
        if not 0 <= verified <= now:
            continue
        if checkpoint is None:
            checkpoint = verified
        rows = db.execute("""SELECT ts,seen_ms,block_hash FROM matches INDEXED BY matches_height
                             WHERE height=? ORDER BY rowid DESC LIMIT 128""", (height,))
        for ts, seen, actual in rows:
            if actual == block_hash and 0 <= ts*1000 <= seen <= now:
                return ts*1000, max(checkpoint, seen)
    return None, checkpoint


def _lookup(db, chain, key, now):
    tx, wallet, token, side = key
    if chain:
        return db.execute("""SELECT m.ts,m.size,m.price,max(m.seen_ms,b.seen_ms)
            FROM matches AS m INDEXED BY sqlite_autoindex_matches_1
            CROSS JOIN verified_blocks AS b ON b.rowid=m.height AND b.hash=m.block_hash
            WHERE m.tx=? AND lower(m.wallet)=? AND m.token=? AND m.side=?
            AND m.seen_ms<=? AND b.seen_ms<=? LIMIT 2""", (*key, now, now)).fetchall()
    return db.execute("""SELECT ts,size,price,first_seen_ms
        FROM trades INDEXED BY sqlite_autoindex_trades_1
        WHERE tx IN (?,?) AND lower(wallet)=? AND token=? AND side=?
        AND first_seen_ms<=? LIMIT 2""",
        (tx, "0x"+tx[2:].upper() if tx.startswith("0x") else tx.upper(), wallet, token, side, now)).fetchall()


def _source(path, chain, sample, now):
    empty: dict = dict(available=False,error=None,matched=0,missing=0,ambiguous=0,mismatch=0,clock_conflict=0,
                 source_first=0,v5_first=0,tie=0,median_source_age_ms=None,median_v5_age_ms=None,
                 median_v5_minus_source_ms=None,latest_ts_ms=None,latest_seen_ms=None,lag_ms=None,stale=None)
    counts: dict = empty.copy()
    paired = {}
    source_ages, v5_ages, deltas = [], [], []
    try:
        with closing(sqlite3.connect(path.resolve().as_uri()+"?mode=ro", uri=True, timeout=1)) as db:
            db.execute("BEGIN")
            _check_index(db, "sqlite_autoindex_matches_1" if chain else "sqlite_autoindex_trades_1", "tx")
            ts, stamp = _tip(db, chain, now)
            lag = now - ts if ts is not None else None
            counts.update(available=True, latest_ts_ms=ts, latest_seen_ms=stamp, lag_ms=lag,
                          stale=lag > STALE_MS if lag is not None else None)
            for key, ((ts, size, price), v5) in sample.items():
                hits = _lookup(db, chain, key, now)
                if len(hits) != 1:
                    counts["ambiguous" if hits else "missing"] += 1
                    continue
                sec, qty, px, observed = hits[0]
                try:
                    same = sec*1000 == ts and D(qty) == size and abs(D(px)-price) <= EPSILON
                except (ArithmeticError, TypeError, ValueError):
                    same = False
                if not same:
                    counts["mismatch"] += 1
                elif type(observed) is not int or observed < ts:
                    counts["clock_conflict"] += 1
                else:
                    paired[key] = observed
                    counts["source_first" if observed < v5 else "v5_first" if observed > v5 else "tie"] += 1
                    source_ages.append(observed-ts)
                    v5_ages.append(v5-ts)
                    deltas.append(v5-observed)
    except (sqlite3.Error, OSError, TypeError, ValueError, OverflowError) as exc:
        empty["error"] = str(exc) if str(exc) in ("index_unavailable", "unindexed_checkpoint") else type(exc).__name__
        return empty, {}
    if paired:
        counts.update(matched=len(paired), median_source_age_ms=median(source_ages),
                      median_v5_age_ms=median(v5_ages), median_v5_minus_source_ms=median(deltas))
    return counts, paired


def compare(rows, data_root, now_ms) -> dict:
    """Use only observations available by now_ms. No rows or wallet IDs are returned."""
    if type(now_ms) is not int or now_ms < 0:
        raise ValueError("invalid now_ms")
    result, sample = _sample(rows, now_ms)
    root = Path(data_root)
    chain, c = _source(root/"polygon.sqlite", True, sample, now_ms)
    api, a = _source(root/"trades.sqlite", False, sample, now_ms)
    deltas = [a[k]-c[k] for k in a.keys() & c.keys()]
    result.update(chain=chain, api=api, both_matched=len(deltas),
                  median_api_minus_chain_ms=median(deltas) if deltas else None,
                  limitations=["独立只读诊断，不回填信号；匹配样本不代表全市场或真实发布时间。",
                               "按交易哈希、钱包、资产、方向唯一配对；量价或时间不符、多义均不计入速度。",
                               "水位为索引末端有限样本，超过120秒标记落后；成交稀疏不代表停服。",
                               "API 和 V5 可能依赖同一上游；差值为 V5 减来源，正值表示来源先看到。",
                               "两库快照非原子；链上仅含已校验区块内的可见撮合，无法保证完整覆盖。"] )
    return result
