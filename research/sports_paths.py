"""Bounded public trade paths. Backfilled labels are usable only after observed_ms."""

from collections import defaultdict
from contextlib import closing
from decimal import Decimal as D
from http.client import HTTPException
import json
import re
import sqlite3
import time
from urllib.parse import urlencode
from urllib.request import Request, urlopen

import markets
import sports
import sports_feed
import sports_profile


API_ERRORS = (OSError, HTTPException, ValueError, TypeError, KeyError, IndexError,
              AttributeError, ArithmeticError)


def _now():
    return time.time_ns() // 1_000_000


def _page(wallet, cursor):
    if cursor is None:
        return sports_feed.fetch(wallet)
    query = urlencode(dict(limit=100, user=wallet, cursor=cursor))
    req = Request("https://data-api.polymarket.com/v2/trades?" + query,
                  headers={"User-Agent": "polyquant/sports", "Cache-Control": "no-cache"})
    with urlopen(req, timeout=10) as response:
        return json.load(response), _now()


def _field(raw, wallet):
    if not isinstance(raw, dict):
        return "row"
    for key, length in (("proxy_wallet", 40), ("condition_id", 64), ("transaction_hash", 64)):
        try:
            value = sports_feed._hex(raw.get(key), length)
        except ValueError:
            return key
        if key == "proxy_wallet" and value != wallet:
            return key
    return "trade_fields"


def _inspect_page(page, wallet, stamp, index, audit):
    # Validate the envelope before isolating rows. No left-padding of short ids.
    data, pg = page["data"], page["pagination"]
    more = pg["has_more"]
    if (type(stamp) is not int or not 0 < stamp <= _now() or not isinstance(data, list)
            or len(data) > 100 or type(more) is not bool or (more and (not data or not pg.get("next_cursor")))):
        raise ValueError("invalid page")
    records = {}
    for offset, raw in enumerate(data):
        try:
            parsed = sports_feed._parse(dict(data=[raw], pagination=dict(has_more=False)), wallet, stamp)
        except API_ERRORS:
            audit["anomaly_count"] += 1
            if len(audit["anomalies"]) < 8:
                item = dict(page=index + 1, index=offset, field=_field(raw, wallet))
                if isinstance(raw, dict):
                    for src, dst in (("transaction_hash", "tx"), ("condition_id", "condition")):
                        val = raw.get(src)
                        if isinstance(val, str) and re.fullmatch(r"0x[0-9a-fA-F]{1,64}", val):
                            item[dst] = val
                audit["anomalies"].append(item)
            continue
        if records.keys() & parsed.keys():
            return None
        records.update(parsed)
    return records


def _history(wallet, pages, since, reasons, audit, normalize=None):
    seen, cursors = set(), set()
    rows = []
    cursor = last = None
    for index in range(pages):
        if index:
            time.sleep(0.5)
        try:
            page, stamp = _page(wallet, cursor)
            if normalize is not None:
                page = dict(page, data=normalize(page["data"]))
            records = _inspect_page(page, wallet, stamp, index, audit)
        except API_ERRORS:
            reasons.add("trade_page_error")
            break
        if records is None or seen.intersection(records):
            reasons.add("pagination_error")
            break
        if page["data"] and not records:
            reasons.add("trade_page_error")
        if last is not None and not page["data"]:
            reasons.add("pagination_error")
            break
        seen.update(records)
        for row in records.values():
            if last is not None and row["ts_ms"] > last:
                reasons.add("pagination_error")
                return rows, False
            last = row["ts_ms"]
            if last >= since:
                rows.append(row)
        if last is not None and last < since:
            return rows, True
        if not page["pagination"]["has_more"]:
            return rows, True
        cursor = page["pagination"]["next_cursor"]
        if not isinstance(cursor, str) or cursor in cursors:
            reasons.add("pagination_error")
            break
        cursors.add(cursor)
    reasons.add("history_truncated")
    return rows, False


def _slug(row):
    slug = row["raw"].get("event_slug")
    return slug if isinstance(slug, str) else ""


