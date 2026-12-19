import sqlite3
import unittest

from chain_screen import screen


class ShadowTest(unittest.TestCase):
    def test_visibility_verified_hash_and_ambiguity(self):
        db = sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        db.executescript('''CREATE TABLE matches(height,block_hash,seen_ms,ts,wallet,token,side,price,size,tx,idx);
            CREATE TABLE verified_blocks(height,hash,seen_ms);
            CREATE TABLE markets(token,condition,observed_ms,category,event_id,payout);
            INSERT INTO verified_blocks VALUES (1,'a',101000);
            INSERT INTO matches VALUES (1,'a',100000,100,'w','1','BUY','0.5','1','t',1),
                (1,'fork',100000,100,'w','1','BUY','0.5','1','u',2),
                (2,'unknown',100000,100,'w','1','BUY','0.5','1','v',3);
            INSERT INTO markets VALUES ('1','c',101001,'sports','event',NULL);''')
        scores = [dict(wallet='w',category='sports',train_end_ms=90000,train_events=[],eligible=True)]
        def result():
            return screen(db, db, scores, {})
        self.assertEqual(result()['verified_candidate_rows'], 1)
        self.assertEqual(result()['unmapped'], 1)
        db.execute('UPDATE markets SET observed_ms=101000')
        self.assertEqual(result()['screening']['signals'], {'single': 1})
        db.execute("INSERT INTO markets SELECT token,'other',observed_ms,category,event_id,payout FROM markets")
        self.assertEqual(result()['ambiguous'], 1)
        db.execute("DELETE FROM markets WHERE condition='other'")
        db.execute('UPDATE verified_blocks SET seen_ms=160001')
        self.assertEqual(result()['screening']['outcomes'], {'stale_or_future': 1})
