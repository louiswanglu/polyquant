"""Compare candidate fills actually observed by both local feeds, not publication times."""

import argparse
from collections import Counter
from decimal import Decimal
import json
from pathlib import Path
import sqlite3
from statistics import median
from contextlib import closing


def latency(db, scores):
    cutoffs = {}
    for row in scores:
        if row['eligible']:
            w = row['wallet'].lower()
            cutoffs[w] = min(cutoffs.get(w, row['train_end_ms']), row['train_end_ms'])
    counts, deltas, chain_age, api_age = Counter(), [], [], []
    for w, cutoff in cutoffs.items():
        pairs = db.execute('''WITH candidates AS (
            SELECT m.tx,m.token,m.side,m.ts,m.size,m.price,max(m.seen_ms,b.seen_ms) observed
            FROM matches m JOIN verified_blocks b ON b.height=m.height AND b.hash=m.block_hash
            WHERE m.wallet=? AND m.ts*1000>?
        ) SELECT c.*,t.ts,t.size,t.price,t.first_seen_ms,
            count(*) OVER (PARTITION BY c.tx,c.token,c.side) n,
            row_number() OVER (PARTITION BY c.tx,c.token,c.side) rn
            FROM candidates c LEFT JOIN archive.trades t ON t.tx=c.tx AND t.wallet=?
            AND t.token=c.token AND t.side=c.side''', (w,cutoff,w))
        for _,_,_,ts,size,price,seen,ats,aq,ap,first,n,rn in pairs:
            if rn != 1:
                continue
            if n != 1:
                counts['ambiguous'] += 1
            elif first is None:
                counts['api_not_observed'] += 1
            elif ts != ats or Decimal(size) != Decimal(aq) or abs(Decimal(price)-Decimal(ap)) > Decimal('1e-10'):
                counts['mismatch'] += 1
            elif min(first,seen) < ts*1000:
                counts['clock_conflict'] += 1
            else:
                deltas.append(first-seen)
                chain_age.append(seen-ts*1000)
                api_age.append(first-ts*1000)
                counts['chain_first' if first>seen else 'api_first' if first<seen else 'tie'] += 1
    return dict(candidate_wallets=len(cutoffs), unique_keys=sum(counts.values()),
                outcomes=dict(counts), matched=len(deltas),
                median_api_minus_chain_ms=median(deltas) if deltas else None,
                median_chain_age_ms=median(chain_age) if chain_age else None,
                median_api_age_ms=median(api_age) if api_age else None,
                chain_within_60s=sum(t<=60000 for t in chain_age),
                api_within_60s=sum(t<=60000 for t in api_age))


if __name__ == '__main__':
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--scores',type=Path,default=Path('data/observation/scores.jsonl'))
    scores = [json.loads(line) for line in p.parse_args().scores.read_text().splitlines() if line.strip()]
    with closing(sqlite3.connect('file:data/polygon.sqlite?mode=ro',uri=True)) as db:
        db.execute("ATTACH DATABASE 'file:data/trades.sqlite?mode=ro' AS archive")
        db.execute('BEGIN')
        print(json.dumps(latency(db,scores)))