def _mapping(m, condition, tokens, slugs, newest, stamp, closed) -> dict:
    if not isinstance(m, dict) or type(stamp) is not int or not newest <= stamp <= _now():
        raise ValueError("invalid market observation")
    parsed = markets.parse(m, condition, tokens, stamp)
    if (m.get("closed") is not closed or not parsed or not parsed[0][4]
            or type(parsed[0][4]) not in (str, int) or not str(parsed[0][4]).strip()
            or {p[1] for p in parsed} != tokens):
        raise ValueError("invalid market identity")
    slug = m["events"][0].get("slug")
    if slugs and slugs != {slug}:
        raise ValueError("event mismatch")
    return dict(event=str(parsed[0][4]), slug=slug, start=sports.kickoff(m),
                segment=sports.segment(m), observed=stamp, payouts={p[1]: p[5] for p in parsed})


def _cached(path, selected, tokens, slugs, latest, reasons):
    meta = {}
    with closing(sqlite3.connect(path, timeout=10)) as db:
        db.execute("""CREATE TABLE IF NOT EXISTS sports_resolved_v1(
            condition TEXT PRIMARY KEY, observed_ms INTEGER NOT NULL, market TEXT NOT NULL)""")
        for c in selected:
            hit = db.execute("SELECT observed_ms,market FROM sports_resolved_v1 WHERE condition=?",
                             (c,)).fetchone()
            if not hit:
                continue
            try:
                record = _mapping(json.loads(hit[1]), c, tokens[c], slugs[c], latest[c], hit[0], True)
                if None in record["payouts"].values() or not record["slug"]:
                    raise ValueError("not a resolved binary market")
                meta[c] = record
            except API_ERRORS:
                # Never accept an inconsistent cached identity, even on successful refetch.
                reasons.add("cache_mismatch")
    return meta


def _compact(m):
    # Keep just the fields needed to independently recheck both outcomes on read.
    record = {key: m.get(key) for key in ("conditionId", "closed", "clobTokenIds", "outcomes",
              "outcomePrices", "resolutionStatus", "umaResolutionStatus", "gameStartTime",
              "slug", "sportsMarketType")}
    event = m["events"][0]
    record["events"] = [dict(id=event["id"], slug=event["slug"])]
    record["tags"] = [dict(slug=t.get("slug")) for t in m.get("tags") or []]
    return json.dumps(record, allow_nan=False, separators=(",", ":"))


def _store(path, entries):
    # Never hold a lock across HTTP calls. Concurrent workers share no connections.
    with closing(sqlite3.connect(path, timeout=10)) as db, db:
        db.executemany("INSERT OR IGNORE INTO sports_resolved_v1 VALUES(?,?,?)", entries)


def _metadata(rows, limit, reasons, cache_path, audit):
    # First occurrence per condition is its most recent trade. Prefer known sports.
    tokens = defaultdict(set)
    slugs = defaultdict(set)
    latest = {}
    sports_first = set()
    for row in rows:
        c = row["condition"]
        tokens[c].add(row["token"])
        if _slug(row):
            slugs[c].add(_slug(row))
        latest[c] = max(latest.get(c, 0), row["ts_ms"])
        if markets.classify(_slug(row), "") == "sports":
            sports_first.add(c)
    selected = sorted(tokens, key=lambda c: c not in sports_first)[:limit]
    meta = {}
    if cache_path is not None:
        try:
            meta = _cached(cache_path, selected, tokens, slugs, latest, reasons)
        except sqlite3.Error:
            reasons.add("cache_error")
            cache_path = None
        audit["cache_hits"] = len(meta)
        selected = [c for c in selected if c not in meta]
    for start in range(0, len(selected), 15):
        remaining = selected[start:start+15]
        for closed in (True, False):
            if not remaining:
                break
            time.sleep(0.5)
            try:
                batch, stamp = markets.fetch(remaining, closed)
                if not isinstance(batch, list):
                    raise ValueError("invalid markets page")
                grouped = defaultdict(list)
                entries = []
                for market in batch:
                    grouped[market["conditionId"].lower()].append(market)
                for c in remaining:
                    if c not in grouped:
                        continue
                    m, = grouped[c]
                    record = _mapping(m, c, tokens[c], slugs[c], latest[c], stamp, closed)
                    meta[c] = record
                    if (cache_path is not None and closed and record["slug"]
                            and None not in record["payouts"].values()):
                        entries.append((c, stamp, _compact(m)))
                if entries:
                    try:
                        _store(cache_path, entries)
                    except sqlite3.Error:
                        reasons.add("cache_error")
                        cache_path = None
                remaining = [c for c in remaining if c not in meta]
            except API_ERRORS:
                reasons.add("market_error")
                break
    return meta, len(tokens)


