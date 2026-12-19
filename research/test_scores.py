import unittest

from positions import snapshot
from scores import score


class ScoreTests(unittest.TestCase):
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
