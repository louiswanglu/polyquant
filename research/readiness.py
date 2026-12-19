"""Review a single prospective ledger, without granting execution permission."""

import argparse
from contextlib import closing
import json
from pathlib import Path
import sqlite3

from event_risk import summarize
from fee_audit import audit
from reconcile import reconcile
from run import evidence


def review(report, paper, price):
    paired = evidence(report, paper)
    checks = reconcile(report, paper)
    risk = summarize(paper, price)
    reasons = set(paired['reasons'])
    if set(checks['counts']) - {'fee_only', 'identical', 'time_difference'}:
        reasons.add('fill_discrepancy')
    if checks['paired'] != paired['paired_fills']:
        reasons.add('pair_count_mismatch')
    for key in ('estimated_net_usd', 'stress_net_usd'):
        if risk[key] is None:
            reasons.add('missing_market_fee_evidence')
        elif risk[key] <= 0:
            reasons.add('nonpositive_'+key)
    if report.get('strategy') != 'consensus':
        reasons.add('control_only')
    return dict(ready_for_review=not reasons, live_enabled=False, reasons=sorted(reasons),
                paired_events=paired['paired_events'], paired_days=paired['paired_utc_days'],
                reconciliation=checks['counts'], risk=risk)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('directories', type=Path, nargs='+')
    args = p.parse_args()
    with closing(sqlite3.connect('file:data/markets.sqlite?mode=ro', uri=True)) as db:
        for folder in args.directories:
            manifest = json.loads((folder/'experiment.json').read_text())
            report = json.loads((folder/'replay.json').read_text())
            if report['strategy'] != manifest['config']['strategy']:
                raise ValueError('strategy mismatch')
            with closing(sqlite3.connect((folder/'paper.sqlite').resolve().as_uri()+'?mode=ro', uri=True)) as ledger:
                rows = [json.loads(r[0]) for r in ledger.execute('SELECT body FROM paper')]
            result = review(report, rows, lambda r: audit(db, r))
            print(json.dumps(dict(trial=folder.name, **result), default=str))


if __name__ == '__main__':
    main()
