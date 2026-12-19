import sqlite3
import unittest

from markets import init, visible
from prefetch import prefetch, slugs


class PreFetchTest(unittest.TestCase):
    def test_no_lookahead_or_rewrite(self):
        db = sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        init(db)
        self.assertEqual(len(slugs(901)), 12)
        c = '0x'+'a'*64
        market = dict(conditionId=c, slug='btc-updown-5m-1200', closed=False,
                      clobTokenIds=['1','2'], outcomes=['Up','Down'], events=[{'id':'e'}])
        for seen in [901100, 901200]:
            prefetch(db, 901, lambda _: ([market], seen))
        self.assertIsNone(visible(db, c,'1',901099))
        self.assertEqual(visible(db, c,'2',901200), ('crypto','e',None,901100))
        for invalid in [dict(market, closed=True), dict(market, slug='btc-updown-5m-600'),
                        dict(market, events=[]), dict(market, clobTokenIds=['1','1'])]:
            with self.assertRaises(ValueError):
                prefetch(db,901,lambda _: ([invalid],901300))
        self.assertEqual(db.execute('SELECT count(*) FROM markets').fetchone()[0],2)
