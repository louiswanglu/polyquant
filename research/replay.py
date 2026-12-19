"""Evaluate one frozen BUY strategy against time-stamped public book snapshots."""

import argparse
from bisect import bisect_left
from collections import Counter, defaultdict
from dataclasses import asdict, dataclass
from decimal import Decimal as D
import json
from pathlib import Path

from markout import vwap


@dataclass(frozen=True)
class Config:
    strategy: str | None = None
    fee_bps: D | None = None
    shares: D = D(10)
    delay_ms: int = 1000
    hold_ms: int = 30000
    window_ms: int = 86400000
    max_wait_ms: int = 5000
    max_age_ms: int = 5000
    stress_multiplier: D = D(2)

    def __post_init__(self):
        if (min(self.window_ms, self.hold_ms, self.max_wait_ms, self.max_age_ms) <= 0
                or self.delay_ms < 0 or not self.shares.is_finite() or self.shares <= 0
                or not self.stress_multiplier.is_finite() or self.stress_multiplier < 2
                or self.fee_bps is not None and (not self.fee_bps.is_finite()
                                                or not 0 <= self.fee_bps <= 10000)):
            raise ValueError('invalid replay settings')


def ms(value):
    if type(value) is not int or value < 0:
        raise ValueError('expected nonnegative millisecond integer')
    return value


def index_books(rows):
    index = defaultdict(list)
    for row in rows:
        if row.get('kind') in ('trades', 'signal'):
            continue  # v0.1 log headers
        book = row['payload']
        token, condition = book['asset_id'], book['market'].lower()
        if (row.get('token', token) != token or row.get('condition', condition).lower() != condition
                or ms(row['request_ms']) > ms(row['received_ms'])):
            raise ValueError('inconsistent snapshot identity or timestamps')
        index[token, condition].append(row)
    for values in index.values():
        values.sort(key=lambda r: r['received_ms'])
    return index


def quote(rows, target, leg, cfg):
    # Inspect only the first response to a request made after the decision.
    i = bisect_left(rows, target, key=lambda r: r['received_ms'])
    while i < len(rows) and rows[i]['request_ms'] < target:
        i += 1
    if i == len(rows) or rows[i]['received_ms'] > target + cfg.max_wait_ms:
        raise ValueError('missing_' + leg)
    row = rows[i]
    book = row['payload']
    stamp = str(book.get('timestamp', ''))
    if (not stamp.isdecimal() or int(stamp) < target
            or not 0 <= row['received_ms'] - int(stamp) <= cfg.max_age_ms):
        raise ValueError('stale_' + leg)
    try:
        asks, bids = book['asks'], book['bids']
        if not isinstance(asks, list) or not isinstance(bids, list):
            raise ValueError
        if not asks or not bids:
            raise ValueError('insufficient displayed depth')
        if min(D(a['price']) for a in asks) <= max(D(b['price']) for b in bids):
            raise ValueError
        px = vwap(asks if leg == 'entry' else bids, cfg.shares, sell=leg == 'exit')
    except (KeyError, TypeError, ArithmeticError, ValueError) as exc:
        code = 'depth_' if str(exc) == 'insufficient displayed depth' else 'invalid_'
        raise ValueError(code + leg) from exc
    return row['received_ms'], px


def summarize(trades):
    fills = [t for t in trades if t['status'] == 'filled']
    events = defaultdict(D)
    for t in fills:
        events[t['event_id']] += D(t['net_usd'])
    net = sum(events.values(), D(0))
    stress = sum((D(t['stress_net_usd']) for t in fills), D(0))
    return dict(signals=len(trades), filled=len(fills), rejected=len(trades)-len(fills),
                events=len(events), net_usd=str(net), stress_net_usd=str(stress),
                event_mean_usd=str(net / len(events)) if events else None,
                fill_rate=len(fills)/len(trades) if trades else 0.0,
                rejections=dict(Counter(t['reason'] for t in trades if t['reason'])))


