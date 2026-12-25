"""V4-only reconciliation of shortened condition IDs against Gamma identity data.

This is identity evidence for research, never a replacement for a historical
quote or a resolution label. The caller must retain the original trade page
and respect observed_ms. Failed checks leave the raw row for upstream veto.
"""

from contextlib import closing
from http.client import HTTPException
import json
import re
import sqlite3
import time
from urllib.parse import urlencode
from urllib.request import Request, urlopen


BATCH = 15
CACHE_MS = 86_400_000


def _now():
    return time.time_ns() // 1_000_000


def _hex(value, digits):
    return isinstance(value, str) and re.fullmatch(r"0x[0-9a-fA-F]{%s}" % digits, value) is not None


def _token(value):
    return isinstance(value, str) and re.fullmatch(r"[1-9][0-9]{0,77}", value) is not None and int(value) < 2**256


def _lookup(tokens):
    # Require both sides of the open/closed search. Never consume partial results.
    result = []
    for closed in (True, False):
        time.sleep(0.5)
        query = urlencode(dict(clob_token_ids=tokens, limit=len(tokens)+1,
                               closed=str(closed).lower()), doseq=True)
        req = Request("https://gamma-api.polymarket.com/markets?" + query,
                      headers={"User-Agent": "polyquant/v4-identity"})
        with urlopen(req, timeout=12) as response:
            page = json.load(response)
        if not isinstance(page, list) or len(page) > len(tokens) or any(
                not isinstance(m, dict) or m.get("closed") is not closed for m in page):
            raise ValueError("unexpected or truncated Gamma page")
        result.extend(page)
    return result


def _pair(value):
    if isinstance(value, str):
        value = json.loads(value)
    if (not isinstance(value, list) or len(value) != 2 or value[0] == value[1]
            or not all(isinstance(x, str) and x and x == x.strip() for x in value)):
        raise ValueError("incomplete binary market")
    return value


def _identity(m):
    if not isinstance(m, dict) or not _hex(m.get("conditionId"), "64"):
        raise ValueError("noncanonical condition")
    tokens, outcomes = _pair(m.get("clobTokenIds")), _pair(m.get("outcomes"))
    events = m.get("events")
    if (not all(_token(t) for t in tokens) or not isinstance(events, list)
            or len(events) != 1 or not isinstance(events[0], dict)):
        raise ValueError("incomplete token or event identity")
    slug = events[0].get("slug")
    if not isinstance(slug, str) or not slug or slug.strip() != slug:
        raise ValueError("missing event slug")
    # Exclude all mutable prices and settlement fields from the cache.
    return dict(conditionId=m["conditionId"].lower(), clobTokenIds=tokens, outcomes=outcomes,
                events=[dict(slug=slug)])


def _cache(path, tokens, updates=()):
    with closing(sqlite3.connect(path, timeout=5)) as db, db:
        db.execute("""CREATE TABLE IF NOT EXISTS v4_identity_v1(
            token TEXT PRIMARY KEY, observed_ms INTEGER NOT NULL, body TEXT NOT NULL)""")
        db.executemany("""INSERT INTO v4_identity_v1 VALUES(?,?,?) ON CONFLICT(token)
            DO UPDATE SET observed_ms=excluded.observed_ms,body=excluded.body
            WHERE observed_ms < excluded.observed_ms""", updates)
        hits = {}
        for token in tokens:
            row = db.execute("SELECT observed_ms,body FROM v4_identity_v1 WHERE token=?", (token,)).fetchone()
            if row and type(row[0]) is int and 0 <= _now() - row[0] < CACHE_MS:
                market = _identity(json.loads(row[1]))
                if token not in market["clobTokenIds"]:
                    raise ValueError("cache identity mismatch")
                hits[token] = (market, row[0], "cache")
        return hits


def _verify(row, market):
    token, idx = row["token_id"], row.get("outcome_index")
    if int(row["condition_id"], 16) != int(market["conditionId"], 16):
        return "condition_mismatch"
    if row.get("event_slug") != market["events"][0]["slug"]:
        return "event_mismatch"
    if type(idx) is not int or idx not in (0, 1) or market["clobTokenIds"][idx] != token:
        return "index_mismatch"
    if row.get("outcome") != market["outcomes"][idx]:
        return "outcome_mismatch"
    return "verified"


