"""Describe observed Polymarket wallet activity, not portfolio returns."""

import argparse
from collections import defaultdict
from contextlib import closing
from decimal import Decimal, localcontext
from itertools import groupby
import json
from pathlib import Path
import sqlite3
from statistics import median
import sys
import time


def profile(wallet, rows, cutoff):
    amounts = []
    days = set()
    markets = defaultdict(Decimal)
    market_tokens = defaultdict(set)
    sides = defaultdict(set)
    net_shares = defaultdict(Decimal)
    buy = sell = Decimal(0)
    buys = 0
    first = last = None
    for _, ts, token, market, side, price, size in rows:
        p, q = Decimal(price), Decimal(size)
        if (not p.is_finite() or not q.is_finite() or not 0 < p <= 1 or q <= 0
                or side not in ('BUY', 'SELL') or not market or not token or not wallet):
            raise ValueError('invalid trade or missing identifier')
        if first is None:
            first = ts
        last = ts
        days.add(ts // 86400)
        amount = p * q
        amounts.append(amount)
        markets[market] += amount
        market_tokens[market].add(token)
        sides[token].add(side)
        if side == 'BUY':
            buy += amount
            buys += 1
            net_shares[token] += q
        else:
            sell += amount
            net_shares[token] -= q
    total = buy + sell
    return dict(
        wallet=wallet, as_of_ms=cutoff, first_ts=first, last_ts=last,
        active_utc_days=len(days), trades=len(amounts), buys=buys, sells=len(amounts)-buys,
        markets=len(markets), tokens=len(sides), buy_usd=buy, sell_usd=sell,
        turnover_usd=total, cash_flow_usd=sell-buy, median_trade_usd=median(amounts),
        max_trade_usd=max(amounts), top_market_fraction=max(markets.values())/total,
        two_way_tokens=sum(len(v) > 1 for v in sides.values()),
        multi_outcome_markets=sum(len(v) > 1 for v in market_tokens.values()),
        net_sold_tokens=sum(q < 0 for q in net_shares.values()), pnl_usd=None,
    )


def profiles(db, cutoff, min_trades=1):
    rows = db.execute('''
        SELECT lower(wallet), ts, token, lower(json_extract(raw,'$.condition_id')),
               side, price, size FROM trades
        WHERE first_seen_ms <= ? AND ts <= ?
        ORDER BY lower(wallet), ts, rowid
    ''', (cutoff, cutoff // 1000))
    for wallet, group in groupby(rows, key=lambda row: row[0]):
        with localcontext() as ctx:
            ctx.prec = 50
            summary = profile(wallet, group, cutoff)
        if summary['trades'] >= min_trades:
            yield summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--db', type=Path, default=Path('data/trades.sqlite'))
    parser.add_argument('--as-of-ms', type=int, default=time.time_ns() // 1_000_000)
    parser.add_argument('--min-trades', type=int, default=1)
    args = parser.parse_args()
    if args.as_of_ms < 0 or args.min_trades < 1:
        parser.error('expected nonnegative cutoff and positive minimum trades')
    wallets = trades = 0
    with closing(sqlite3.connect(args.db.resolve().as_uri() + '?mode=ro', uri=True)) as db:
        for item in profiles(db, args.as_of_ms, args.min_trades):
            print(json.dumps(item, default=str))
            wallets += 1
            trades += item['trades']
    print(f'as_of_ms={args.as_of_ms} wallets={wallets} trades={trades}', file=sys.stderr)


if __name__ == '__main__':
    main()
