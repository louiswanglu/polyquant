"""Point-in-time sports discovery and isolated paper replay. No network or orders."""

import argparse
from collections import Counter, defaultdict
from contextlib import closing
from datetime import datetime
import json
from pathlib import Path
import sqlite3
import time

from fee_audit import leg
from sports_profile import profile
from sports_ledger import simulate


def segment(m):
    tags = {t.get("slug") for t in m.get("tags") or []}
    kind = m.get("sportsMarketType")
    if "soccer" in tags and kind in ("moneyline", "totals", "first_half_totals"):
        return "soccer:" + kind
    for prefix in ("cs2", "dota2"):
        if (m.get("slug") or "").startswith(prefix + "-") and kind in ("moneyline", "child_moneyline"):
            return prefix + (":map" if kind == "child_moneyline" else ":series")


def kickoff(m):
    try:
        dt = datetime.fromisoformat(m["gameStartTime"].replace("Z", "+00:00"))
        if dt.tzinfo is not None:
            return int(dt.timestamp() * 1000)
    except (KeyError, AttributeError, ValueError, OverflowError):
        return None


def archive(db, markets, end):
    # Keep other markets of the same event for cross-market behaviour checks.
    paths, outcomes = defaultdict(list), []
    pairs = markets.execute("""SELECT DISTINCT condition,token FROM markets
        WHERE category='sports' AND observed_ms<=?""", (end,)).fetchall()
    coverage = Counter()
    for condition, token in pairs:
        snapshots = markets.execute("""SELECT observed_ms,event_id,payout,raw FROM markets
            WHERE condition=? AND token=? AND observed_ms<=? ORDER BY observed_ms""",
            (condition, token, end)).fetchall()
        events = {event for _, event, _, _ in snapshots if event}
        payouts = {p for _, _, p, _ in snapshots if p is not None}
        if len(events) > 1 or len(payouts) > 1:
            raise ValueError("conflicting sports market evidence; review archive")
        if not events:
            coverage["ambiguous_assets"] += 1
            continue
        event = events.pop()
        resolved, payout = next(((t, p) for t, e, p, _ in snapshots
                                 if e == event and p is not None), (None, None))
        if resolved is not None:
            outcomes.append(dict(condition=condition, token=token, event=event,
                                 payout=payout, resolved_ms=resolved))
        metadata = []
        for t, e, p, raw in snapshots:
            m = json.loads(raw)
            metadata.append((t, segment(m), kickoff(m), e == event and p is None
                             and m.get("closed") is False and m.get("active") is True))
        i = -1
        for wallet, ts, seen, side, price, size in db.execute("""
                SELECT lower(wallet),ts*1000,first_seen_ms,side,price,size FROM trades
                WHERE token=? AND lower(json_extract(raw,'$.condition_id'))=?
                AND first_seen_ms<=? AND ts<=? ORDER BY first_seen_ms,ts,tx,rowid""",
                (token, condition, end, end // 1000)):
            while i+1 < len(metadata) and metadata[i+1][0] <= seen:
                i += 1
            _, group, start, tradable = metadata[i] if i >= 0 else (None, None, None, False)
            coverage["sports_fills"] += 1
            if i < 0:
                coverage["missing_prior_metadata"] += 1
            if group and start and ts < start and seen < start and tradable:
                coverage["scheduled_pregame_fills"] += 1
            else:
                group = None
            paths[wallet, event].append(dict(wallet=wallet, event=event, condition=condition,
                token=token, ts_ms=ts, seen_ms=seen, price=str(price), size=str(size), side=side,
                segment=group, start_ms=start, payout=payout, resolved_ms=resolved))
    return paths, outcomes, coverage


def discover(paths, cutoff) -> dict:
    groups = defaultdict(list)
    for (wallet, _), rows in paths.items():
        first = min(rows, key=lambda r: (r["ts_ms"], r["seen_ms"]))
        if first["segment"]:
            groups[wallet, first["segment"]].extend(rows)
    profiles = []
    for (wallet, group), rows in sorted(groups.items()):
        rows.sort(key=lambda r: (r["ts_ms"], r["seen_ms"]))
        scores = profile(rows, cutoff)
        if scores["events"]:
            profiles.append(dict(wallet=wallet, segment=group, **scores))
    return dict(cutoff_ms=cutoff, training_events=sorted({e for _, e in paths}), profiles=profiles)


def forward(paths, frozen, markets):
    pool = {(p["wallet"], p["segment"]) for p in frozen["profiles"] if p["candidate"]}
    excluded = set(frozen["training_events"])
    cutoff = frozen["cutoff_ms"]
    for (wallet, event), rows in sorted(paths.items()):
        if event in excluded:
            continue
        first = min(rows, key=lambda r: (r["seen_ms"], r["ts_ms"]))
        if (wallet, first["segment"]) not in pool or min(first["seen_ms"], first["ts_ms"]) <= cutoff:
            continue
        batch = [r for r in rows if r["seen_ms"] == first["seen_ms"]]
        if any(r["side"] != "BUY" or r["token"] != first["token"] for r in batch):
            continue
        fee = leg(markets, dict(first, entry_price="0.5", shares="1"), "entry", first["seen_ms"])
        signal = {k: v for k, v in first.items() if k not in ("payout", "resolved_ms")}
        yield dict(signal, fee_rate=str(fee["rate"]) if fee else None)


def snapshots(stream, tokens, end):
    for line in stream:
        b = json.loads(line)
        if b["token"] not in tokens or b["received_ms"] > end:
            continue
        data = b["payload"]
        if data["asset_id"] != b["token"] or data["market"].lower() != b["condition"]:
            raise ValueError("book identity mismatch")
        received = b["received_ms"]
        yield dict(condition=b["condition"], token=b["token"], ts_ms=received,
                   request_ms=b["request_ms"], exchange_ms=int(data["timestamp"]),
                   asks=[[a["price"], a["size"]] for a in data["asks"]])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data", type=Path, default=Path("data"))
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--frozen", type=Path)
    parser.add_argument("--books", type=Path)
    args = parser.parse_args()
    end = time.time_ns() // 1_000_000
    frozen = json.loads(args.frozen.read_text()) if args.frozen else None
    if args.frozen and (not isinstance(frozen, dict) or frozen["cutoff_ms"] >= end):
        parser.error("freeze must precede replay")
    report: dict

    def database(name):
        return closing(sqlite3.connect((args.data / name).resolve().as_uri() + "?mode=ro", uri=True))

    with database("trades.sqlite") as db, database("markets.sqlite") as markets:
        if frozen and not any(p["candidate"] for p in frozen["profiles"]):
            paths, results, coverage = {}, [], Counter(empty_pool=1)
        else:
            paths, results, coverage = archive(db, markets, end)
        if frozen:
            signals = list(forward(paths, frozen, markets))
            tokens = {s["token"] for s in signals}
            books = []
            if tokens:
                with (args.books or args.data / "books.jsonl").open() as stream:
                    books = list(snapshots(stream, tokens, end))
            ledger = simulate(signals, books, results)
            report = dict(frozen_ms=frozen["cutoff_ms"], as_of_ms=end, ledger=ledger)
            summary = dict(signals=len(signals), statuses=Counter(r["status"] for r in ledger),
                           rejects=Counter(r["reason"] for r in ledger if r["status"] == "rejected"))
        else:
            report = discover(paths, end)
            profiles = report["profiles"]
            summary = dict(wallets=len({p["wallet"] for p in profiles}),
                           segments=Counter(p["segment"] for p in profiles),
                           most_resolved=max((p["resolved_events"] for p in profiles), default=0),
                           candidates=sum(p["candidate"] for p in profiles))
    report.update(coverage=coverage, summary=summary, research_only=True)
    with args.output.open("x") as out:
        json.dump(report, out, allow_nan=False)
    print(json.dumps(dict(coverage=coverage, **summary)))


if __name__ == "__main__":
    main()
