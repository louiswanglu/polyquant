"""Observe short-duration markets before a wallet trade arrives, without backdating."""

import argparse
from contextlib import closing
import json
import re
import sqlite3
import time
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from markets import array, init, parse


def slugs(now):
    return {f'{asset}-updown-{minutes}m-{(now//span+i)*span}'
            for asset in ('btc','eth') for minutes in (5,15)
            for span in [minutes*60] for i in range(3)}


def fetch(wanted):
    query = urlencode(dict(slug=sorted(wanted), limit=len(wanted), closed='false'), doseq=True)
    req = Request('https://gamma-api.polymarket.com/markets?'+query,
                  headers={'User-Agent': 'polyquant/1.0'})
    with urlopen(req, timeout=12) as response:
        raw = response.read()
        seen = time.time_ns() // 1_000_000
    return json.loads(raw), seen


def prefetch(db, now, request=fetch):
    wanted = slugs(now)
    markets, seen = request(wanted)
    accepted = {}
    for market in markets:
        slug = market.get('slug')
        c = (market.get('conditionId') or '').lower()
        if (slug not in wanted or market.get('closed') is not False
                or not re.fullmatch('0x[0-9a-f]{64}', c)):
            continue
        rows = parse(market, c, array(market.get('clobTokenIds')), seen)
        if len(rows) != 2 or not rows[0][4] or rows[0][3] != 'crypto':
            continue
        if slug in accepted:
            raise ValueError('duplicate slug')
        accepted[slug] = rows
    if not accepted:
        raise ValueError('no usable upcoming markets')
    with db:
        for rows in accepted.values():
            db.executemany('''INSERT INTO markets(condition,token,observed_ms,category,event_id,payout,outcome,raw)
               SELECT ?,?,?,?,?,?,?,? WHERE NOT EXISTS (SELECT 1 FROM markets WHERE condition=? AND token=?
                  AND (payout IS NOT NULL OR (event_id IS NOT NULL AND category='crypto')))''',
                           [(*r, r[0], r[1]) for r in rows])
    return dict(requested=len(wanted), matched=len(accepted), observed_ms=seen)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--follow-observer', action='store_true')
    args = p.parse_args()
    from observe import ROOT, disk_ok, lock
    ROOT.mkdir(parents=True, exist_ok=True)
    with (ROOT/'prefetch.lock').open('a') as stream, closing(sqlite3.connect('data/markets.sqlite', timeout=10)) as db:
        lock(stream)
        init(db)
        while True:
            now = int(time.time())
            if args.follow_observer:
                status = json.loads((ROOT/'status.json').read_text())
                if (status['status'] != 'running' or now >= status['deadline'] or
                        now-status['heartbeat'] > 90 or (ROOT/'STOP').exists() or not disk_ok(ROOT.parent)):
                    return
            try:
                print(json.dumps(prefetch(db, now)), flush=True)
            except (OSError, ValueError, sqlite3.OperationalError) as exc:
                if not args.follow_observer:
                    raise
                print(f'prefetch failed: {exc}', flush=True)
            if not args.follow_observer:
                return
            time.sleep(120)


if __name__ == '__main__':
    main()
