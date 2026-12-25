"""V5 public trades: bounded anchor recovery, monotonic source watermarks.

Single writer. Finish all network calls before writing; caller commits the
feed and its observation log together. No order submission or live credentials.
"""

import json
import time
from urllib.parse import urlencode
from urllib.request import Request, urlopen

import sports_feed


PAGE_CAP = 3
MAX_AGE_MS = 60_000


def init(db):
    db.execute("""CREATE TABLE IF NOT EXISTS v5f_heads(
        wallet TEXT PRIMARY KEY, enrolled_ms INTEGER NOT NULL, decision_ms INTEGER NOT NULL,
        anchor TEXT, head_ms INTEGER, watermark_ms INTEGER NOT NULL, gaps INTEGER NOT NULL)""")
    db.execute("""CREATE TABLE IF NOT EXISTS v5f_seen(
        wallet TEXT NOT NULL, trade_key TEXT NOT NULL, seen_ms INTEGER NOT NULL,
        disposition TEXT NOT NULL, PRIMARY KEY(wallet,trade_key))""")


def fetch(wallet, cursor=None) -> dict:
    params = {"limit": "100", "user": sports_feed._hex(wallet, 40)}
    if cursor is not None:
        if not isinstance(cursor, str) or not cursor.strip():
            raise ValueError("invalid cursor")
        params["cursor"] = cursor
    req = Request("https://data-api.polymarket.com/v2/trades?" + urlencode(params),
                  headers={"User-Agent": "polyquant/v5-feed", "Cache-Control": "no-cache"})
    start = time.time_ns() // 1_000_000
    with urlopen(req, timeout=10) as response:
        payload = response.read()
        seen = time.time_ns() // 1_000_000
        age = (response.headers.get("Age") or "").strip()
    return dict(page=json.loads(payload), request_ms=start, seen_ms=seen,
                age_s=int(age) if age.isascii() and age.isdecimal() and len(age) <= 10 else None)


def _validate(response, wallet, earliest):
    request, seen = response["request_ms"], response["seen_ms"]
    if (type(request) is not int or type(seen) is not int or not earliest <= request <= seen):
        raise ValueError("clock rollback or overlapping polls")
    age = response.get("age_s")
    if age is not None and (type(age) is not int or age < 0):
        raise ValueError("invalid cache age")
    page = response["page"]
    records = sports_feed._parse(page, wallet, seen)
    pg = page["pagination"]
    cursor = pg.get("next_cursor") if pg["has_more"] else None
    if pg["has_more"] and (not isinstance(cursor, str) or not cursor.strip()):
        raise ValueError("invalid cursor")
    return records, cursor


def poll(db, wallet, enrolled_ms, response=None) -> dict:
    """Only fresh, previously unseen first-page fills may become observations.

    A replayed older page cannot displace the last known head. Extra pages
    only establish continuity; the decision timestamp includes their latency.
    Rows are oldest first. prior and late are evidence, never trade signals.
    """
    wallet = sports_feed._hex(wallet, 40)
    if type(enrolled_ms) is not int or enrolled_ms < 0:
        raise ValueError("invalid enrollment")
    prev = db.execute("""SELECT enrolled_ms,decision_ms,anchor,head_ms,watermark_ms,gaps
                         FROM v5f_heads WHERE wallet=?""", (wallet,)).fetchone()
    if prev and prev[0] > enrolled_ms:
        raise ValueError("enrollment moved backwards")
    if response is None:
        if db.in_transaction:
            raise ValueError("finish pending writes before fetching")
        response = fetch(wallet)
    first, cursor = _validate(response, wallet, max(enrolled_ms, prev[1] if prev else 0))
    decision = response["seen_ms"]
    baseline = not prev or prev[0] != enrolled_ms
    anchor, head, watermark, gaps = (None, None, enrolled_ms, 0) if baseline else prev[2:]
    top = next(iter(first), None)
    top_ms = first[top]["ts_ms"] if top is not None else None
    stale = head is not None and (top_ms is None or top_ms < head)
    all_rows = first.copy()
    cursors = set()
    # For a previously empty stream only reaching the end proves completeness.
    if not baseline and not stale:
        while cursor and anchor not in all_rows and len(cursors) < PAGE_CAP - 1:
            if db.in_transaction:
                raise ValueError("finish pending writes before cursor recovery")
            if cursor in cursors:
                raise ValueError("cursor loop")
            cursors.add(cursor)
            extra = fetch(wallet, cursor)
            page, cursor = _validate(extra, wallet, decision)
            decision = extra["seen_ms"]
            if (not page or cursor in cursors or all_rows.keys() & page.keys()
                    or next(iter(page.values()))["ts_ms"] > next(reversed(all_rows.values()))["ts_ms"]):
                raise ValueError("inconsistent pagination")
            all_rows.update(page)
    linked = anchor in all_rows if anchor is not None else cursor is None
    if baseline:
        state = "baseline"
    elif stale or (top_ms == head and not linked):
        state = "stale_page"
    elif not linked:
        state = "gap"
    else:
        state = "recovered" if cursors else "continuous"

    collected = {"rows": [], "prior": [], "late": []}
    backfilled = 0
    for key, row in reversed(all_rows.items()):
        ts = row["ts_ms"]
        if key not in first or state in ("baseline", "gap"):
            channel = "prior"
        elif state == "stale_page" or ts <= enrolled_ms or ts < watermark:
            channel = "late"
        elif decision - ts > MAX_AGE_MS:
            channel = "prior"
        else:
            channel = "rows"
        inserted = db.execute("""INSERT INTO v5f_seen VALUES(?,?,?,?) ON CONFLICT DO NOTHING""",
                              (wallet, key, row["seen_ms"], channel))
        if inserted.rowcount:
            backfilled += int(key not in first)
            collected[channel].append(dict(row, seen_ms=decision) if channel == "rows" else row)
    if state != "stale_page":
        anchor, head = top, top_ms
        watermark = max(watermark, head if head is not None else decision)
    gap = state == "gap"
    db.execute("""INSERT INTO v5f_heads VALUES(?,?,?,?,?,?,?) ON CONFLICT(wallet) DO UPDATE SET
                  enrolled_ms=excluded.enrolled_ms, decision_ms=excluded.decision_ms,
                  anchor=excluded.anchor, head_ms=excluded.head_ms,
                  watermark_ms=excluded.watermark_ms, gaps=excluded.gaps""",
               (wallet, enrolled_ms, decision, anchor, head, watermark, gaps + int(gap)))
    return dict(**collected, request_ms=response["request_ms"], seen_ms=response["seen_ms"],
                age_s=response.get("age_s"), decision_ms=decision, state=state, baseline=baseline,
                gap=gap, pages=1 + len(cursors), backfilled=backfilled, head_ms=top_ms,
                watermark_ms=watermark, count=len(response["page"]["data"]))

