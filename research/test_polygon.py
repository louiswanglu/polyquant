import sqlite3
import unittest

from polygon import EXCHANGE, MATCH, advance, batch_headers, capture, checkpoint, compare, decode


def event(side=0):
    amounts = [500000, 1000000] if not side else [1000000, 500000]
    return dict(address=EXCHANGE, removed=False, topics=[MATCH, '0x'+'1'*64, '0x'+'0'*24+'a'*40],
                data='0x'+''.join(f'{n:064x}' for n in [side, 2**240, *amounts]),
                transactionHash='0x'+'2'*64, logIndex='0x1', blockHash='0x'+'3'*64,
                blockNumber='0x10', blockTimestamp='0x100')


class PolygonTest(unittest.TestCase):
    def test_batch_order_missing_and_duplicate_ids(self):
        a = dict(id=4, result={'number': '0x4'})
        b = dict(id=5, result={'number': '0x5'})
        self.assertEqual(batch_headers(4, 5, lambda _: [b,a])[4], a['result'])
        for replies in ([a], [a,a], [a,dict(b,error='bad')], [a,dict(b,id=6)]):
            with self.assertRaises(ValueError):
                batch_headers(4, 5, lambda _: replies)

    def setUp(self):
        self.db = sqlite3.connect(':memory:')
        self.addCleanup(self.db.close)
        self.db.executescript("ATTACH ':memory:' AS archive; CREATE TABLE archive.trades(tx,wallet,token,side,price,size,first_seen_ms);")

    def test_decode_both_sides(self):
        for n, side in enumerate(('BUY','SELL')):
            self.assertEqual(decode(event(n))[3:7], (str(2**240), side, '0.5','1'))
        for bad in [event(2), dict(event(), removed=True), dict(event(), data='0x12')]:
            with self.assertRaises(ValueError):
                decode(bad)

    def test_resume_empty_block_and_reject_fork(self):
        head = 19
        parent = '0x'+'1'*64
        logs = [event()]
        def fetch(method, params):
            if method == 'eth_blockNumber':
                return hex(head)
            if method == 'eth_getLogs':
                return logs
            return dict(hash='0x'+'3'*64, parentHash=parent, number=params[0], timestamp='0x100')
        self.assertEqual(advance(self.db, 1, fetch)['inserted'], 1)
        self.assertIsNone(advance(self.db, 1, fetch))
        head = 20
        with self.assertRaisesRegex(ValueError, 'broken header'):
            advance(self.db, 1, fetch)
        parent = '0x'+'3'*64
        logs = [dict(event(), blockNumber='0x11', blockHash='0x'+'4'*64)]
        with self.assertRaisesRegex(ValueError, 'event does not match'):
            advance(self.db, 1, fetch)
        self.assertEqual(checkpoint(self.db)[0], 16)
        logs = []
        self.assertEqual(advance(self.db, 1, fetch)['start'], 17)
        self.assertEqual(checkpoint(self.db)[0], 17)

    def test_duplicate_ambiguous_and_rollback(self):
        def batch(*events):
            return capture(self.db, 16, 16, lambda method, params: events)
        with self.assertRaises(ValueError):
            batch(event(), event(2))
        self.assertEqual(batch(event(), event()), 1)
        tx, _, wallet, token, side, *_ = decode(event())
        self.db.execute('INSERT INTO archive.trades VALUES(?,?,?,?,?,?,?)', (tx,wallet,token,side,'0.5','1',1))
        self.assertEqual(compare(self.db)['matched'], 1)
        self.db.execute('UPDATE archive.trades SET size=2')
        self.assertEqual(compare(self.db)['mismatches'], 1)
        batch(dict(event(), logIndex='0x2'))
        self.assertEqual(compare(self.db)['ambiguous'], 1)
        self.assertEqual(compare(self.db)['matched'], 0)
        with self.assertRaises(ValueError):
            batch(dict(event(), blockHash='0x'+'4'*64))
