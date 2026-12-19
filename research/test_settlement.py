import json
import sqlite3
import unittest

from settlement import retire


class SettlementTest(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(':memory:')
        self.addCleanup(self.db.close)
        self.db.execute('CREATE TABLE paper(id TEXT PRIMARY KEY, due INTEGER, body TEXT)')
        row = dict(id='s', status='open', exit_failures=3, exit_ms=None, due_ms=100,
                   condition='m', token='2', event_id='e', entry_price='0.7', shares='10',net_usd=None)
        self.db.execute('INSERT INTO paper VALUES(?,?,?)', ('s',100,json.dumps(row)))
        self.market = dict(conditionId='m',closed=True,resolutionStatus='resolved',
                           clobTokenIds=['1','2'],outcomes=['Up','Down'],outcomePrices=['1','0'],events=[dict(id='e')])

    def test_retire_once_and_preserve_failure(self):
        request = lambda *_: ([self.market],70000)
        self.assertEqual(retire(self.db,60099,request),[])
        self.assertEqual(retire(self.db,70000,request)[0]['gross_usd'],'-7.0')
        self.assertEqual(retire(self.db,80000,request),[])
        due, body = self.db.execute('SELECT due,body FROM paper').fetchone()
        self.assertIsNone(due)
        self.assertIsNone(json.loads(body)['net_usd'])
        self.assertEqual(json.loads(body)['status'],'settled_unfilled')
        self.assertEqual(self.db.execute('SELECT count(*) FROM settlement_evidence').fetchone()[0],1)

    def test_mismatched_unresolved_or_concurrent(self):
        for change in [dict(events=[]),dict(closed=False),dict(conditionId='other'),dict(outcomePrices=['0.5','0.5'])]:
            self.assertEqual(retire(self.db,70000,lambda *_: ([dict(self.market,**change)],70000)),[])
        def race(*_):
            self.db.execute('UPDATE paper SET due=NULL')
            return [self.market],70000
        self.assertEqual(retire(self.db,70000,race),[])
