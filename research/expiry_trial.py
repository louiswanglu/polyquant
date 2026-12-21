"""Prospective paired skip-policy comparison on the existing single-wallet ledger."""

import argparse
from collections import Counter
from contextlib import closing
from decimal import Decimal
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
import time

from event_risk import summarize
from expiry import bucket
from fee_audit import audit


def protocol(folder):
    manifest = json.loads((folder/'experiment.json').read_text())
    if manifest['config']['strategy'] != 'single':
        raise ValueError('requires the single-wallet control ledger')
    modules = ['expiry_trial', 'expiry', 'event_risk', 'fee_audit']
    return dict(experiment=manifest['experiment_id'], enrollment=manifest['enrolled_ms'],
                keep='over_120s', modules={m:sha256(Path(__file__).with_name(m+'.py').read_bytes()).hexdigest()
                                          for m in modules})


def compare(rows, start, classify, price):
    baseline, kept = [], []
    buckets = Counter()
    for row in rows:
        if row['ts_ms'] <= start:
            continue
        if row['strategy'] != 'single':
            raise ValueError('unexpected strategy')
        baseline.append(row)
        label = classify(row)
        buckets[label] += 1
        if label == 'over_120s':
            kept.append(row)
    original, filtered = (summarize(group,price) for group in (baseline, kept))
    complete = bool(baseline) and all(r['status']=='closed' for r in baseline)
    effects = {}
    for field in ('estimated_net_usd','stress_net_usd'):
        observed = original[field]
        # A skipped trade contributes zero, so an empty kept group has a zero
        # policy return; no baseline observations still must not be read as zero.
        policy = filtered[field] if kept else Decimal(0)
        effects[field] = policy-observed if complete and observed is not None and policy is not None else None
    return dict(start_ms=start, signals=len(baseline), kept=len(kept), buckets=dict(buckets),
                baseline=original, filtered=filtered, filtered_minus_baseline=effects,
                live_enabled=False)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('directory', type=Path)
    parser.add_argument('--enroll', action='store_true')
    args = parser.parse_args()
    folder = args.directory
    path = folder/'expiry-120-protocol.json'
    spec = protocol(folder)
    if args.enroll:
        with path.open('x') as stream:
            json.dump(dict(protocol=spec,start_ms=time.time_ns()//1_000_000), stream, indent=2)
    frozen = json.loads(path.read_text())
    if frozen['protocol'] != spec:
        raise ValueError('protocol or experiment changed')
    with closing(sqlite3.connect((folder/'paper.sqlite').resolve().as_uri()+'?mode=ro',uri=True)) as ledger, \
            closing(sqlite3.connect('file:data/markets.sqlite?mode=ro',uri=True)) as markets:
        markets.execute('BEGIN')
        rows = (json.loads(x[0]) for x in ledger.execute('SELECT body FROM paper'))
        result = compare(rows,frozen['start_ms'],lambda r:bucket(markets,r),lambda r:audit(markets,r))
        print(json.dumps(result,default=str))


if __name__ == '__main__':
    main()
