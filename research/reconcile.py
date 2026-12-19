"""Read-only reconciliation of control paper fills against the same captured books."""

import argparse
from collections import Counter
from contextlib import closing
from decimal import Decimal as D
import json
from pathlib import Path
import sqlite3


def index(rows):
    result = {}
    for row in rows:
        if row['id'] in result:
            raise ValueError('duplicate signal id')
        result[row['id']] = row
    return result


def reconcile(report, paper):
    simulated, replayed = index(paper), index(report['trades'])
    counts, details = Counter(), []
    for key in sorted(simulated.keys() | replayed.keys()):
        p, r = simulated.get(key), replayed.get(key)
        if not p or not r:
            counts['unpaired'] += 1
            continue
        if (p['strategy_version'] != report['strategy_version'] or any(p[k] != r[k] for k in
                ('strategy','token','condition','event_id','ts_ms','train_end_ms','category'))):
            counts['identity_mismatch'] += 1
            continue
        if p['status'] != 'closed' or r['status'] != 'filled':
            counts[f"{p['status']}/{r['status']}"] += 1
            continue
        q = D(p['shares'])
        if q != D(report['config']['shares']) or not q.is_finite() or q <= 0:
            counts['quantity_mismatch'] += 1
            continue
        buy, sell = D(p['entry_price']), D(p['exit_price'])
        rb, rs = D(r['entry_vwap']), D(r['exit_vwap'])
        pf, rf = D(p['fee_usd']), D(r['fee_usd'])
        if not all(v.is_finite() and 0 < v < 1 for v in (buy,sell,rb,rs)):
            raise ValueError('invalid fill price')
        if (not all(v.is_finite() and v >= 0 for v in (pf,rf))
                or pf != q*D(p['fee_per_share'])
                or rf != (rb+rs)*q*D(report['config']['fee_bps'])/10000
                or any(D(row['gross_usd']) != gross or D(row['net_usd']) != gross-fee
                       for row,gross,fee in ((p,(sell-buy)*q,pf),(r,(rs-rb)*q,rf)))):
            counts['accounting_mismatch'] += 1
            continue
        entry_lag = p['entry_ms']-r['entry_ms']
        exit_lag = p['exit_ms']-r['exit_ms']
        if (buy,sell) != (rb,rs):
            reason = 'price_difference'
        elif entry_lag or exit_lag:
            reason = 'time_difference'
        else:
            reason = 'fee_only' if pf != rf else 'identical'
        counts[reason] += 1
        details.append(dict(id=key, reason=reason, entry_lag_ms=entry_lag, exit_lag_ms=exit_lag,
                            entry_effect_usd=(rb-buy)*q, exit_effect_usd=(sell-rs)*q,
                            fee_effect_usd=rf-pf, net_difference_usd=D(p['net_usd'])-D(r['net_usd'])))
    return dict(counts=dict(counts), paired=len(details), differences=details)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('directory', type=Path)
    folder = parser.parse_args().directory
    report = json.loads((folder/'replay.json').read_text())
    with closing(sqlite3.connect((folder/'paper.sqlite').resolve().as_uri()+'?mode=ro', uri=True)) as db:
        paper = (json.loads(row[0]) for row in db.execute('SELECT body FROM paper'))
        print(json.dumps(reconcile(report, paper), default=str))


if __name__ == '__main__':
    main()
