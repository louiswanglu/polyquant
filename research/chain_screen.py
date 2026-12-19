"""Shadow-only measurement of signal availability from header-checked matches."""

import argparse
from contextlib import closing
import json
from pathlib import Path
import sqlite3

from markets import visible
from signals import generate


def screen(chain, markets, scores, clusters, *, shadow=None):
    chain.execute('CREATE TEMP TABLE IF NOT EXISTS candidates(wallet TEXT PRIMARY KEY)')
    chain.execute('DELETE FROM candidates')
    chain.executemany('INSERT OR IGNORE INTO candidates VALUES(?)',
                      [(s['wallet'],) for s in scores if s['eligible']])
    # An earlier ad hoc probe cannot be considered verified before header checks.
    query = '''SELECT max(m.seen_ms,b.seen_ms) AS observed,m.ts,m.wallet,m.token,
                      m.side,m.price,m.size,m.tx
               FROM matches m JOIN verified_blocks b ON b.height=m.height AND b.hash=m.block_hash
               JOIN candidates c ON c.wallet=m.wallet ORDER BY observed,m.height,m.idx'''
    counters = {'unmapped': 0, 'ambiguous': 0, 'verified_candidate_rows': 0}

    def rows():
        for now, ts, wallet, token, side, price, size, tx in chain.execute(query):
            counters['verified_candidate_rows'] += 1
            conditions = markets.execute('''SELECT DISTINCT condition FROM markets
                WHERE token=? AND observed_ms<=? LIMIT 2''', (token, now)).fetchall()
            if len(conditions) != 1:
                counters['ambiguous' if conditions else 'unmapped'] += 1
                continue
            yield now, ts, wallet, conditions[0][0], token, side, price, size, tx

    audit = {}
    for signal in generate(rows(), scores, lambda *key: visible(markets, *key), clusters, audit=audit):
        if shadow is not None:
            shadow.append(dict(signal, id='polygon:'+signal['id'], source='polygon_shadow',
                               strategy_version='polygon-shadow-'+signal['strategy_version']))
    return dict(source='polygon_shadow', **counters, screening=audit)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--scores', type=Path, required=True)
    p.add_argument('--clusters', type=Path)
    args = p.parse_args()
    scores = [json.loads(line) for line in args.scores.read_text().splitlines() if line.strip()]
    clusters = json.loads(args.clusters.read_text()) if args.clusters else {}
    with closing(sqlite3.connect('file:data/polygon.sqlite?mode=ro', uri=True)) as chain, \
            closing(sqlite3.connect('file:data/markets.sqlite?mode=ro', uri=True)) as markets:
        print(json.dumps(screen(chain, markets, scores, clusters)))


if __name__ == '__main__':
    main()
