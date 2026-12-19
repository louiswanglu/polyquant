import json
import sqlite3
import unittest

from expiry import analyze, bucket


class ExpiryTest(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(':memory:')
        self.addCleanup(self.db.close)
        self.db.execute('CREATE TABLE markets(condition,token,observed_ms,raw)')
        self.row = dict(condition='m',token='t',ts_ms=1000,status='open')

    def add(self, observed, end):
        self.db.execute("INSERT INTO markets VALUES ('m','t',?,?)", (observed,json.dumps({'endDate':end})))

    def test_latest_visible_and_unknown(self):
        self.add(1001,'1970-01-01T00:02:01Z')
        self.assertEqual(bucket(self.db,self.row),'unknown')
        self.add(999,'1970-01-01T01:01:01+01:00')
        self.assertEqual(bucket(self.db,self.row),'0-60s')
        self.add(1000,'1970-01-01T00:01:01')
        self.assertEqual(bucket(self.db,self.row),'unknown')

    def test_endpoints_and_open_not_profit(self):
        self.add(0,'1970-01-01T00:02:01.000Z')
        result=analyze(self.db,[dict(self.row,ts_ms=t) for t in (999,1000,61000,121000)])
        self.assertEqual(set(result),{'expired','0-60s','60-120s','over_120s'})
        self.assertTrue(all(r['paper_net_usd'] is None for r in result.values()))
