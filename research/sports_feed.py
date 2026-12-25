"""One latest-page public wallet observation. Caller owns the SQLite transaction."""

from decimal import Decimal
import json
import re
import time
from urllib.parse import urlencode
from urllib.request import Request, urlopen


def init(db):
    db.execute("""CREATE TABLE IF NOT EXISTS feed_heads(
        wallet TEXT PRIMARY KEY, enrolled_ms INTEGER NOT NULL, seen_ms INTEGER NOT NULL,
        anchor TEXT, watermark_ms INTEGER NOT NULL, gaps INTEGER NOT NULL)""")
    db.execute("""CREATE TABLE IF NOT EXISTS feed_seen(
        wallet TEXT NOT NULL, trade_key TEXT NOT NULL, first_seen_ms INTEGER NOT NULL,
        PRIMARY KEY(wallet,trade_key))""")
    db.execute("""CREATE TABLE IF NOT EXISTS feed_late(
        wallet TEXT NOT NULL, trade_key TEXT NOT NULL, enrolled_ms INTEGER NOT NULL,
        watermark_ms INTEGER NOT NULL, reason TEXT NOT NULL, body TEXT NOT NULL,
        PRIMARY KEY(wallet,trade_key))""")


def fetch(wallet):
    query = urlencode(dict(limit=100, user=wallet))
    request = Request("https://data-api.polymarket.com/v2/trades?" + query,
                      headers={"User-Agent": "polyquant/sports", "Cache-Control": "no-cache"})
    with urlopen(request, timeout=10) as response:
        payload = response.read()
        seen_ms = time.time_ns() // 1_000_000
    return json.loads(payload), seen_ms


def _hex(value, length):
    if not isinstance(value, str) or not re.fullmatch(r"0x[0-9a-fA-F]{%d}" % length, value):
        raise ValueError("invalid feed identity")
    return value.lower()


def _parse(page, wallet, seen_ms):
    if not isinstance(page, dict) or not isinstance(page.get("pagination"), dict):
        raise ValueError("invalid trades page")
    data, pg = page.get("data"), page["pagination"]
    more = pg.get("has_more")
    if (not isinstance(data, list) or len(data) > 100 or type(more) is not bool
            or (more and (not data or not pg.get("next_cursor")))):
        raise ValueError("invalid trades pagination")
    last = seen_ms
    records = {}
    for raw in data:
        if not isinstance(raw, dict) or _hex(raw.get("proxy_wallet"), 40) != wallet:
            raise ValueError("wallet filter mismatch")
        ts = raw.get("timestamp")
        if type(ts) is not int or not 0 < ts * 1000 <= last:
            raise ValueError("future or unordered trade timestamp")
        last = ts * 1000
        condition = _hex(raw.get("condition_id"), 64)
        tx = _hex(raw.get("transaction_hash"), 64)
        token, side = raw.get("token_id"), raw.get("side")
        if (not isinstance(token, str) or not re.fullmatch(r"[0-9]+", token)
                or side not in ("BUY", "SELL")):
            raise ValueError("invalid asset or side")
        if any(type(raw.get(k)) not in (int, float) for k in ("price", "size")):
            raise ValueError("expected numeric price and size")
        price, size = Decimal(str(raw["price"])), Decimal(str(raw["size"]))
        if not (price.is_finite() and size.is_finite() and 0 < price <= 1 and size > 0):
            raise ValueError("invalid price or size")
        key = json.dumps([tx, condition, token, side, str(price.normalize()), str(size.normalize()), ts])
        records[key] = dict(wallet=wallet, condition=condition, token=token, side=side,
                            ts_ms=last, seen_ms=seen_ms, tx=tx, price=str(price), size=str(size), raw=raw)
    return records


def poll(db, wallet, enrolled_ms, response=None):
    """Only emit fresh observations from a contiguous page after enrollment.

    Baseline/gap pages (prior) and newly discovered older trades (late) are
    history only. Only rows are signal candidates. Treat each wallet as a
    single-writer stream. Roll back on downstream failure.
    """
    wallet = _hex(wallet, 40)
    if type(enrolled_ms) is not int or enrolled_ms < 0:
        raise ValueError("invalid enrollment time")
    page, seen = response if response is not None else fetch(wallet)
    if type(seen) is not int or seen < enrolled_ms:
        raise ValueError("observation precedes enrollment")
    records = _parse(page, wallet, seen)
    prev = db.execute("""SELECT enrolled_ms,seen_ms,anchor,watermark_ms,gaps
                         FROM feed_heads WHERE wallet=?""", (wallet,)).fetchone()
    if prev and (seen < prev[1] or enrolled_ms < prev[0]):
        raise ValueError("feed clock or enrollment moved backwards")
    baseline = not prev or prev[0] != enrolled_ms
    watermark = enrolled_ms if baseline else prev[3]
    # An empty baseline has no trade anchor: only a complete next page is safe.
    gap = not baseline and (prev[2] not in records if prev[2] else page["pagination"]["has_more"])
    anchor = next(iter(records), None)
    rows, late = [], []
    for key, row in records.items():
        added = db.execute("""INSERT INTO feed_seen(wallet,trade_key,first_seen_ms)
                              VALUES(?,?,?) ON CONFLICT DO NOTHING""", (wallet, key, seen))
        if not added.rowcount or baseline or gap:
            continue
        if row["ts_ms"] > enrolled_ms and row["ts_ms"] >= watermark:
            rows.append(row)
            continue
        reason = "at_or_before_enrollment" if row["ts_ms"] <= enrolled_ms else "behind_watermark"
        db.execute("""INSERT INTO feed_late(wallet,trade_key,enrolled_ms,watermark_ms,reason,body)
                      VALUES(?,?,?,?,?,?)""",
                   (wallet, key, enrolled_ms, watermark, reason, json.dumps(row)))
        late.append(row)
    if anchor:
        watermark = max(watermark, records[anchor]["ts_ms"])
    else:
        watermark = max(watermark, seen)
    gaps = (0 if baseline else prev[4]) + int(gap)
    db.execute("""INSERT INTO feed_heads VALUES(?,?,?,?,?,?) ON CONFLICT(wallet) DO UPDATE SET
                  enrolled_ms=excluded.enrolled_ms, seen_ms=excluded.seen_ms, anchor=excluded.anchor,
                  watermark_ms=excluded.watermark_ms, gaps=excluded.gaps""",
               (wallet, enrolled_ms, seen, anchor, watermark, gaps))
    prior = list(reversed(records.values())) if baseline or gap else []
    return dict(rows=rows[::-1], prior=prior, late=late[::-1], gap=gap, baseline=baseline,
                seen_ms=seen, count=len(page["data"]))
