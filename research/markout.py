"""Estimate a fixed-size BUY then SELL from two captured order books."""

import argparse
import json
from decimal import Decimal as D


def vwap(levels, shares, *, sell=False):
    if not shares.is_finite() or shares <= 0:
        raise ValueError('shares must be positive')
    ladder = [(D(x['price']), D(x['size'])) for x in levels]
    if any(not p.is_finite() or not q.is_finite() or not 0 < p < 1 or q <= 0
           for p, q in ladder):
        raise ValueError('invalid level')
    cost, remaining = D(0), shares
    for price, size in sorted(ladder, reverse=sell):
        take = min(remaining, size)
        cost += price * take
        remaining -= take
        if not remaining:
            return cost / shares
    raise ValueError('insufficient displayed depth')


def report(rows, shares, fees):
    if [r['kind'] for r in rows] != ['trades', 'signal', 'entry', 'exit']:
        raise ValueError('incomplete or unordered capture')
    page, signal, entry, exit_ = rows
    trade = page['payload']['data'][signal['index']]
    if trade['side'] != 'BUY':
        raise ValueError('expected BUY')
    for book in (entry['payload'], exit_['payload']):
        if (book['asset_id'], book['market']) != (trade['token_id'], trade['condition_id']):
            raise ValueError('mismatched book')
    if not page['received_ms'] <= entry['request_ms'] <= entry['received_ms'] <= exit_['request_ms'] <= exit_['received_ms']:
        raise ValueError('invalid observation times')
    buy = vwap(entry['payload']['asks'], shares)
    sell = vwap(exit_['payload']['bids'], shares, sell=True)
    result = dict(shares=shares, trade_price=trade['price'],
                  trade_age_ms=page['received_ms'] - trade['timestamp'] * 1000,
                  entry_delay_ms=entry['received_ms'] - page['received_ms'],
                  hold_ms=exit_['received_ms'] - entry['received_ms'],
                  entry_vwap=buy, exit_vwap=sell, gross_per_share=sell - buy)
    if fees is not None:
        if not fees.is_finite() or fees < 0:
            raise ValueError('invalid round-trip fee')
        result.update(fee_per_share=fees, estimated_net_per_share=sell - buy - fees)
    return result


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('capture', type=argparse.FileType('r'))
    parser.add_argument('--shares', type=D, default=D(10))
    parser.add_argument('--fee-per-share', type=D, help='combined entry + exit fee in USD per share')
    args = parser.parse_args()
    try:
        records = [json.loads(line, parse_float=D) for line in args.capture]
        print(json.dumps(report(records, args.shares, args.fee_per_share), default=str, indent=2))
    except (ValueError, KeyError, TypeError, IndexError, ArithmeticError) as exc:
        parser.error(str(exc))
