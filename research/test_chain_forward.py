import json
import sqlite3
import unittest

from chain_forward import candidates, configuration


class ChainForwardTest(unittest.TestCase):
    def test_configuration_pins_chain_modules(self):
        config = configuration(b'pool')
        self.assertEqual(config['config']['strategy'], 'polygon_consensus')
        self.assertEqual(config['config']['source'], 'polygon_shadow')
        for name in ('chain_screen', 'chain_forward', 'forward', 'polygon', 'books',
                     'observe', 'run', 'settlement'):
            self.assertIn(name, config['config']['modules'])

    def test_verified_only_and_separate_experiment(self):
        db = sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        db.executescript('''CREATE TABLE matches(height,block_hash,seen_ms,ts,wallet,token,side,price,size,tx,idx);
            CREATE TABLE verified_blocks(height,hash,seen_ms);
            CREATE TABLE markets(token,condition,observed_ms,category,event_id,payout);
            INSERT INTO verified_blocks VALUES (1,'a',101000);
            INSERT INTO matches VALUES (1,'a',100000,100,'w','1','BUY','0.5','1','t',1),
                (1,'fork',100000,100,'x','1','BUY','0.5','1','u',2);
            INSERT INTO markets VALUES ('1','c',100000,'sports','event',NULL);''')
        pool = [dict(wallet=w,category='sports',train_end_ms=90000,train_events=[],eligible=True) for w in 'wx']
        self.assertFalse(candidates(db,db,pool,99000))
        db.execute("UPDATE matches SET block_hash='a'")
        self.assertFalse(candidates(db,db,pool,101000))
        row, = candidates(db,db,pool,99000)
        signal = json.loads(row)
        self.assertEqual(signal['strategy'],'polygon_consensus')
        self.assertTrue(signal['id'].startswith('polygon:'))
        self.assertEqual(signal['ts_ms'],101000)
