import unittest

from signals import generate


def fill(w, ts=100, token='1', side='BUY', amount='1', market='m'):
    return (ts*1000, ts, w, market, token, side, '0.5', amount, w+market)


def run(rows, clusters=None):
    scores = [dict(wallet=w, eligible=True, category='sports', train_end_ms=90000,
                   train_events=['old']) for w in 'abc']
    return list(generate(rows, scores, lambda c, t, n: ('sports', c, None, 0), clusters or {}))


class SignalTest(unittest.TestCase):
    def test_audit_conserves_all_rows(self):
        audit = {}
        scores = [dict(wallet='a', eligible=True, category='sports', train_end_ms=90000, train_events=[])]
        rows = [fill('a', 89), fill('a', 100), fill('a', 101), (200000, *fill('a', 102)[1:])]
        def lookup(c, t, now):
            return None if now == 100000 else ('sports', c, None, 0)
        self.assertEqual(len(list(generate(rows, scores, lookup, {}, audit=audit))), 1)
        self.assertEqual(audit['rows'], len(rows))
        self.assertEqual(audit['outcomes'], dict(pre_training=1, metadata_unavailable=1,
                                                accepted_buy=1, stale_or_future=1))
        self.assertEqual(audit['signals'], {'single': 1})

    def test_consensus_and_veto(self):
        pair = [fill('a'), fill('b')]
        self.assertEqual([s['strategy'] for s in run(pair)], ['single', 'consensus'])
        self.assertEqual(len(run(pair, {'a':'g','b':'g'})), 1)
        self.assertEqual(len(run(pair+[fill('b', side='SELL')])), 1)
        self.assertEqual(len(run(pair+[fill('b', token='2')])), 1)
        self.assertEqual(len(run([fill('a'), fill('b', 701)])), 1)

    def test_causal_and_stale(self):
        self.assertFalse(run([fill('a', 90), fill('a', market='old')]))
        self.assertFalse(run([(200000, *fill('a')[1:])]))

    def test_large_order(self):
        prior = [fill('a', 100+i, market=str(i)) for i in range(10)]
        self.assertEqual(run(prior+[fill('a', 110, amount='3')])[-1]['strategy'], 'abnormal')
