"""Archive bounded, per-wallet CLOSED position snapshots; never rank partial pages."""

import argparse
from contextlib import closing
from hashlib import sha256
import json
from pathlib import Path
import re
import sqlite3
import sys
import time
from urllib.parse import urlencode
from urllib.request import Request, urlopen


def fetch(params):
    url = 'https://data-api.polymarket.com/v2/positions?' + urlencode(params)
    with urlopen(Request(url, headers={'User-Agent': 'polyquant/0.4'}), timeout=20) as response:
        return json.load(response, parse_float=str)


def snapshot(wallet, pages, get=fetch):
    params = dict(user=wallet, status='CLOSED', limit=500)
    cursors, seen, rows = set(), set(), []
    for i in range(pages):
        if i and get is fetch:
            time.sleep(0.5)
        page = get(params)
        if not isinstance(page['data'], list):
            raise ValueError('invalid position list')
        for row in page['data']:
            if row['proxy_wallet'].lower() != wallet or row['status'] != 'CLOSED':
                raise ValueError('incorrect wallet/status')
            key = (row['condition_id'], row['token_id'])
            if key in seen:
                raise ValueError('repeated position; cannot prove pagination integrity')
            seen.add(key)
            rows.append(row)
        pg = page['pagination']
        if pg['has_more'] is False:
            return rows, True
        cursor = pg.get('next_cursor')
        if pg['has_more'] is not True or not cursor or cursor in cursors or not page['data']:
            raise ValueError('invalid pagination')
        cursors.add(cursor)
        params['cursor'] = cursor
    return rows, False


def discover(source, archive, limit, cutoff):
    """Sample never-scanned active addresses in a stable, non-profit-ranked order."""
    known = {r[0] for r in archive.execute('SELECT DISTINCT lower(wallet) FROM snapshots')}
    eligible = source.execute('''SELECT lower(wallet) FROM trades
        WHERE first_seen_ms <= ? AND ts <= ? GROUP BY lower(wallet) HAVING count(*) >= 10''',
                              (cutoff, cutoff // 1000))
    return sorted((w for w, in eligible if w not in known),
                  key=lambda w: sha256(w.encode()).digest())[:limit]


def main():
    p = argparse.ArgumentParser(description=__doc__)
    selection = p.add_mutually_exclusive_group()
    selection.add_argument('--wallet', action='append')
    selection.add_argument('--discover', action='store_true', help='sample previously unseen active wallets')
    p.add_argument('--limit', type=int, default=10)
    p.add_argument('--pages', type=int, default=3)
    p.add_argument('--db', type=Path, default=Path('data/positions.sqlite'))
    args = p.parse_args()
    if min(args.limit, args.pages) < 1:
        p.error('positive limits required')
    wallets = args.wallet
    if not wallets and not args.discover:
        with closing(sqlite3.connect('file:data/trades.sqlite?mode=ro', uri=True)) as source:
            wallets = [r[0] for r in source.execute('''SELECT lower(wallet) FROM trades
                GROUP BY lower(wallet) HAVING count(*)>=10 ORDER BY count(DISTINCT token) DESC,1 LIMIT ?''', (args.limit,))]
    args.db.parent.mkdir(parents=True, exist_ok=True)
    errors = 0
    with closing(sqlite3.connect(args.db)) as db:
        db.execute('''CREATE TABLE IF NOT EXISTS snapshots(wallet TEXT, observed_ms INTEGER,
            complete INTEGER, positions TEXT, PRIMARY KEY(wallet,observed_ms))''')
        if args.discover:
            cutoff = time.time_ns() // 1_000_000
            with closing(sqlite3.connect('file:data/trades.sqlite?mode=ro', uri=True)) as source:
                wallets = discover(source, db, args.limit, cutoff)
            print(f'discovery_cutoff_ms={cutoff} wallets={len(wallets)}', file=sys.stderr)
        for i, wallet in enumerate(wallets):
            wallet = wallet.lower()
            if not re.fullmatch('0x[0-9a-f]{40}', wallet):
                p.error('invalid wallet address')
            if i:
                time.sleep(0.5)
            try:
                rows, complete = snapshot(wallet, args.pages)
            except (OSError, ValueError, KeyError, TypeError) as exc:
                print(f'{wallet}: {exc}', file=sys.stderr)
                errors += 1
                continue
            with db:
                db.execute('INSERT INTO snapshots VALUES(?,?,?,?)',
                           (wallet, time.time_ns() // 1_000_000, complete, json.dumps(rows)))
            print(f'{wallet}: closed={len(rows)} complete={complete}', flush=True)
    if errors:
        raise SystemExit(f'{errors} failed snapshots')


if __name__ == '__main__':
    main()
