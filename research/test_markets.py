import json
import sqlite3
import unittest

import markets


class MarketTest(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(':memory:')
        self.addCleanup(self.db.close)
        markets.init(self.db)
        self.row = dict(conditionId='ABC', closed=True, resolutionStatus='resolved',
                        outcomes='["Up","Down"]', clobTokenIds='["11","22"]',
                        outcomePrices='["0","1"]', events=[dict(id='42')],
                        tags=[dict(slug='crypto')])

    def test_identity_and_order(self):
        self.assertEqual(markets.parse(self.row, 'wrong', {'11'}, 1), [])
        self.assertEqual(markets.parse(self.row, 'abc', {'33'}, 1), [])
        row, = markets.parse(self.row, 'abc', {'22'}, 12)
        self.assertEqual(row[:-1], ('abc', '22', 12, 'crypto', '42', '1', 'Down'))
        self.assertEqual(json.loads(row[-1]), self.row)

    def test_ambiguous_settlement(self):
        for change in [dict(closed=False), dict(resolutionStatus=None),
                       dict(umaResolutionStatus='disputed'), dict(outcomePrices=['1', '1']),
                       dict(outcomePrices=['0.5', '0.5'])]:
            row, = markets.parse(self.row | change, 'abc', {'11'}, 1)
            self.assertIsNone(row[5])

    def test_snapshots_and_incremental_cache(self):
        db = self.db
        db.execute("ATTACH DATABASE ':memory:' AS archive")
        db.execute('CREATE TABLE archive.trades(raw, token, first_seen_ms, ts)')
        db.execute('INSERT INTO archive.trades VALUES(?,?,?,?)',
                   ('{"condition_id":"ABC"}', '11', 1000, 1))
        self.assertFalse(markets.pending(db, 999, 100, 1))
        pairs = markets.pending(db, 1000, 100, 1)
        self.assertEqual(pairs, {'abc': {'11'}})
        markets.collect(db, pairs, lambda *_: ([self.row | dict(closed=False)], 1100))
        self.assertFalse(markets.pending(db, 1199, 100, 1))
        self.assertEqual(markets.pending(db, 1200, 100, 1), pairs)
        markets.collect(db, pairs, lambda _, closed: ([self.row] if closed else [], 1300))
        self.assertIsNone(markets.visible(db, 'ABC', '11', 1099))
        self.assertIsNone(markets.visible(db, 'ABC', '11', 1299)[2])
        self.assertEqual(markets.visible(db, 'ABC', '11', 1300)[2], '0')

    def test_classify(self):
        self.assertEqual(markets.classify('btc-updown-5m', ''), 'crypto')
        self.assertEqual(markets.classify('nba-updown', ''), 'sports')
        self.assertEqual(markets.classify('', 'Highest temperature in NYC?'), 'weather')
        self.assertEqual(markets.classify('', ''), 'unknown')
