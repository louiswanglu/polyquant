import sqlite3
import unittest

from positions import discover, snapshot
from scores import score


class ScoreTests(unittest.TestCase):
    def test_discover_respects_time_and_skips_partial_and_complete(self):
        db = sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        db.executescript('''CREATE TABLE trades(wallet,ts,first_seen_ms);
            CREATE TABLE snapshots(wallet,complete);
            INSERT INTO snapshots VALUES ('A',0), ('b',1);''')
        samples = [('a',1,1000), ('b',1,1000), ('C',1,1000), ('d',1,1000),
                   ('late',1,1001), ('future',2,1000)]
        db.executemany('INSERT INTO trades VALUES (?,?,?)', samples*10+[('rare',1,1000)])
        picked = discover(db, db, 10, 1000)
        self.assertEqual(set(picked), {'c','d'})
        self.assertEqual(discover(db, db, 1, 1000), picked[:1])
        db.execute('INSERT INTO snapshots VALUES (?,0)', (picked[0],))
        self.assertEqual(discover(db, db, 10, 1000), picked[1:])

    def test_pages(self):
        def get(params):
            token = params.get('cursor', '1')
            return dict(data=[dict(token_id=token, condition_id='m', proxy_wallet='a', status='CLOSED')],
                        pagination=dict(has_more=token == '1', next_cursor='2'))
        self.assertFalse(snapshot('a', 1, get)[1])
        rows, complete = snapshot('a', 2, get)
        self.assertTrue(complete)
        self.assertEqual(len(rows), 2)
        with self.assertRaises(ValueError):
            snapshot('b', 2, get)

    def test_partial_future_concentration_and_grouping(self):
        rows = [dict(event_id=str(i), event_slug='nba-game', realized_pnl='1',
                     total_pnl='1', unrealized_pnl='0', status='CLOSED', last_event_at=1)
                for i in range(30)]
        def result(complete=True):
            return next(score('a', 1000, complete, rows))
        self.assertIsNone(result(False)['score'])
        self.assertTrue(result()['eligible'])
        rows.append(rows[0].copy())
        self.assertEqual(result()['events'], 30)
        rows[-1]['last_event_at'] = 2
        self.assertFalse(result()['eligible'])
        rows.pop()
        rows[-1].update(total_pnl='-28', realized_pnl='-28')
        self.assertFalse(result()['eligible'])
