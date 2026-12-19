import sqlite3
import unittest
from feed_latency import latency


class FeedTest(unittest.TestCase):
    def test_only_unique_confirmed_matches(self):
        db = sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        db.executescript('''ATTACH ':memory:' AS archive;
            CREATE TABLE verified_blocks(height,hash,seen_ms);
            INSERT INTO verified_blocks VALUES(1,'h',5000);
            CREATE TABLE matches(wallet,tx,token,side,ts,size,price,seen_ms,height,block_hash);
            CREATE TABLE archive.trades(wallet,tx,token,side,ts,size,price,first_seen_ms);''')
        db.executemany("INSERT INTO matches VALUES ('w',?,'t','BUY',1,'3','0.3',2000,1,'h')",
                       [(i,) for i in range(5)])
        db.executemany("INSERT INTO archive.trades VALUES ('w',?,'t','BUY',1,?,'0.3',?)",
                       [(0,'3',70000),(1,'3',3000),(2,'4',4000),(3,'3',8000),(3,'3',9000)])
        pool = [dict(wallet='W',train_end_ms=999,eligible=True)]
        report = latency(db,pool)
        self.assertEqual(report['matched'],2)
        self.assertEqual(report['median_api_minus_chain_ms'],31500)
        self.assertEqual(report['api_within_60s'],1)
        self.assertEqual(report['outcomes'],dict(chain_first=1,api_first=1,mismatch=1,ambiguous=1,api_not_observed=1))
        pool[0]['train_end_ms'] = 1000
        self.assertIsNone(latency(db,pool)['median_api_age_ms'])
