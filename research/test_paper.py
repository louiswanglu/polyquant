import json
from decimal import Decimal as D
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest

from paper import export, tick


class PaperTest(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(':memory:')
        self.addCleanup(self.db.close)
        self.now = 10000
        self.signal = dict(id='s', ts_ms=9900, condition='c', token='12', category='sport')
        self.book = dict(asset_id='12', market='c', timestamp='9990',
                         asks=[dict(price='0.50', size='5'), dict(price='0.40', size='5')],
                         bids=[dict(price='0.30', size='10')])

    def step(self, **opts):
        tick(self.db, [json.dumps(self.signal)], fee_per_share=D('0.01'), hold_seconds=1,
             clock=lambda: self.now, get_book=lambda _: self.book, **opts)
        row, = map(json.loads, export(self.db))
        return row

    def test_recovery_duplicate_and_costs(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / 'test.db'
            self.db = sqlite3.connect(path)
            self.assertEqual(self.step()['status'], 'open')
            self.db.close()
            self.db = sqlite3.connect(path)
            self.now += 1000
            self.book.update(timestamp=self.now, asks=[dict(price='0.80', size='10')],
                             bids=[dict(price='0.50', size='5'), dict(price='0.60', size='5')])
            tick(self.db, [], fee_per_share=D(1), shares=D(100), clock=lambda: self.now,
                 get_book=lambda _: self.book)
            self.book.clear()
            row = self.step()
            self.assertEqual((row['status'], row['entry_ms'], row['exit_ms']), ('closed', 10000, 11000))
            self.assertEqual(D(row['net_usd']), D('0.90'))
            self.assertEqual(D(row['fee_usd']), D('0.10'))
            self.db.close()

    def test_exit_retries_without_fabricating_price(self):
        self.step()
        self.now += 1000
        failed = self.step()
        self.assertEqual((failed['status'], failed['exit_failures'], failed['net_usd']), ('open', 1, None))
        self.now += 50
        self.book['timestamp'] = self.now
        self.assertEqual(self.step()['exit_ms'], 11050)

    def test_invalid_signals_never_fetch(self):
        lines = [json.dumps({**self.signal, 'id': str(i), **change}) for i, change in enumerate(
            [dict(ts_ms=10001), dict(ts_ms=1), dict(side='SELL'), dict(token='x')])]
        tick(self.db, lines, fee_per_share=D(0), clock=lambda: self.now,
             max_signal_age_ms=1000, get_book=lambda _: self.fail('unexpected network'))
        self.assertEqual([json.loads(r)['status'] for r in export(self.db)], ['rejected'] * 4)

    def test_bad_books_and_timeout(self):
        def fake(token):
            if token == '5':
                raise TimeoutError()
            return {**self.book, 'asset_id': token, **changes[int(token)]}
        changes = [dict(market='x'), dict(timestamp=10001), dict(timestamp=9000),
                   dict(asks=[dict(price='0.40', size='1')]), dict(bids=[dict(price='0.50', size='10')])]
        lines = [json.dumps({**self.signal, 'id': str(i), 'token': str(i)}) for i in range(6)]
        tick(self.db, lines, fee_per_share=D(0), clock=lambda: self.now, get_book=fake)
        self.assertEqual([json.loads(r)['status'] for r in export(self.db)], ['rejected'] * 6)

    def test_signal_expires_during_fetch(self):
        times = iter([10000, 10000, 10500, 10500])
        tick(self.db, [json.dumps(self.signal)], fee_per_share=D(0), max_signal_age_ms=500,
             clock=lambda: next(times), get_book=lambda _: self.book)
        self.assertIn('expired', json.loads(next(export(self.db)))['reason'])

    def test_invalid_fee(self):
        with self.assertRaises(ValueError):
            tick(self.db, [], fee_per_share=D('NaN'))
