"""Read-only discovery from a settled *sports* event page, never a PnL label.

Freeze cutoff_ms across pages. Empty address batches are possible even before
event_count is exhausted. Results describe locally visible fills, not all venue
participants, wallet turnover, positions, or verified hold-to-resolution behavior.
"""

from bisect import bisect_right
from collections import defaultdict
import json
import re

from sports import kickoff


_SETTLED = """FROM markets WHERE category='sports' AND observed_ms<=?
               AND event_id IS NOT NULL AND trim(event_id)<>'' AND payout IS NOT NULL"""
_WALLET = re.compile(r"0x[0-9a-f]{40}")
_CHUNK = 512


def event_count(markets, cutoff_ms):
    """Size of the paging frame, before filtering out unrelated sports."""
    return markets.execute("SELECT count(DISTINCT event_id) " + _SETTLED, (cutoff_ms,)).fetchone()[0]


def _pregame(raw):
    try:
        market = json.loads(raw)
        tags = {str(t.get("slug")).lower() for t in market.get("tags") or []}
        slug = (market.get("slug") or "").lower()
        if not (tags & {"soccer", "esports"} or slug.startswith(("cs2-", "dota2-", "lol-", "val-"))):
            return None
        if (market.get("active") is not True or market.get("closed") is not False
                or market.get("live") is True or market.get("acceptingOrders") is False):
            return None
        events = market.get("events") or []
        if len(events) > 1 or (events and events[0].get("live") is True):
            return None
        start = kickoff(market)
        if start:
            return start, (events[0].get("slug") if events else None)
    except (TypeError, AttributeError, ValueError, IndexError, KeyError):
        return None


def _timelines(markets, event, condition, end):
    # The condition is settled by cutoff. Admit either token, not only the
    # token whose settlement row happened to be cached. Never inspect the payout.
    records = markets.execute("""SELECT token, observed_ms, event_id, category, payout IS NOT NULL, raw
        FROM markets WHERE condition=? AND observed_ms<=? ORDER BY token, observed_ms""",
        (condition, end))
    timelines = defaultdict(list)
    stop = end + 1
    for token, at, known_event, kind, closed, raw in records:
        if known_event and known_event != event:
            return
        if closed:
            stop = min(stop, at)
        evidence = _pregame(raw) if known_event == event and kind == "sports" and not closed else None
        timelines[token].append((at, evidence))
    for token, snapshots in timelines.items():
        usable = [e[0] for at, e in snapshots if e and at < min(stop, e[0])]
        if usable:
            yield token, snapshots, min(stop, max(usable))


def _observations(trades, token, snapshots, stop, condition):
    # A bounded rowid seek releases the read cursor between chunks. Require
    # the archive index explicitly rather than falling back to scanning gigabytes.
    times = [s[0] for s in snapshots]
    after = 0
    while True:
        rows = trades.execute("""SELECT rowid,lower(wallet),side,ts,first_seen_ms,raw
            FROM trades INDEXED BY by_token WHERE token=? AND rowid>?
            AND first_seen_ms>=? AND first_seen_ms<? AND ts>=0 AND ts<=?
            ORDER BY rowid LIMIT ?""", (token, after, times[0], stop, (stop-1)//1000, _CHUNK)).fetchall()
        for _, wallet, side, ts, seen, raw in rows:
            if side not in ("BUY", "SELL") or not wallet or not _WALLET.fullmatch(wallet):
                continue
            evidence = snapshots[bisect_right(times, seen) - 1][1]
            if not evidence or ts * 1000 > seen or seen >= evidence[0]:
                continue
            try:
                r = json.loads(raw)
                if (r["condition_id"].lower() != condition.lower() or
                        (evidence[1] and r.get("event_slug") and r["event_slug"] != evidence[1])):
                    continue
            except (AttributeError, TypeError, ValueError, KeyError):
                continue
            yield wallet, side, ts // 86400
        if len(rows) < _CHUNK:
            return
        after = rows[-1][0]


def discover(trades, markets, cutoff_ms, limit=40, offset=0) -> list[dict]:
    """Caller supplies archive connections (mode=ro). Only SELECT is used.

    Counts are observed fill rows; union event_ids and day_ids across batches.
    Calendar days are UTC Unix-day numbers. Visibility requires a tradable
    pre-match snapshot known by first receipt, not metadata seen at settlement.
    """
    if (type(cutoff_ms) is not int or cutoff_ms < 0 or type(offset) is not int or offset < 0
            or type(limit) is not int or not 1 <= limit <= 100):
        raise ValueError("expected nonnegative cutoff/offset and 1..100 events")
    page = markets.execute("SELECT event_id,group_concat(DISTINCT condition) " + _SETTLED +
                           " GROUP BY event_id ORDER BY event_id LIMIT ? OFFSET ?",
                           (cutoff_ms, limit, offset)).fetchall()
    found = {}
    for event, conditions in page:
        # Archive condition IDs are hex strings, never comma-delimited values.
        for condition in conditions.split(","):
            for token, snapshots, stop in _timelines(markets, event, condition, cutoff_ms):
                for wallet, side, day in _observations(trades, token, snapshots, stop, condition):
                    row = found.setdefault(wallet, {"BUY": 0, "SELL": 0, "events": set(), "days": set()})
                    row[side] += 1
                    row["events"].add(str(event))
                    row["days"].add(day)
    return [dict(wallet=w, events=len(r["events"]), buys=r["BUY"], sells=r["SELL"],
                 active_days=len(r["days"]), event_ids=sorted(r["events"]), day_ids=sorted(r["days"]),
                 cutoff_ms=cutoff_ms, visibility="observed_pregame_fills_only", history_verified=False)
            for w, r in sorted(found.items())]
