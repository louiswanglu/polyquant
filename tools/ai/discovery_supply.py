"""Read-only discovery/breadth window aggregates; no wallets, reasons or outcomes are exported."""

import probe_timing

DAY = 86_400_000
KNOWN_REASONS = {
    "ok", "chase", "thin", "empty", "minimum", "invalid", "timeout", "stale",
    "before_confirmation", "unavailable", "identity", "clock", "legacy",
}


def require(ok):
    if not ok:
        raise ValueError("invalid discovery evidence")


def _window_counts(db, table, start, end):
    # Every reported count is conditioned on an explicit [start,end) window.
    if table == "discovery_runs":
        values = db.execute(
            "SELECT count(*), coalesce(sum(rows),0), coalesce(sum(requested),0), "
            "coalesce(sum(unverified),0), coalesce(sum(added),0), "
            "count(CASE WHEN requested>0 THEN 1 END) "
            "FROM discovery_runs WHERE stamp>=? AND stamp<?", (start, end)).fetchone()
        require(all(type(v) is int and v >= 0 for v in values))
        runs, rows_seen, queries, unverified, added, lookup_runs = values
        return dict(runs=runs, rows_seen=rows_seen, condition_queries=queries,
                    unverified=unverified, added_pairs=added, lookup_runs=lookup_runs)
    values = db.execute(
        "SELECT count(*), coalesce(sum(requested),0), coalesce(sum(nonpregame),0), "
        "coalesce(sum(invalid),0), coalesce(sum(pairs),0) "
        "FROM breadth_runs WHERE stamp>=? AND stamp<?", (start, end)).fetchone()
    require(all(type(v) is int and v >= 0 for v in values))
    runs, queries, nonpregame, invalid, added = values
    return dict(runs=runs, condition_queries=queries,
                disabled_reasons=dict(nonpregame=nonpregame, invalid=invalid),
                added_pairs=added)

def _seen(db, table, start, end, condition):
    total = db.execute(f"SELECT count(*) FROM {table} WHERE stamp>=? AND stamp<?", (start, end)).fetchone()[0]
    wallets = db.execute(
        f"SELECT count(DISTINCT wallet) FROM {table} WHERE stamp>=? AND stamp<?",
        (start, end)).fetchone()[0]
    events = db.execute(
        f"SELECT count(DISTINCT event) FROM {table} WHERE stamp>=? AND stamp<?",
        (start, end)).fetchone()[0]
    repeats = 0
    repeat_in_lane = 0
    repeat_not_lane = 0
    for wallet, _ in db.execute(
            f"SELECT wallet,count(DISTINCT event) FROM {table} WHERE stamp>=? AND stamp<? GROUP BY wallet HAVING count(DISTINCT event)>=2",
            (start, end)):
        repeats += 1
        if condition == "discovery":
            in_lane = db.execute("SELECT 1 FROM lane WHERE wallet=? LIMIT 1", (wallet,)).fetchone()
            repeat_in_lane += int(bool(in_lane))
            repeat_not_lane += int(not in_lane)
    out = dict(pairs=total, wallets=wallets, events=events, repeat_wallets=repeats)
    if condition == "discovery":
        out.update(repeat_in_lane=repeat_in_lane, repeat_not_in_lane=repeat_not_lane)
    return out


def _probe_quality(db, start, end):
    rows = db.execute(
        "SELECT coalesce(d.source,'legacy'),coalesce(d.reason,'legacy'),count(*) "
        "FROM breadth_probes p LEFT JOIN breadth_probe_detail d ON d.event=p.event AND d.stamp=p.stamp "
        "WHERE p.stamp>=? AND p.stamp<? GROUP BY 1,2 ORDER BY 3 DESC", (start, end)).fetchall()
    out = [dict(source=str(source), reason=reason if reason in KNOWN_REASONS else "other", n=n)
           for source, reason, n in rows]
    return sorted(out, key=lambda row: (-row["n"], row["source"], row["reason"]))


def summarize(db, end, start):
    require(type(end) is int and type(start) is int and 0 < end - start <= 30 * DAY and start < end)
    discovery = _window_counts(db, "discovery_runs", start, end)
    discovery["seen"] = _seen(db, "discovery_seen", start, end, "discovery")
    queued, studied, models = db.execute(
        "SELECT count(*),count(l.last_ms),count(l.models) FROM discovery_queue q "
        "LEFT JOIN lane l USING(wallet)").fetchone()
    discovery["queue"] = dict(queued=queued, studied=studied, with_model=models)
    breadth = _window_counts(db, "breadth_runs", start, end)
    breadth["seen"] = _seen(db, "breadth_seen", start, end, "breadth")
    probes = db.execute(
        "SELECT count(distinct event),count(cents),count(CASE WHEN cents=0 THEN 1 END),"
        "coalesce(sum(cents>=50000),0),coalesce(sum(cents>=100000),0) "
        "FROM breadth_probes WHERE stamp>=? AND stamp<?", (start, end)).fetchone()
    breadth["probes"] = dict(events=probes[0], with_cents=probes[1], zero_cents=probes[2],
                             medium=probes[3], large=probes[4],
                             quality=_probe_quality(db, start, end))
    events, settled, wins = db.execute(
        "SELECT count(*),count(CASE WHEN won IS NOT NULL AND resolved<=? THEN 1 END),"
        "coalesce(sum(CASE WHEN resolved<=? THEN won ELSE 0 END),0) "
        "FROM breadth_forward WHERE stamp>=? AND stamp<?", (end, end, start, end)).fetchone()
    breadth["forward"] = dict(events=events, settled=settled, wins=wins)
    breadth["timing"] = probe_timing.summary(db, start, end)
    require(all(type(v) is int and 0 <= v <= events for v in (events, settled, wins))
            and 0 <= wins <= settled <= events)
    return dict(window=dict(start_ms=start, end_ms=end),
                discovery=discovery, breadth=breadth,
                note="Windowed run counters; cumulative queue snapshot; event rows "
                     "are deduplicated units, not independent outcomes; probes are not orders.")