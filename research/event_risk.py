"""Read-only, per-ledger event concentration and realized drawdown diagnostics."""

import argparse
from collections import Counter, defaultdict
from contextlib import closing
from decimal import Decimal as D
import json
from pathlib import Path
import sqlite3

from fee_audit import audit


def summarize(rows, price):
    statuses = Counter()
    events, exits = defaultdict(D), defaultdict(D)
    assets = defaultdict(set)
    missing = 0
    estimated = stress = D(0)
    settlement_gross = D(0)
    for row in rows:
        statuses[row['status']] += 1
        if row['status'] == 'settled_unfilled':
            settlement_gross += D(row['settlement_gross_usd'])
        if row['status'] != 'closed':
            continue
        event = row['event_id']
        net = D(row['net_usd'])
        if not event or not net.is_finite():
            raise ValueError('invalid event or net amount')
        events[event] += net
        exits[row['exit_ms']] += net
        assets[event, row['condition']].add(row['token'])
        costs = price(row)
        if costs['estimated_net_usd'] is None:
            missing += 1
        else:
            estimated += costs['estimated_net_usd']
            stress += costs['stress_net_usd']
    equity = peak = drawdown = D(0)
    for timestamp in sorted(exits):
        equity += exits[timestamp]
        peak = max(peak, equity)
        drawdown = max(drawdown, peak-equity)
    losses = {k:-v for k,v in events.items() if v < 0}
    worst = max(losses, key=losses.get) if losses else None
    complete = bool(events) and not missing
    return dict(statuses=dict(statuses), closed_events=len(events),
                settlement_gross_usd=settlement_gross if statuses['settled_unfilled'] else None,
                multi_outcome_events=len({e for (e,_),v in assets.items() if len(v)>1}),
                paper_net_usd=equity if events else None,
                realized_drawdown_usd=drawdown if events else None,
                worst_event=worst, worst_event_net_usd=events.get(worst),
                largest_loss_fraction=losses[worst]/sum(losses.values()) if losses else None,
                missing_fee_rows=missing, estimated_net_usd=estimated if complete else None,
                stress_net_usd=stress if complete else None)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('ledgers', type=Path, nargs='+')
    args = parser.parse_args()
    with closing(sqlite3.connect('file:data/markets.sqlite?mode=ro', uri=True)) as markets:
        markets.execute('BEGIN')
        for path in args.ledgers:
            with closing(sqlite3.connect(path.resolve().as_uri()+'?mode=ro', uri=True)) as db:
                rows = (json.loads(r[0]) for r in db.execute('SELECT body FROM paper ORDER BY rowid'))
                result = summarize(rows, lambda r: audit(markets,r))
                print(json.dumps(dict(ledger=str(path), **result), default=str))


if __name__ == '__main__':
    main()
