"""Cache observed Gamma market metadata for token pairs in the local trade archive."""

import argparse
from contextlib import closing
import json
from pathlib import Path
import re
import sqlite3
import time
from urllib.parse import urlencode
from urllib.request import Request, urlopen


TAGS = {
    'weather': {'weather', 'temperature', 'daily-temperature'},
    'sports': {'sports', 'nba', 'soccer', 'football', 'tennis', 'esports'},
    'politics': {'politics', 'elections', 'us-politics', 'world-elections'},
    'crypto': {'crypto', 'crypto-prices', 'bitcoin', 'ethereum'},
    'economy': {'economy', 'economics', 'fed', 'finance'},
}


def classify(slug: str, title: str) -> str:
    """Conservative fallback when authoritative event tags are unavailable."""
    slug = (slug or '').lower()
    text = (slug.replace('-', ' ') + ' ' + (title or '')).lower()
    if re.search(r'\b(weather|temperature|snowfall|rainfall)\b', text):
        return 'weather'
    if re.match(r'^(nba|wnba|nfl|nhl|mlb|epl|ucl|atp|wta|itf|ncaab|ncaaf|lol|cs2|dota2|ufc|fifa|lal|bknbl)-', slug):
        return 'sports'
    if re.search(r'\b(elections?|presidential|senate|governor|parliament)\b', text):
        return 'politics'
    if re.search(r'\b(btc|eth|bitcoin|ethereum|solana|xrp|dogecoin|crypto)\b', text) or slug.startswith('sol-updown-'):
        return 'crypto'
    if re.search(r'\b(fomc|inflation|cpi|gdp|federal reserve)\b', text):
        return 'economy'
    return 'unknown'


def array(value):
    if isinstance(value, str):
        value = json.loads(value)
    return value if isinstance(value, list) else []


def parse(market, condition, tokens, observed_ms):
    if (market.get('conditionId') or '').lower() != condition:
        return []
    ids = array(market.get('clobTokenIds'))
    outcomes = array(market.get('outcomes'))
    if (len(ids) != 2 or len(outcomes) != 2 or ids[0] == ids[1]
            or not all(isinstance(x, str) and x.strip() for x in outcomes)
            or outcomes[0] == outcomes[1]
            or not all(isinstance(x, str) and x.isdecimal() for x in ids)):
        return []
    prices = array(market.get('outcomePrices'))
    statuses = [market[k] for k in ('resolutionStatus', 'umaResolutionStatus') if market.get(k)]
    settled = (market.get('closed') is True and statuses and set(statuses) == {'resolved'}
               and prices in (['0', '1'], ['1', '0']))
    events = market.get('events') or []
    event_id = events[0].get('id') if len(events) == 1 else None
    tags = {str(t.get('slug')).lower() for t in market.get('tags') or []}
    category = next((k for k, values in TAGS.items() if values & tags), None)
    category = category or classify(market.get('slug'), market.get('question'))
    raw = json.dumps(market, separators=(',', ':'))
    return [(condition, token, observed_ms, category, event_id,
             prices[i] if settled else None, outcomes[i], raw)
            for i, token in enumerate(ids) if token in tokens]


def init(db):
    db.execute('''CREATE TABLE IF NOT EXISTS markets(
        condition TEXT NOT NULL, token TEXT NOT NULL, observed_ms INTEGER NOT NULL,
        category TEXT NOT NULL, event_id TEXT, payout TEXT CHECK(payout IN ('0','1')),
        outcome TEXT NOT NULL, raw TEXT NOT NULL,
        PRIMARY KEY(condition,token,observed_ms))''')
    db.execute('PRAGMA journal_mode=WAL')


def visible(db, condition, token, as_of_ms):
    return db.execute('''SELECT category,event_id,payout,observed_ms FROM markets
        WHERE condition=? AND token=? AND observed_ms<=?
        ORDER BY observed_ms DESC LIMIT 1''', (condition.lower(), token, as_of_ms)).fetchone()


def pending(db, now, ttl_ms, limit):
    # Select conditions, not individual tokens, so both sides can be validated together.
    result = {}
    for condition, token in db.execute('''
        WITH pairs AS (
          SELECT lower(json_extract(raw,'$.condition_id')) AS c,token,count(*) AS n
          FROM archive.trades WHERE first_seen_ms<=? AND ts<=? GROUP BY 1,2
        ), todo AS (
          SELECT c FROM pairs p WHERE c IS NOT NULL AND NOT EXISTS (
            SELECT 1 FROM markets m WHERE m.condition=p.c AND m.token=p.token
              AND m.observed_ms>? AND m.observed_ms<=?)
          GROUP BY c ORDER BY sum(n) DESC,c LIMIT ?
        ) SELECT c,token FROM pairs JOIN todo USING(c)''',
            (now, now // 1000, now - ttl_ms, now, limit)):
        result.setdefault(condition, set()).add(token)
    return result


def fetch(conditions, closed):
    query = urlencode(dict(condition_ids=list(conditions), limit=len(conditions),
                           closed=str(closed).lower(), include_tag='true'), doseq=True)
    req = Request('https://gamma-api.polymarket.com/markets?' + query,
                  headers={'User-Agent': 'polyquant/0.4'})
    with urlopen(req, timeout=15) as response:
        payload = response.read()
        observed = time.time_ns() // 1_000_000
    return json.loads(payload), observed


def collect(db, pairs, request=fetch):
    found = set()
    for closed in (False, True):
        remaining = set(pairs) - found
        if not remaining:
            break
        markets, observed = request(sorted(remaining), closed)
        with db:
            for market in markets:
                c = (market.get('conditionId') or '').lower()
                if c not in remaining or market.get('closed') is not closed:
                    continue
                rows = parse(market, c, pairs[c], observed)
                db.executemany('''INSERT INTO markets
                    (condition,token,observed_ms,category,event_id,payout,outcome,raw)
                    VALUES(?,?,?,?,?,?,?,?) ON CONFLICT DO NOTHING''', rows)
                if rows:
                    found.add(c)
    return len(found)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--limit', type=int, default=20, help='maximum conditions to query')
    parser.add_argument('--ttl', type=int, default=3600, help='cache freshness in seconds')
    args = parser.parse_args()
    if args.limit < 1 or args.ttl < 0:
        parser.error('limit must be positive and ttl nonnegative')
    archive = Path('data/trades.sqlite').resolve().as_uri() + '?mode=ro'
    with closing(sqlite3.connect('file:data/markets.sqlite', uri=True, timeout=30)) as db:
        db.execute('ATTACH DATABASE ? AS archive', (archive,))
        init(db)
        pairs = pending(db, time.time_ns() // 1_000_000, args.ttl * 1000, args.limit)
        keys = list(pairs)
        found = 0
        for i in range(0, len(keys), 20):
            if i:
                time.sleep(0.5)
            found += collect(db, {c: pairs[c] for c in keys[i:i+20]})
        print(f'conditions_requested={len(keys)} matched={found} missing={len(keys)-found}')


if __name__ == '__main__':
    main()