def replay(signals, books, cfg=Config()):
    rows = sorted((s for s in signals if not cfg.strategy or s['strategy'] == cfg.strategy),
                  key=lambda s: (ms(s['ts_ms']), s['id']))
    for s in rows:
        for k in ('strategy', 'category', 'event_id', 'token', 'condition', 'id'):
            if not isinstance(s[k], str) or not s[k].strip():
                raise ValueError('missing signal field: ' + k)
    strategies = {s['strategy'] for s in rows}
    versions = {s.get('strategy_version') for s in rows}
    strategy = next(iter(strategies)) if len(strategies) == 1 else cfg.strategy
    version = next(iter(versions)) if len(versions) == 1 else None
    reasons = []
    if not rows:
        reasons.append('no_signals')
    if len(strategies) > 1:
        reasons.append('mixed_strategies')
    if rows and (not isinstance(version, str) or not version.strip()):
        reasons.append('missing_or_mixed_version')
    if cfg.fee_bps is None:
        reasons.append('missing_fee')
    index = index_books(books)
    trades, groups, ids = [], defaultdict(list), set()
    occupied_until = {}
    as_of = 0
    for s in rows:
        ts = s['ts_ms']
        start = ts // cfg.window_ms * cfg.window_ms
        t = {k: s[k] for k in ('id','event_id','strategy','category','ts_ms','token','condition')}
        t.update(status='rejected', reason=None, train_end_ms=s.get('train_end_ms'))
        try:
            if len(strategies) > 1 or len(versions) > 1:
                raise ValueError('mixed_strategy_or_version')
            if s['id'] in ids:
                raise ValueError('duplicate_signal')
            ids.add(s['id'])
            if s.get('side', 'BUY') != 'BUY':
                raise ValueError('unsupported_side')
            if type(t['train_end_ms']) is not int or not 0 <= t['train_end_ms'] < ts:
                raise ValueError('training_overlap')
            if cfg.fee_bps is None:
                raise ValueError('missing_fee')
            key = s['token'], s['condition'].lower()
            if ts + cfg.delay_ms <= occupied_until.get(key, -1):
                raise ValueError('overlapping_position')
            asset = index.get(key, [])
            entry, buy = quote(asset, ts + cfg.delay_ms, 'entry', cfg)
            t.update(entry_ms=entry, entry_vwap=str(buy))
            exit_ms, sell = quote(asset, entry + cfg.hold_ms, 'exit', cfg)
            gross = (sell - buy) * cfg.shares
            fees = (sell + buy) * cfg.shares * cfg.fee_bps / 10000
            t.update(status='filled', exit_ms=exit_ms, exit_vwap=str(sell), gross_usd=str(gross),
                     fee_usd=str(fees), net_usd=str(gross-fees),
                     stress_net_usd=str(gross-fees*cfg.stress_multiplier))
            as_of = max(as_of, exit_ms)
            occupied_until[key] = exit_ms
        except ValueError as exc:
            t['reason'] = str(exc)
        trades.append(t)
        groups[start].append(t)
    windows = [dict(start_ms=k, end_ms=k+cfg.window_ms, **summarize(group))
               for k, group in groups.items()]
    summary = summarize(trades)
    summary['windows'] = sum(w['filled'] > 0 for w in windows)
    if summary['events'] < 30:
        reasons.append('insufficient_events')
    if summary['windows'] < 3:
        reasons.append('insufficient_windows')
    if summary['rejected']:
        reasons.append('incomplete_replay')
    if not windows or any(D(w['net_usd']) <= 0 for w in windows):
        reasons.append('nonpositive_window')
    oos = not reasons
    stress = (bool(windows) and bool(cfg.fee_bps) and not summary['rejected']
              and all(D(w['stress_net_usd']) > 0 for w in windows))
    if not stress:
        reasons.append('stress_failed')
    config = {k: str(v) if isinstance(v, D) else v for k, v in asdict(cfg).items()}
    config['strategy'] = strategy
    return dict(schema_version='polyquant.replay.v1', strategy=strategy, strategy_version=version,
                as_of_ms=as_of, oos_passed=oos, stress_passed=stress, passed=not reasons,
                reasons=reasons, config=config, summary=summary, windows=windows, trades=trades)


def read_rows(paths):
    for path in paths:
        with path.open(encoding='utf8') as stream:
            for line in stream:
                if line.strip():
                    yield json.loads(line, parse_float=D)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--signals', type=Path, required=True)
    p.add_argument('--books', type=Path, nargs='*', default=[])
    for key, default in asdict(Config()).items():
        kind = str if key == 'strategy' else int if isinstance(default, int) else D
        p.add_argument('--' + key.replace('_', '-'), type=kind, default=default)
    args = vars(p.parse_args())
    signals, books = read_rows([args.pop('signals')]), read_rows(args.pop('books'))
    try:
        print(json.dumps(replay(signals, books, Config(**args)), allow_nan=False))
    except (OSError, ValueError, KeyError, TypeError, ArithmeticError, AttributeError) as exc:
        p.error(str(exc))


if __name__ == '__main__':
    main()
