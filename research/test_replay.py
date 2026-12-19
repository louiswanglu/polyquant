import json
import unittest
from decimal import Decimal as D

from replay import Config, replay


def signal(i=0):
    return dict(id=str(i), event_id=str(i), token=str(i), condition='m', category='nba',
                ts_ms=1000 + 1000*i, train_end_ms=900, strategy='single', strategy_version='0.5.0')


def book(i, ts, price):
    return dict(request_ms=ts, received_ms=ts+1, token=str(i), condition='m',
                payload=dict(asset_id=str(i), market='M', timestamp=str(ts),
                             bids=[dict(price=price, size='10')],
                             asks=[dict(price='0.5', size='7'), dict(price='0.4', size='5')]
                             if price == '0.3' else [dict(price='0.9', size='20')]))


def pair(i=0):
    start = signal(i)['ts_ms'] + 10
    return [book(i, start, '0.3'), book(i, start+101, '0.6')]


def config(**changes):
    return Config(**(dict(delay_ms=10, hold_ms=100, window_ms=10000, max_age_ms=10,
                          max_wait_ms=10, fee_bps=D('100')) | changes))


class ReplayTests(unittest.TestCase):
    def test_v01_and_costs(self):
        entry, exit_ = pair()
        for kind, row in [('entry', entry), ('exit', exit_)]:
            row.pop('token')
            row.pop('condition')
            row['kind'] = kind
        records = [dict(kind='trades'), dict(kind='signal'), exit_, entry]
        report = replay([signal()], records, config())
        self.assertEqual(report['as_of_ms'], 1112)
        self.assertEqual(D(report['summary']['net_usd']), D('1.395'))
        self.assertEqual(D(report['summary']['stress_net_usd']), D('1.29'))
        self.assertFalse(report['passed'])

    def test_no_lookahead_or_cherry_pick(self):
        for change, code in [(dict(request_ms=1009), 'missing_entry'),
                             (dict(received_ms=1021), 'missing_entry')]:
            a, b = pair()
            a.update(change)
            self.assertEqual(replay([signal()], [a, b], config())['summary']['rejections'], {code: 1})
        for change, code in [(dict(timestamp='999'), 'stale_entry'),
                             (dict(timestamp='1009'), 'stale_entry'),
                             (dict(bids=[]), 'depth_entry'),
                             (dict(timestamp='1012'), 'stale_entry'),
                             (dict(asks=[]), 'depth_entry')]:
            a, b = pair()
            a['payload'].update(change)
            report = replay([signal()], [a, *pair()], config())
            self.assertEqual(report['summary']['rejections'], {code: 1})
        self.assertEqual(replay([signal()], pair()[:1], config())['summary']['rejections'],
                         {'missing_exit': 1})

    def test_signal_checks(self):
        self.assertIn('no_signals', replay([], [])['reasons'])
        self.assertIn('missing_fee', replay([signal()], pair())['reasons'])
        s = signal() | dict(train_end_ms=1000)
        self.assertEqual(replay([s], pair(), config())['trades'][0]['reason'], 'training_overlap')
        self.assertRaises(ValueError, replay, [s], [pair()[0] | dict(token='other')], config())
        for key, code in [('strategy', 'mixed_strategies'), ('strategy_version', 'missing_or_mixed_version')]:
            rows = [signal(), signal(1) | {key: 'other'}]
            self.assertIn(code, replay(rows, pair(), config())['reasons'])
        for s, code in [(signal(), 'duplicate_signal'), (signal() | dict(id='x'), 'overlapping_position')]:
            result = replay([signal(), s], pair(), config())
            self.assertEqual(result['summary']['rejections'], {code: 1})

    def test_oos_gate(self):
        rows = [signal(i) for i in range(30)]
        books = [b for i in range(30) for b in pair(i)]
        report = replay(rows, books, config())
        json.dumps(report)
        self.assertTrue(report['passed'])
        self.assertEqual(report['summary']['events'], 30)
        expensive = replay(rows, books, config(fee_bps=D('1000')))
        self.assertTrue(expensive['oos_passed'])
        self.assertEqual(expensive['reasons'], ['stress_failed'])
        rows[1]['event_id'] = '0'
        result = replay(rows, books, config())
        self.assertEqual(result['summary']['events'], 29)
        self.assertFalse(result['passed'])
