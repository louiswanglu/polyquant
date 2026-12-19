"""Read-only sensitivity analysis using fee schedules visible before each leg."""

import argparse
from contextlib import closing
from decimal import Decimal as D
import json
from pathlib import Path
import sqlite3


def leg(db, trade, name, cutoff):
    snapshot = db.execute('''SELECT observed_ms,raw FROM markets
        WHERE condition=? AND token=? AND observed_ms<=? ORDER BY observed_ms DESC LIMIT 1''',
        (trade['condition'], trade['token'], cutoff)).fetchone()
    if not snapshot:
        return None
    market = json.loads(snapshot[1], parse_float=D)
    schedule = market.get('feeSchedule') or {}
    if market.get('feesEnabled') is False:
        rate = D(0)
    elif (market.get('feesEnabled') is True and isinstance(schedule, dict)
          and schedule.get('takerOnly') is True and type(schedule.get('exponent')) is int
          and schedule['exponent'] == 1 and type(schedule.get('rate')) in (D, int)):
        rate = D(schedule['rate'])
    else:
        return None
    price, qty = D(trade[name+'_price']), D(trade['shares'])
    if not (0 <= rate <= 1 and 0 < price < 1 and qty.is_finite() and qty > 0):
        raise ValueError('invalid fee or fill')
    return dict(observed_ms=snapshot[0], rate=rate, fee_usd=qty*rate*price*(1-price))


def audit(db, trade):
    result = dict(id=trade['id'], status=trade['status'], strategy=trade['strategy'])
    if trade['status'] != 'closed':
        return result
    due = trade['entry_ms']+1000*trade['hold_seconds']
    if not trade['ts_ms'] <= trade['entry_ms'] < due <= trade['exit_ms']:
        raise ValueError('invalid fill timeline')
    entry = leg(db, trade, 'entry', trade['ts_ms'])
    exit_leg = leg(db, trade, 'exit', due)
    result.update(entry=entry, exit=exit_leg, estimated_net_usd=None)
    if entry and exit_leg:
        fee = entry['fee_usd']+exit_leg['fee_usd']
        gross = (D(trade['exit_price'])-D(trade['entry_price']))*D(trade['shares'])
        result.update(estimated_fee_usd=fee, estimated_net_usd=gross-fee,
                      stress_net_usd=gross-2*fee, paper_net_usd=trade['net_usd'])
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('ledger', type=Path, nargs='+')
    args = parser.parse_args()
    with closing(sqlite3.connect('file:data/markets.sqlite?mode=ro', uri=True)) as db:
        db.execute('BEGIN')
        for path in args.ledger:
            with closing(sqlite3.connect(path.resolve().as_uri()+'?mode=ro', uri=True)) as ledger:
                for row, in ledger.execute('SELECT body FROM paper ORDER BY rowid'):
                    print(json.dumps(audit(db,json.loads(row)), default=str))


if __name__ == '__main__':
    main()
