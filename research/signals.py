"""Generate research-only BUY signals from timestamped public observations."""

import argparse
from collections import Counter, defaultdict, deque
from contextlib import closing
from decimal import Decimal as D
import hashlib
from itertools import groupby
import json
import sqlite3
from statistics import median
import sys

from markets import visible


def generate(rows, scores, lookup, clusters, window=600_000, freshness=60_000, audit=None):
    eligible = {(s['wallet'], s['category']): s for s in scores if s['eligible']}
    earliest = {}
    for (wallet, _), s in eligible.items():
        earliest[wallet] = min(earliest.get(wallet, s['train_end_ms']), s['train_end_ms'])
    counts = Counter()
    emitted_counts = Counter()
    history = defaultdict(lambda: defaultdict(D))
    windows = defaultdict(deque)
    emitted = set()
    # Apply a whole API batch before voting: the same page can contain offsetting fills.
    for now, batch in groupby(rows, lambda r: r[0]):
        touched = defaultdict(set)
        additions = []
        for _, ts, wallet, condition, token, side, price, size, tx in batch:
            if wallet not in earliest:
                counts['not_eligible'] += 1
                continue
            if ts*1000 <= earliest[wallet]:
                counts['pre_training'] += 1
                continue
            if not 0 <= now-ts*1000 <= freshness:
                counts['stale_or_future'] += 1
                continue
            meta = lookup(condition, token, now)
            if not meta:
                counts['metadata_unavailable'] += 1
                continue
            category, event, payout, _ = meta
            s = eligible.get((wallet, category))
            if not event or payout is not None:
                counts['missing_event_or_settled'] += 1
                continue
            if not s:
                counts['other_category'] += 1
                continue
            if ts*1000 <= s['train_end_ms'] or event in s['train_events']:
                counts['training_overlap'] += 1
                continue
            if side not in ('BUY', 'SELL') or not 0 < D(price) < 1 or not D(size) > 0:
                raise ValueError('invalid fill')
            amount = D(price)*D(size)
            counts['accepted_' + side.lower()] += 1
            key = condition, category, event
            windows[key].append((now, wallet, token, side, amount, tx))
            if side == 'BUY':
                touched[key].add(token)
                additions.append((wallet, category, event, amount))
        for (condition, category, event), tokens in touched.items():
            fills = windows[condition, category, event]
            while fills and fills[0][0] < now-window:
                fills.popleft()
            for token in sorted(tokens):
                amounts = defaultdict(D)
                veto, transactions = set(), defaultdict(set)
                for _, wallet, asset, side, amount, tx in fills:
                    cluster = clusters.get(wallet, wallet)
                    if token != asset or side != 'BUY':
                        veto.add(cluster)
                    else:
                        amounts[wallet] += amount
                        transactions[cluster].add(tx)
                voters, used, txs, unusual = [], set(), set(), []
                for wallet in sorted(amounts):
                    cluster = clusters.get(wallet, wallet)
                    if cluster in veto or cluster in used or txs & transactions[cluster]:
                        continue
                    used.add(cluster)
                    txs.update(transactions[cluster])
                    voters.append(wallet)
                    prior = [v for e, v in history[wallet, category].items() if e != event]
                    if len(prior) >= 10 and amounts[wallet] >= 3*median(prior):
                        unusual.append(wallet)
                if not voters:
                    continue
                strategies = ['single']
                if len(voters) >= 2:
                    strategies.append('consensus')
                if unusual:
                    strategies.append('abnormal')
                for strategy in strategies:
                    key = strategy, condition, token
                    if key in emitted:
                        continue
                    emitted.add(key)
                    emitted_counts[strategy] += 1
                    chosen = voters[:1] if strategy == 'single' else unusual if strategy == 'abnormal' else voters
                    train = max(eligible[w, category]['train_end_ms'] for w in chosen)
                    identity = json.dumps(['0.5.0', *key, train, now, chosen]).encode()
                    yield dict(id=hashlib.sha256(identity).hexdigest(), ts_ms=now,
                               token=token, condition=condition, category=category,
                               event_id=event, strategy=strategy, wallets=chosen,
                               train_end_ms=train, side='BUY', strategy_version='0.5.0')
        for wallet, category, event, amount in additions:
            history[wallet, category][event] += amount
    if audit is not None:
        audit.update(eligible_wallets=len(earliest), rows=sum(counts.values()),
                     outcomes=dict(counts), signals=dict(emitted_counts), freshness_ms=freshness)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--scores', type=argparse.FileType(), default='data/scores.jsonl')
    p.add_argument('--clusters', type=argparse.FileType(), help='predeclared JSON wallet -> cluster')
    p.add_argument('--audit', type=argparse.FileType('x'), help='new JSON file for screening counts')
    args = p.parse_args()
    scores = [json.loads(line) for line in args.scores]
    clusters = json.load(args.clusters) if args.clusters else {}
    with closing(sqlite3.connect('file:data/trades.sqlite?mode=ro', uri=True)) as db, \
            closing(sqlite3.connect('file:data/markets.sqlite?mode=ro', uri=True)) as markets:
        db.execute('CREATE TEMP TABLE pool(wallet TEXT PRIMARY KEY)')
        db.executemany('INSERT OR IGNORE INTO pool VALUES(?)', [(s['wallet'],) for s in scores if s['eligible']])
        rows = db.execute('''SELECT first_seen_ms,ts,pool.wallet,lower(json_extract(raw,'$.condition_id')),
            token,side,price,size,tx FROM trades JOIN pool ON lower(trades.wallet)=pool.wallet
            ORDER BY first_seen_ms,ts,tx,token''')
        audit = {}
        for signal in generate(rows, scores, lambda *k: visible(markets, *k), clusters, audit=audit):
            print(json.dumps(signal))
        if args.audit:
            print(json.dumps(audit), file=args.audit)
        print(json.dumps(audit), file=sys.stderr)


if __name__ == '__main__':
    main()
