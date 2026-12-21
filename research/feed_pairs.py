"""Compare same-outcome paper fills during the common forward observation interval."""

import argparse
from collections import Counter, defaultdict
from contextlib import closing
from decimal import Decimal as D
import json
from pathlib import Path
import sqlite3

from fee_audit import audit


COMPATIBLE = ('scores_sha256', 'clusters_sha256', 'shares', 'hold_seconds', 'fee_bps', 'paper_fee')


def compatible(api, chain):
    return all(api[k] == chain[k] for k in COMPATIBLE)


def compare(api, chain, start, end, price):
    groups = defaultdict(lambda: [[], []])
    counts, pairs = Counter(), []
    for i, rows in enumerate((api, chain)):
        for row in rows:
            if start < row['ts_ms'] <= end:
                groups[row['event_id'],row['condition'],row['token']][i].append(row)
    for (event,condition,token), (left,right) in sorted(groups.items()):
        if len(left)>1 or len(right)>1:
            counts['ambiguous'] += 1
        elif not left or not right:
            counts['api_only' if left else 'chain_only'] += 1
        else:
            a,b = left[0],right[0]
            if any(r['status']!='closed' or r.get('exit_ms') is None or r['exit_ms']>end for r in (a,b)):
                counts['incomplete'] += 1
                continue
            if (D(a['shares']) != D(b['shares']) or a['hold_seconds']!=b['hold_seconds']
                    or a.get('fee_per_share') != b.get('fee_per_share')):
                counts['different_terms'] += 1
                continue
            x,y = price(a),price(b)
            if any(r.get('estimated_net_usd') is None or r.get('stress_net_usd') is None for r in (x,y)):
                counts['unknown_cost'] += 1
                continue
            counts['matched'] += 1
            pairs.append(dict(event_id=event,condition=condition,token=token,
                              chain_lead_ms=a['ts_ms']-b['ts_ms'],
                              chain_minus_api_usd=y['estimated_net_usd']-x['estimated_net_usd'],
                              stress_difference_usd=y['stress_net_usd']-x['stress_net_usd']))
    return dict(start_ms=start,end_ms=end,counts=dict(counts),pairs=pairs,
                events=len({p['event_id'] for p in pairs}),
                chain_minus_api_usd=sum(p['chain_minus_api_usd'] for p in pairs) if pairs else None)


def load(folder, strategy):
    config=json.loads((folder/'experiment.json').read_text())['config']
    status=json.loads((folder/'status.json').read_text())
    if config['strategy']!=strategy or status['strategy']!=strategy:
        raise ValueError('wrong trial')
    with closing(sqlite3.connect((folder/'paper.sqlite').resolve().as_uri()+'?mode=ro',uri=True)) as db:
        rows=[json.loads(r[0]) for r in db.execute('SELECT body FROM paper')]
    return config,status,rows


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('api',type=Path)
    p.add_argument('chain',type=Path)
    args=p.parse_args()
    a,x,left=load(args.api,'consensus')
    b,y,right=load(args.chain,'polygon_consensus')
    if not compatible(a,b):
        p.error('incompatible cohorts')
    start=max(x['enrolled_ms'],y['enrolled_ms'])
    end=min(x['heartbeat_ms'],y['heartbeat_ms'])
    if end<=start:
        p.error('no overlapping observation period')
    with closing(sqlite3.connect('file:data/markets.sqlite?mode=ro',uri=True)) as db:
        db.execute('BEGIN')
        print(json.dumps(compare(left,right,start,end,lambda row:audit(db,row)),default=str))


if __name__=='__main__':
    main()
