"""Retire failed paper exits only on verified terminal outcomes, never as fills."""

import argparse
from collections import defaultdict
from contextlib import closing
from decimal import Decimal as D
import json
from pathlib import Path
import sqlite3
import time

from markets import fetch, parse


def retire(db, now, request=fetch):
    pending = db.execute('SELECT id, body FROM paper WHERE due<=? ORDER BY due, id',
                         (now-60000,)).fetchall()
    results = []
    grouped = defaultdict(list)
    for key, body in pending:
        row = json.loads(body)
        if row['status'] != 'open' or not row['exit_failures'] or row['exit_ms'] is not None:
            continue
        grouped[row['condition']].append((key, body, row))
    for c, rows in sorted(grouped.items()):
        markets, seen = request([c], True)
        if len(markets) != 1:
            continue
        for key, body, row in rows:
            if seen < row['due_ms']:
                continue
            matches = parse(markets[0], c, {row['token']}, seen)
            if len(matches) != 1:
                continue
            _, _, _, _, event, payout, _, raw = matches[0]
            if payout not in ('0','1') or not event or str(event) != row['event_id']:
                continue
            gross = (D(payout)-D(row['entry_price']))*D(row['shares'])
            row.update(status='settled_unfilled', settlement_observed_ms=seen,
                       payout=payout, settlement_gross_usd=str(gross))
            with db:
                db.execute('''CREATE TABLE IF NOT EXISTS settlement_evidence(
                    id TEXT PRIMARY KEY, observed_ms INTEGER, original TEXT, market TEXT)''')
                changed = db.execute('''UPDATE paper SET body=?,due=NULL
                    WHERE id=? AND body=? AND due=?''',
                    (json.dumps(row),key,body,row['due_ms'])).rowcount
                if changed:
                    db.execute('INSERT INTO settlement_evidence VALUES(?,?,?,?)',
                               (key,seen,body,raw))
                    results.append(dict(id=row['id'], payout=payout, gross_usd=str(gross)))
    return results


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('ledger', type=Path, nargs='+')
    p.add_argument('--follow-observer', action='store_true')
    args = p.parse_args()
    while True:
        if args.follow_observer:
            root = Path('data/observation')
            status = json.loads((root/'status.json').read_text())
            if (status['status'] != 'running' or status['live_enabled'] is not False
                    or time.time() >= status['deadline'] or time.time()-status['heartbeat'] > 90
                    or (root/'STOP').exists()):
                return
        for path in args.ledger:
            with closing(sqlite3.connect(path.resolve().as_uri()+'?mode=rw', uri=True)) as db:
                results = retire(db,time.time_ns()//1_000_000)
                if results or not args.follow_observer:
                    print(json.dumps(dict(ledger=str(path), retired=results)),flush=True)
        if not args.follow_observer:
            return
        time.sleep(60)


if __name__ == '__main__':
    main()