def _paths(rows, meta, reasons):
    # A missing metadata page must not hide a second leg on the same event.
    aliases = {}
    for r in rows:
        m = meta.get(r["condition"])
        if m and _slug(r):
            if ((m["slug"] and m["slug"] != _slug(r))
                    or aliases.setdefault(_slug(r), m["event"]) != m["event"]):
                reasons.add("inconsistent_path")
    groups = defaultdict(list)
    for r in reversed(rows):
        m = meta.get(r["condition"])
        slug = _slug(r)
        event = m["event"] if m else aliases.get(slug, "unmapped:" + (slug or r["condition"]))
        payout = m["payouts"][r["token"]] if m else None
        groups[event].append(dict(r, event=event, payout=payout,
                                  resolved_ms=m["observed"] if payout is not None else None))
    return groups


def _sample(path, start):
    first = path[0]
    if first["payout"] not in ("0", "1") or sports_profile._event(path, {})["invalid"]:
        return None
    cost = quantity = D(0)
    for r in path:
        if (r["side"] != "BUY" or r["token"] != first["token"]
                or r["ts_ms"] - first["ts_ms"] > sports_profile.SPLIT_MS):
            break
        if r["ts_ms"] >= start:
            return None
        cost += D(r["price"]) * D(r["size"])
        quantity += D(r["size"])
    return dict(event=first["event"], price=str(cost / quantity), payout=first["payout"],
                ts_ms=first["ts_ms"], source_usd=str(cost))


def analyze(wallet, pages=5, max_conditions=60, cache_path=None, *, normalize=None) -> dict:
    """Complete means clean pagination to the end or 90-day boundary, not verified holdings.
    cache_path is an optional SQLite file storing only verified binary resolutions.
    Coverage counts distinct trade conditions with matching binary metadata.
    Never admit a wallet without checking reasons and its separate segment profile.
    """
    wallet = sports_feed._hex(wallet, 40)
    if not (type(pages) is int and 1 <= pages <= 100 and type(max_conditions) is int
            and 1 <= max_conditions <= 600):
        raise ValueError("invalid history request bounds")
    reasons = set()
    audit = dict(cache_hits=0, anomaly_count=0, anomalies=[])
    rows, complete = _history(wallet, pages, _now() - 90 * sports_profile.DAY, reasons, audit, normalize)
    if audit["anomaly_count"]:
        reasons.add("invalid_trade_rows")
        complete = False
    if not rows:
        reasons.add("no_trades")
    meta, count = _metadata(rows, max_conditions, reasons, cache_path, audit)
    coverage = len(meta) / count if count else 0
    if coverage < 0.8:
        reasons.add("low_metadata_coverage")
    groups = _paths(rows, meta, reasons)
    cutoff = _now()
    behavior = sports_profile.profile([r for path in groups.values() for r in path], cutoff)
    reasons.update(r for r in behavior["reasons"] if r.startswith("high_") or r == "inconsistent_path")
    if behavior["resolved_events"] and "low_retention" in behavior["reasons"]:
        reasons.add("high_reduction")
    buckets, samples = defaultdict(list), defaultdict(list)
    reduced = 0
    for path in groups.values():
        first = path[0]
        reduced += not sports_profile._event(path, {})["retained"]
        m = meta.get(first["condition"])
        if (not m or not m["segment"] or not m["start"] or first["side"] != "BUY"
                or first["ts_ms"] >= m["start"] or first["ts_ms"] < cutoff - 90 * sports_profile.DAY):
            continue
        group = m["segment"]
        sample = _sample(path, m["start"])
        if first["payout"] is not None and not sample:
            # Never let the segment ROI include a labelled split that crossed kickoff.
            continue
        buckets[group].extend(path)
        if sample:
            samples[group].append(sample)
    if reduced * 5 > len(groups):
        reasons.add("high_reduction")
    segments = {g: dict(profile=sports_profile.profile(paths, cutoff), samples=samples[g])
                for g, paths in buckets.items()}
    if not segments:
        reasons.add("no_pregame_segment")
    return dict(wallet=wallet, observed_ms=_now(), complete=complete, trade_count=len(rows),
                **audit,
                condition_count=count, mapped_conditions=len(meta), coverage=coverage,
                behavior=behavior, reduced_events=reduced, segments=segments, reasons=sorted(reasons))
