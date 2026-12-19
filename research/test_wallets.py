import sqlite3
import unittest
from decimal import Decimal as D

from wallets import profiles


class WalletTest(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(':memory:')
        self.addCleanup(self.db.close)
        self.db.execute('CREATE TABLE trades(wallet,ts,token,raw,side,price,size,first_seen_ms)')
        self.db.executemany('INSERT INTO trades VALUES(?,?,?,?,?,?,?,?)', [
            ('A', 86399, 'yes', '{"condition_id":"m"}', 'BUY', '0.1', '3', 86399000),
            ('a', 86400, 'yes', '{"condition_id":"m"}', 'SELL', '0.2', '4', 86400000),
            ('A', 86400, 'no', '{"condition_id":"m"}', 'BUY', '0.6', '1', 86400000),
            ('b', 123, 'x', '{"condition_id":"n"}', 'SELL', '0.123456789012345678', '1', 86400001),
            ('c', 86401, 'x', '{"condition_id":"n"}', 'BUY', '0.4', '1', 86400000),
        ])

    def test_cutoff_and_cash_not_pnl(self):
        a, = profiles(self.db, 86400000)
        self.assertEqual((a['active_utc_days'], a['two_way_tokens'], a['multi_outcome_markets']), (2, 1, 1))
        self.assertEqual(a['net_sold_tokens'], 1)
        self.assertEqual(a['median_trade_usd'], D('0.6'))
        self.assertEqual(a['turnover_usd'], D('1.7'))
        self.assertEqual(a['cash_flow_usd'], D('-0.1'))
        self.assertIsNone(a['pnl_usd'])

    def test_late_backfill_and_minimum(self):
        a, b = profiles(self.db, 86400001)
        self.assertEqual(b['sell_usd'], D('0.123456789012345678'))
        self.assertEqual(list(profiles(self.db, 86400001, 2)), [a])
        self.assertEqual(list(profiles(self.db, 1)), [])

    def test_invalid_amount(self):
        self.db.execute("UPDATE trades SET price='NaN'")
        with self.assertRaises(ValueError):
            list(profiles(self.db, 86400000))
