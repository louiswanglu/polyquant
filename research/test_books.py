import io
import json
import sqlite3
import unittest
from unittest.mock import patch

import books


class BookTest(unittest.TestCase):
    def test_latest_unique_signals(self):
        lines = [json.dumps(dict(token=t, condition='M', ts_ms=ts))
                 for t, ts in [('2', 2), ('1', 1), ('1', 3)]]
        self.assertEqual(books.signals(lines, 1), [('1', 'm')])
        with self.assertRaises(ValueError):
            books.signals(lines + ['{"token":"1","condition":"x","ts_ms":4}'], 2)

    def test_active(self):
        db = sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        db.execute('create table trades(token, raw, ts)')
        db.executemany('insert into trades values (?,?,?)', [
            (t, json.dumps(dict(condition_id='m', slug=slug)), 1)
            for t, slug in [('1', 'abc-updown-def'), ('1', 'abc-updown-def'), ('2', 'weather')]])
        self.assertEqual(books.active(db, 1, False), [('1', 'm')])
        self.assertEqual(books.active(db, 1, True), [('2', 'm')])

    @patch('books.time.sleep')
    @patch('books.urlopen')
    def test_every_attempt_fetches_and_rejects_wrong_book(self, op, sleep):
        def response(token):
            return io.BytesIO(json.dumps(dict(asset_id=token, market='m', timestamp='123',
                                               bids=[], asks=[])).encode())
        op.side_effect = [response('1'), response('2'), response('1')]
        out = io.StringIO()
        with patch('books.sys.stderr', io.StringIO()):
            self.assertEqual(books.collect([('1', 'm')], 3, 1, out), 2)
        self.assertEqual(op.call_count, 3)
        self.assertEqual(sleep.call_count, 2)
        for line in out.getvalue().splitlines():
            row = json.loads(line)
            self.assertEqual(row['payload']['asset_id'], row['token'])
            self.assertLessEqual(row['request_ms'], row['received_ms'])
