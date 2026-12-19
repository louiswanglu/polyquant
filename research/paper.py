"""One forward-only paper trading tick, or export the current SQLite snapshot."""

import argparse
from contextlib import closing
from decimal import Decimal as D
from http.client import HTTPException
import json
from pathlib import Path
import sqlite3
import time
from urllib.request import Request, urlopen

if __package__:
    from .markout import vwap
else:
    from markout import vwap


def now_ms():
    return time.time_ns() // 1_000_000


def fetch(token):
    req = Request('https://clob.polymarket.com/book?token_id=' + token,
                  headers={'User-Agent': 'polyquant-paper/0.7'})
    with urlopen(req, timeout=8) as response:
        return json.load(response, parse_float=D)


def signals(lines):
    for i, line in enumerate(lines, 1):
        if not line.strip():
            continue
        s = json.loads(line)
        if (not isinstance(s, dict) or type(s.get('ts_ms')) is not int or s['ts_ms'] < 0
                or any(not isinstance(s.get(k), str) or not s[k].strip()
                       for k in ('id', 'token', 'condition', 'category'))):
            raise ValueError(f'invalid signal identifiers or time at line {i}')
        yield s


def fill(row, selling, get_book, clock):
    start = clock()
    if not selling and not 0 <= start - row['ts_ms'] <= row['max_signal_age_ms']:
        raise ValueError('future or stale signal')
    book = get_book(row['token'])
    received = clock()
    if received < start or (not selling and received - row['ts_ms'] > row['max_signal_age_ms']):
        raise ValueError('clock reversal or signal expired during request')
    if book['asset_id'] != row['token'] or book['market'] != row['condition']:
        raise ValueError('wrong token or condition')
    stamp = int(str(book['timestamp']))
    earliest = row['due_ms'] if selling else row['ts_ms']
    if stamp < earliest or not 0 <= received - stamp <= row['max_book_age_ms']:
        raise ValueError('premature, future or stale snapshot')
    asks, bids = book['asks'], book['bids']
    if not isinstance(asks, list) or not isinstance(bids, list) or not asks or not bids:
        raise ValueError('missing book side')
    ask = min(D(x['price']) for x in asks)
    bid = max(D(x['price']) for x in bids)
    if not 0 < bid < ask < 1:
        raise ValueError('invalid or crossed book')
    price = vwap(bids if selling else asks, D(row['shares']), sell=selling)
    leg = 'exit' if selling else 'entry'
    row.update({leg + '_ms': received, leg + '_book_ms': stamp, leg + '_price': str(price),
                leg + '_spread': str(ask-bid), 'reason': None})
    if selling:
        gross = (price - D(row['entry_price'])) * D(row['shares'])
        fee = D(row['fee_per_share']) * D(row['shares'])
        row.update(status='closed', gross_usd=str(gross), fee_usd=str(fee),
                   net_usd=str(gross-fee), due_ms=None)
    else:
        row.update(status='open', due_ms=received + row['hold_seconds'] * 1000)


def attempt(row, selling, get_book, clock):
    try:
        if row['side'] != 'BUY' or not row['token'].isascii() or not row['token'].isdigit():
            raise ValueError('expected BUY and numeric token')
        fill(row, selling, get_book, clock)
    except (OSError, HTTPException, ValueError, TypeError, KeyError, ArithmeticError) as exc:
        row.update(reason=f'{type(exc).__name__}: {exc}', failed_ms=clock())
        if selling:
            row['exit_failures'] += 1
        else:
            row['status'] = 'rejected'


def tick(db, lines, *, fee_per_share, shares=D(10), hold_seconds=300,
         max_signal_age_ms=30000, max_book_age_ms=5000, get_book=fetch, clock=now_ms):
    if (not shares.is_finite() or shares <= 0 or not fee_per_share.is_finite()
            or fee_per_share < 0 or min(hold_seconds, max_signal_age_ms, max_book_age_ms) <= 0):
        raise ValueError('invalid shares, fees or timing')
    db.execute('CREATE TABLE IF NOT EXISTS paper(id TEXT PRIMARY KEY, due INTEGER, body TEXT NOT NULL)')
    db.execute('CREATE INDEX IF NOT EXISTS paper_due ON paper(due)')
    due = db.execute('SELECT body FROM paper WHERE due<=? ORDER BY due,id', (clock(),)).fetchall()
    for (body,) in due:
        row = json.loads(body)
        attempt(row, True, get_book, clock)
        with db:
            db.execute('UPDATE paper SET body=?,due=? WHERE id=? AND body=?',
                       (json.dumps(row), row['due_ms'], row['id'], body))

    for s in signals(lines):
        if db.execute('SELECT 1 FROM paper WHERE id=?', (s['id'],)).fetchone():
            continue
        row = {k: s[k] for k in ('id', 'ts_ms', 'token', 'condition', 'category')}
        row.update({k: s.get(k) for k in ('strategy', 'strategy_version', 'event_id', 'train_end_ms')})
        row.update(side=s.get('side', 'BUY'), shares=str(shares), fee_per_share=str(fee_per_share),
                   hold_seconds=hold_seconds, max_signal_age_ms=max_signal_age_ms,
                   max_book_age_ms=max_book_age_ms, entry_ms=None, exit_ms=None, due_ms=None,
                   entry_price=None, exit_price=None, gross_usd=None, fee_usd=None,
                   net_usd=None, exit_failures=0)
        attempt(row, False, get_book, clock)
        with db:
            db.execute('INSERT INTO paper VALUES(?,?,?) ON CONFLICT(id) DO NOTHING',
                       (row['id'], row['due_ms'], json.dumps(row)))


def export(db):
    for (body,) in db.execute('SELECT body FROM paper ORDER BY rowid'):
        yield body


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(required=True, dest='mode')
    run = commands.add_parser('tick')
    run.add_argument('signals', type=Path)
    run.add_argument('--shares', type=D, default=D(10))
    run.add_argument('--fee-per-share', type=D, required=True, help='round-trip USD per share')
    run.add_argument('--hold-seconds', type=int, default=300)
    run.add_argument('--max-signal-age-ms', type=int, default=30000)
    run.add_argument('--max-book-age-ms', type=int, default=5000)
    for cmd in (run, commands.add_parser('export')):
        cmd.add_argument('--db', type=Path, default=Path('data/paper.sqlite'))
    args = parser.parse_args()
    if args.mode == 'export':
        with closing(sqlite3.connect(args.db.resolve().as_uri() + '?mode=ro', uri=True)) as db:
            for line in export(db):
                print(line)
    else:
        args.db.parent.mkdir(parents=True, exist_ok=True)
        with args.signals.open(encoding='utf-8') as lines, closing(sqlite3.connect(args.db)) as db:
            tick(db, lines, shares=args.shares, fee_per_share=args.fee_per_share,
                 hold_seconds=args.hold_seconds, max_signal_age_ms=args.max_signal_age_ms,
                 max_book_age_ms=args.max_book_age_ms)


if __name__ == '__main__':
    main()
