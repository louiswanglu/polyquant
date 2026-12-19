"""Descriptive closed-position evidence, never a portfolio PnL or trading permission."""

import argparse
from collections import defaultdict
from contextlib import closing
from decimal import Decimal as D
import json
import sqlite3
import time

from markets import classify


def score(wallet, observed, complete, rows):
    groups = defaultdict(lambda: defaultdict(D))
    excluded = 0
    for r in rows:
        event = r.get('event_id')
        pnl = D(str(r['realized_pnl']))
        if (not event or not pnl.is_finite() or r['status'] != 'CLOSED'
                or D(str(r['unrealized_pnl'])) != 0 or D(str(r['total_pnl'])) != pnl
                or not 0 < r['last_event_at'] <= observed // 1000):
            excluded += 1
            continue
        category = classify(r.get('event_slug') or r.get('slug') or '',
                            r.get('event_title') or r.get('title') or '')
        groups[category][str(event)] += pnl
    for category, events in sorted(groups.items()):
        profits = sorted(events.values(), reverse=True)
        n = len(profits)
        wins = sum(x > 0 for x in profits)
        # Descriptive only: shrink small samples toward 50%, not a probability edge.
        eligible = bool(complete and not excluded and category != 'unknown'
                        and n >= 30 and sum(profits[3:]) > 0)
        yield dict(wallet=wallet, train_end_ms=observed, category=category, events=n,
                   complete=bool(complete), excluded=excluded, eligible=eligible,
                   closed_realized_usd=str(sum(profits)) if complete and not excluded else None,
                   score=round(100*(wins+5)/(n+10), 3) if eligible else None,
                   train_events=sorted(events) if eligible else [])


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--as-of-ms', type=int, default=time.time_ns() // 1_000_000)
    args = p.parse_args()
    with closing(sqlite3.connect('file:data/positions.sqlite?mode=ro', uri=True)) as db:
        for wallet, observed, complete, raw in db.execute('''SELECT wallet, observed_ms, complete, positions
              FROM snapshots JOIN (SELECT wallet,max(observed_ms) observed_ms FROM snapshots
              WHERE observed_ms<=? GROUP BY wallet) USING(wallet,observed_ms) ORDER BY wallet''', (args.as_of_ms,)):
            for item in score(wallet, observed, complete, json.loads(raw)):
                print(json.dumps(item))


if __name__ == '__main__':
    main()
