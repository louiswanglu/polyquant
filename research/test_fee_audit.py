import json
import sqlite3
import unittest
from decimal import Decimal as D

from fee_audit import audit


class FeeAuditTest(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(':memory:')
        self.addCleanup(self.db.close)
        self.db.execute('CREATE TABLE markets(condition, token, observed_ms, raw)')
        self.trade = dict(id='x', strategy='single', status='closed', condition='c', token='1',
                          ts_ms=100, entry_ms=200, hold_seconds=1, exit_ms=1300,
                          entry_price='0.5', exit_price='0.6', shares='10', net_usd='0.95')

    def add(self, when, rate, exponent=1):
        raw = json.dumps(dict(feesEnabled=True, feeSchedule=dict(rate=rate, exponent=exponent, takerOnly=True)))
        self.db.execute("INSERT INTO markets VALUES ('c','1',?,?)", (when,raw))

    def test_point_in_time_rates(self):
        self.add(100,0.05)
        self.add(1200,0.01)
        self.add(1201,0.99)
        result = audit(self.db,self.trade)
        self.assertEqual(result['estimated_fee_usd'],D('0.149'))
        self.assertEqual(result['stress_net_usd'],D('0.702'))

    def test_missing_or_unsupported_not_free(self):
        self.add(101,0.05)
        self.assertIsNone(audit(self.db,self.trade)['estimated_net_usd'])
        self.add(100,0.05,2)
        self.assertIsNone(audit(self.db,self.trade)['estimated_net_usd'])
        self.assertNotIn('estimated_net_usd', audit(self.db,dict(self.trade,status='open')))
