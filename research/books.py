"""Append fresh public CLOB responses for selected Polymarket assets."""

import argparse
from contextlib import closing
import json
import math
from pathlib import Path
import sqlite3
import sys
import time
from urllib.request import Request, urlopen


def asset(token, condition):
    if not (isinstance(token, str) and token.isascii() and token.isdecimal()
            and isinstance(condition, str) and condition.strip()):
        raise ValueError('expected decimal token string and nonempty condition')
    return token, condition.lower()


def signals(lines, limit):
    latest = {}
    for line in lines:
        if not line.strip():
            continue
        row = json.loads(line)
        token, condition = asset(row['token'], row['condition'])
        ts = row['ts_ms']
        if type(ts) is not int or ts < 0:
            raise ValueError('expected ts_ms as nonnegative integer')
        prior, known = latest.get(token, (-1, condition))
        if known != condition:
            raise ValueError('conflicting conditions for one token')
        latest[token] = (max(ts, prior), condition)
    ordered = sorted(latest, key=lambda t: (-latest[t][0], t))
    return [(t, latest[t][1]) for t in ordered[:limit]]


def active(db, limit, exclude_updown):
    rows = db.execute('''
        WITH recent AS (
            SELECT token, raw, ts FROM trades ORDER BY ts DESC, rowid DESC LIMIT 5000
        )
        SELECT token, lower(json_extract(raw,'$.condition_id')) AS market FROM recent
        WHERE NOT ? OR coalesce(json_extract(raw,'$.slug'),'') NOT LIKE '%-updown-%'
        GROUP BY token, market ORDER BY count(*) DESC, max(ts) DESC, token LIMIT ?
    ''', (exclude_updown, limit))
    return [asset(t, c) for t, c in rows]


def now_ms():
    return time.time_ns() // 1_000_000


def fetch(token, condition):
    request = Request('https://clob.polymarket.com/book?token_id=' + token,
                      headers={'User-Agent': 'polyquant/0.3', 'Cache-Control': 'no-cache'})
    start = now_ms()
    with urlopen(request, timeout=12) as response:
        raw = response.read()
        received = now_ms()
    book = json.loads(raw)
    if not isinstance(book, dict) or asset(book['asset_id'], book['market']) != (token, condition):
        raise ValueError('book identity mismatch')
    if not all(isinstance(book[k], list) for k in ('asks', 'bids')):
        raise ValueError('invalid book sides')
    if not str(book['timestamp']).isdecimal() or received < start:
        raise ValueError('invalid timestamp')
    return dict(token=token, condition=condition, request_ms=start,
                received_ms=received, payload=book)


def collect(assets, rounds, interval, out):
    written = 0
    for i in range(rounds):
        for j, (token, condition) in enumerate(assets):
            if i or j:
                time.sleep(interval)
            try:
                line = json.dumps(fetch(token, condition), allow_nan=False)
            except (OSError, ValueError, KeyError, TypeError) as exc:
                print(f'token={token} skipped: {exc}', file=sys.stderr)
                continue
            print(line, file=out, flush=True)
            written += 1
    return written


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group()
    source.add_argument('--signals', type=Path)
    source.add_argument('--db', type=Path, default=Path('data/trades.sqlite'))
    parser.add_argument('--exclude-updown', action='store_true')
    parser.add_argument('--limit', type=int, default=5)
    parser.add_argument('--rounds', type=int, default=1)
    parser.add_argument('--interval', type=float, default=1, help='seconds between requests')
    parser.add_argument('--output', type=Path, default=Path('data/books.jsonl'))
    args = parser.parse_args()
    if not 1 <= args.limit <= 50 or not 1 <= args.rounds <= 100:
        parser.error('limit must be 1..50 and rounds 1..100')
    if not math.isfinite(args.interval) or not 0.5 <= args.interval <= 3600:
        parser.error('interval must be 0.5..3600 seconds')
    if args.signals and args.exclude_updown:
        parser.error('--exclude-updown requires the database source')
    if args.output.resolve() in (args.db.resolve(), args.signals and args.signals.resolve()):
        parser.error('output must not overwrite input')
    try:
        if args.signals:
            with args.signals.open(encoding='utf-8') as stream:
                assets = signals(stream, args.limit)
        else:
            with closing(sqlite3.connect(args.db.resolve().as_uri()+'?mode=ro', uri=True)) as db:
                assets = active(db, args.limit, args.exclude_updown)
    except (OSError, ValueError, KeyError, TypeError, sqlite3.Error) as exc:
        parser.error(str(exc))
    if not assets:
        parser.error('no assets selected')
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open('a', encoding='utf-8') as out:
        written = collect(assets, args.rounds, args.interval, out)
    print(f'attempts={len(assets)*args.rounds} written={written} output={args.output}', file=sys.stderr)
    return 0 if written else 1


if __name__ == '__main__':
    sys.exit(main())
