"""Read-only V4 evidence. Observed batches are not a complete feed replay."""

import argparse
from collections import Counter, defaultdict
from contextlib import closing
from decimal import Decimal
import json
from pathlib import Path
import sqlite3


MAX_AGE_MS = 60_000  # Frozen V4 threshold, not the settings of a later monitor.
STAGES = {
    "source_to_seen": ("ts_ms", "seen_ms"),
    "seen_to_meta": ("seen_ms", "meta_ms"),
    "meta_to_request": ("meta_ms", "request_ms"),
    "seen_to_request": ("seen_ms", "request_ms"),
    "request_to_received": ("request_ms", "received_ms"),
    "source_to_received": ("ts_ms", "received_ms"),
    "source_to_fill": ("ts_ms", "fill_ms"),
}
TARGETS = {"soccer:moneyline", "soccer:totals", "soccer:first_half_totals",
           "cs2:series", "cs2:map", "dota2:series", "dota2:map"}


def _summary(values):
    ordered = sorted(values)
    n = len(ordered)
    result = {f"p{k}": ordered[(k*n-1)//100] if n else None for k in (50, 95, 99)}
    return dict(result, n=n, max=ordered[-1] if n else None)


def _delta(row, start, end):
    a, b = row.get(start), row.get(end)
    return b-a if type(a) is int and type(b) is int and 0 <= a <= b else None


def _parse(body):
    try:
        row = json.loads(body)
        return row if isinstance(row, dict) else {}
    except (ValueError, TypeError, RecursionError):
        return {}


def _key(r):
    # Mirror normalized V4 fill identity; compare membership, not row order.
    try:
        parts = r["tx"], r["condition"], r["token"], r["side"]
        if not all(isinstance(v, str) and v for v in parts):
            return None
        p, q = Decimal(r["price"]), Decimal(r["size"])
        if p.is_finite() and q.is_finite() and 0 < p <= 1 and q > 0:
            return (*parts, p, q, r["ts_ms"])
    except (KeyError, TypeError, ArithmeticError, ValueError):
        pass
    return None


def _wallet(index, rows):
    counts = Counter()
    batches = defaultdict(list)
    ages = []
    for seen, kind, ts, key in rows:
        counts[kind] += 1
        batches[seen].append((kind, ts, key))
        if kind == "incremental":
            ages.append(seen-ts)
    signatures, heads = set(), set()
    prev = None
    for records in batches.values():
        # Late rows are older by definition and cannot reconstruct a page head.
        times = [ts for kind, ts, _ in records if kind != "late"]
        if not times:
            continue
        head = max(times)
        if prev is not None and head < prev:
            counts["regressions"] += 1
        prev = head
        keys = [key for kind, _, key in records if kind == "gap"]
        if not keys:
            continue
        counts["gap_pages"] += 1
        heads.add(head)
        if None in keys:
            counts["unverified"] += 1
            continue
        signature = frozenset(keys)
        if signature in signatures:
            counts["repeated"] += 1
        signatures.add(signature)
    return dict(index=index, batches=len(batches), baseline_rows=counts["baseline"],
                late_rows=counts["late"], incremental_rows=counts["incremental"],
                gap_rows=counts["gap"], gap_pages=counts["gap_pages"],
                distinct_gap_pages=len(signatures), repeated_gap_pages=counts["repeated"],
                unverified_gap_pages=counts["unverified"], distinct_gap_heads=len(heads),
                head_regressions=counts["regressions"], incremental_age_ms=_summary(ages))


def _source(db, limit):
    groups = defaultdict(list)
    invalid = total = 0
    clipped = False
    omitted = None
    # Only walk the newest rowids. One extra row identifies a split boundary batch.
    for seen, decision, body in db.execute("""SELECT seen,decision,substr(body,1,65536)
            FROM source ORDER BY id DESC LIMIT ?""", (limit+1,)):
        if total == limit:
            clipped, omitted = True, seen
            break
        total += 1
        row = _parse(body)
        w, ts = row.get("wallet"), row.get("ts_ms")
        if (not isinstance(w, str) or not w or type(seen) is not int or type(ts) is not int
                or not 0 <= ts <= seen or row.get("seen_ms", seen) != seen):
            invalid += 1
            continue
        kind = decision if decision in ("baseline", "gap", "late") else "incremental"
        groups[w].append((seen, kind, ts, _key(row) if kind == "gap" else None))
    wallets, excluded = [], 0
    for w in sorted(groups):
        rows = [r for r in reversed(groups[w]) if r[0] != omitted]
        excluded += len(groups[w])-len(rows)
        if rows:
            wallets.append(_wallet(len(wallets)+1, rows))
    fields = ("gap_pages", "distinct_gap_pages", "repeated_gap_pages", "unverified_gap_pages",
              "head_regressions", "baseline_rows", "incremental_rows", "late_rows", "gap_rows")
    counts = {key: sum(r[key] for r in wallets) for key in fields}
    return dict(counts, rows=total, truncated=clipped, invalid_rows=invalid,
                omitted_boundary_rows=excluded, wallets=wallets)


def _orders(db, limit):
    targets = dict(target=0, non_target=0, unknown=0)
    stale = dict(at_seen=0, after_seen=0, unknown=0)
    samples = {name: [] for name in STAGES}
    seen_sources, invalid, attempts, clipped = set(), 0, 0, False
    unique_ages, stale_ages = [], []
    for ref, body in db.execute("""SELECT source_id,substr(body,1,1048576)
            FROM orders ORDER BY id DESC LIMIT ?""", (limit+1,)):
        if attempts == limit:
            clipped = True
            break
        attempts += 1
        r = _parse(body)
        age = _delta(r, "ts_ms", "seen_ms")
        if age is None:
            invalid += 1
        if ref is not None and ref not in seen_sources:
            seen_sources.add(ref)
            if age is not None:
                unique_ages.append(age)
        target = "unknown"
        if _delta(r, "seen_ms", "meta_ms") is not None and "segment" in r:
            if isinstance(r["segment"], str) and r["segment"] in TARGETS:
                target = "target"
            elif r["segment"] is None and r.get("reason") == "unsupported_or_inactive":
                target = "non_target"
        targets[target] += 1
        if r.get("reason") == "stale_signal":
            if age is None:
                stale["unknown"] += 1
            else:
                stale["at_seen" if age > MAX_AGE_MS else "after_seen"] += 1
                stale_ages.append(age)
        for key, stage in STAGES.items():
            elapsed = _delta(r, *stage)
            if elapsed is not None:
                samples[key].append(elapsed)
    return dict(attempts=attempts, truncated=clipped, invalid_timestamps=invalid,
                unique_sources=len(seen_sources), unique_source_age_ms=_summary(unique_ages),
                stale=stale, stale_age_ms=_summary(stale_ages), targets=targets,
                latency_ms={key: _summary(v) for key, v in samples.items()})


def audit(db, source_limit=20000, order_limit=2000) -> dict:
    """Bounded SELECTs only; reuse caller transaction or open one snapshot."""
    for n, cap in ((source_limit, 50000), (order_limit, 5000)):
        if type(n) is not int or not 1 <= n <= cap:
            raise ValueError("audit limit outside permitted range")
    owns = not db.in_transaction
    if owns:
        db.execute("BEGIN")
    try:
        return dict(source=_source(db, source_limit), orders=_orders(db, order_limit),
                    threshold_ms=MAX_AGE_MS, limitations=[
                        "仅统计最近窗口。钱包编号只对本报告有效，截断边界同毫秒批次不参与源统计。",
                        "按钱包及 seen 合并。断档页比较成交身份集合，重复页不等于重复下单或已知丢单数。",
                        "增量批次只有新增行，回退按可见批次最大成交时间计算；不能证明上游缓存或真实发布顺序。",
                        "订单分组尝试可能共享信号。分位数采用最近秩；缺失、反序时间不统计。",
                        "源时刻为秒级，seen 可能包含身份核验。after_seen 不足以区分排队、时钟异常等原因。",
                        "目标分类仅按当时已核验市场，不由标题或事后信息推测，不代表满足其余准入条件。",
                    ])
    finally:
        if owns:
            db.rollback()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("ledger", type=Path)
    args = parser.parse_args()
    with closing(sqlite3.connect(args.ledger.resolve().as_uri()+"?mode=ro", uri=True, timeout=5)) as db:
        print(json.dumps(audit(db), ensure_ascii=False, allow_nan=False))
