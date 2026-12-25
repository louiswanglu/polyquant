"""Discovery only: a public fill is a lead for research, never an order or label."""
from collections import Counter, defaultdict
import json
from urllib.request import Request, urlopen

import markets
import sports
import sports_feed
from books import now_ms
from v4_identity import _identity

DAY = 86400000
PREFIX = set("cs2 dota2 epl lal ucl ita bun fl1 uel mls por efl ere egy1 idn1 pt2 enl clf uae1 grc mar1 tha1 mex1 arg1 bra1".split())
BAD = (TypeError, AttributeError, KeyError, IndexError, ValueError, ArithmeticError)


def public_page():
    request = Request("https://data-api.polymarket.com/v2/trades?limit=1000",
                      headers={"User-Agent":"polyquant/pregame-research", "Cache-Control":"no-cache"})
    with urlopen(request, timeout=8) as reply:
        rows = json.load(reply)["data"]
    if not isinstance(rows, list) or not 0 < len(rows) <= 1000:
        raise ValueError("invalid public trade page")
    return rows, now_ms()


def recent():
    return candidates(*public_page())


def candidates(rows, seen, lookup=markets.fetch):
    if not isinstance(rows, list) or not 0 < len(rows) <= 1000:
        raise ValueError("invalid discovery page")
    # Slugs only narrow the lookup budget. Confirm all identities against open metadata.
    grouped = defaultdict(list)
    counts = Counter(rows=len(rows))
    for raw in rows:
        try:
            slug = raw["event_slug"].lower()
            if slug.split("-")[0] not in PREFIX or raw["side"] != "BUY":
                continue
            wallet = sports_feed._hex(raw["proxy_wallet"], 40)
            if wallet[-1] in "0123":
                continue  # never research the fixed control partition
            page = {"data":[raw], "pagination":{"has_more":False}}
            row, = sports_feed._parse(page, wallet, seen).values()
            if seen - row["ts_ms"] <= 120000:
                grouped[row["condition"]].append((wallet,row["token"],slug))
        except BAD:
            counts["invalid"] += 1
    wanted = list(grouped)[:15]
    counts["requested"] = len(wanted)
    if not wanted:
        return seen, set(), counts
    data, confirmed = lookup(wanted, False)
    if not isinstance(data,list) or not 0 <= confirmed - seen <= 20000:
        raise ValueError("unusable market page")
    by_id = defaultdict(list)
    token_count = Counter()
    for item in data:
        identity = _identity(item)
        by_id[identity["conditionId"]].append(item)
        token_count.update(identity["clobTokenIds"])
    accepted = set()
    for cid in wanted:
        try:
            market, = by_id[cid]
            event, = market["events"]
            tokens = _identity(market)["clobTokenIds"]
            if any(token_count[t] != 1 for t in tokens) or not event.get("id"):
                raise ValueError("ambiguous identity")
            start = sports.kickoff(market)
            if (not sports.segment(market) or not start or start <= confirmed + 60000
                    or market.get("active") is not True or market.get("closed") is not False
                    or market.get("acceptingOrders") is not True
                    or any(x.get(k) is True for x in (market,event) for k in ("live","ended"))):
                counts["out_of_scope"] += 1
                continue
            for w, token, slug in grouped[cid]:
                if token in tokens and slug == event["slug"].lower():
                    key = slug.removesuffix("-more-markets")
                    if key:
                        accepted.add((w,key))
        except BAD:
            counts["unverified"] += 1
    return confirmed, accepted, counts


def init(db):
    db.executescript("""
        CREATE TABLE IF NOT EXISTS discovery_seen(wallet TEXT,event TEXT,stamp INTEGER,PRIMARY KEY(wallet,event));
        CREATE INDEX IF NOT EXISTS candidate_expiry ON discovery_seen(stamp);
        CREATE TABLE IF NOT EXISTS discovery_queue(wallet TEXT PRIMARY KEY, stamp INTEGER);
        CREATE TABLE IF NOT EXISTS discovery_runs(stamp INTEGER PRIMARY KEY,rows INTEGER,requested INTEGER,unverified INTEGER,added INTEGER);
    """)


def record(db, batch, now):
    stamp, hits, counts = batch
    if not 0 <= now-stamp <= 300000:
        raise ValueError("expired candidate batch")
    with db:
        db.execute("DELETE FROM discovery_seen WHERE stamp<?", (now-7*DAY,))
        db.execute("DELETE FROM discovery_runs WHERE stamp<?", (now-DAY,))
        before = db.total_changes
        db.executemany("INSERT OR IGNORE INTO discovery_seen VALUES(?,?,?)",
                       [(w,e,stamp) for w,e in hits if w[-1] not in "0123"])
        added = db.total_changes-before
        db.execute("INSERT OR IGNORE INTO discovery_runs VALUES(?,?,?,?,?)",
                   (stamp,counts["rows"],counts["requested"],counts["unverified"],added))
        # No edits to existing wallets, retry timings, models, selection caps or risk rules.
        remaining = 12 - db.execute("SELECT count(*) FROM discovery_queue WHERE stamp>?",
                                     (now-3600000,)).fetchone()[0]
        if remaining > 0:
            picks = db.execute("""SELECT d.wallet FROM discovery_seen d LEFT JOIN lane l USING(wallet)
                WHERE l.wallet IS NULL AND d.stamp BETWEEN ? AND ? GROUP BY d.wallet
                HAVING count(*)>=2 ORDER BY count(*) DESC, max(d.stamp) DESC,d.wallet LIMIT ?""",
                (now-7*DAY,now,remaining)).fetchall()
            for w, in picks:
                db.execute("INSERT INTO lane(wallet,priority,origin) VALUES(?,90,'pregame')",(w,))
                db.execute("INSERT INTO discovery_queue VALUES(?,?)",(w,now))


def stats(db, now):
    stamp, pages, rows, requested, missing, added = db.execute("""SELECT max(stamp),count(*),
        coalesce(sum(rows),0),coalesce(sum(requested),0),coalesce(sum(unverified),0),coalesce(sum(added),0)
        FROM discovery_runs WHERE stamp BETWEEN ? AND ?""", (now-DAY,now)).fetchone()
    queued, studied, passed = db.execute("""SELECT count(*),count(l.last_ms),count(l.models)
        FROM discovery_queue q JOIN lane l USING(wallet)""").fetchone()
    return dict(last_ms=stamp,pages=pages,rows=rows,requested=requested,missing=missing,
                added=added,queued=queued,studied=studied,passed=passed)