def repair(rows, lookup=None, cache_path=None):
    """Return (same-order rows, audit); only reason=verified changes a copied row.

    Injected lookup(tokens) returns one complete list of raw Gamma markets per
    batch. Optional cache_path is a SQLite filename, not a shared connection.
    """
    result, audit, pending = list(rows), [], {}
    for i, row in enumerate(result):
        if not isinstance(row, dict) or _hex(row.get("condition_id"), "64"):
            continue
        original, token = row.get("condition_id"), row.get("token_id")
        item: dict = dict(index=i, original=original, canonical=None, token=token,
                    tx=row.get("transaction_hash"), observed_ms=None, source=None, reason="malformed_id")
        audit.append(item)
        if not _hex(original, "1,63"):
            continue
        if not _token(token):
            item["reason"] = "invalid_token"
            continue
        # A market lookup cannot supply missing trade-side identity evidence.
        invalid = [key for key in ("event_slug", "outcome")
                   if not isinstance(row.get(key), str) or not row[key] or row[key].strip() != row[key]]
        if type(row.get("outcome_index")) is not int or row["outcome_index"] not in (0, 1):
            invalid.append("outcome_index")
        if invalid:
            item.update(reason="invalid_" + invalid[0], invalid_fields=invalid)
            continue
        pending.setdefault(token, []).append(item)
    if not pending:
        return result, audit

    try:
        found = _cache(cache_path, pending) if cache_path is not None else {}
    except (sqlite3.Error, ValueError, TypeError):
        found = {}  # Reverify from Gamma; never trust an unreadable cache.
    missing = [t for t in pending if t not in found]
    failure = {}
    for start in range(0, len(missing), BATCH):
        batch = missing[start:start+BATCH]
        try:
            page = (lookup or _lookup)(batch)
            stamp = _now()
            if not isinstance(page, list):
                raise ValueError("incomplete response")
            matches = {t: [] for t in batch}
            for raw in page:
                m = _identity(raw)
                overlap = matches.keys() & set(m["clobTokenIds"])
                if not overlap:
                    raise ValueError("lookup returned unrelated market")
                for token in overlap:
                    matches[token].append(m)
        except (OSError, HTTPException, ValueError, KeyError, IndexError, TypeError, RuntimeError):
            failure.update(dict.fromkeys(batch, "lookup_error"))
            continue
        for token, candidates in matches.items():
            if len(candidates) != 1:
                failure[token] = "ambiguous" if candidates else "not_found"
            else:
                found[token] = (candidates[0], stamp, "lookup" if lookup else "gamma")

    # A contradictory sibling-token response must not validate a cached hit
    # or another batch. One condition has exactly one ordered pair.
    signatures = {}
    conflicts = set()
    for market, _, _ in found.values():
        signature = json.dumps(market, sort_keys=True)
        for key in [market["conditionId"], *market["clobTokenIds"]]:
            if signatures.setdefault(key, signature) != signature:
                conflicts.add(key)
    updates = []
    for token, items in pending.items():
        if token in failure:
            for item in items:
                item["reason"] = failure[token]
            continue
        market, stamp, source = found[token]
        if conflicts.intersection([market["conditionId"], *market["clobTokenIds"]]):
            for item in items:
                item["reason"] = "conflicting_identity"
            continue
        for item in items:
            i = item["index"]
            reason = _verify(result[i], market)
            item.update(reason=reason, observed_ms=stamp, source=source)
            if reason == "verified":
                item["canonical"] = market["conditionId"]
                result[i] = dict(result[i], condition_id=market["conditionId"])
        if source != "cache" and any(item["reason"] == "verified" for item in items):
            updates.append((token, stamp, json.dumps(market)))
    if updates and cache_path is not None:
        try:
            _cache(cache_path, (), updates)
        except sqlite3.Error:
            pass  # Cache is optional; evidence remains in the returned audit.
    return result, audit
