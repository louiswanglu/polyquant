from decimal import Decimal as D
import unittest

from feed_pairs import compare, compatible


class PairTest(unittest.TestCase):
    def test_only_identical_cohorts_are_comparable(self):
        base = dict(scores_sha256='s', clusters_sha256=None, shares=10, hold_seconds=30,
                    fee_bps=10, paper_fee='0.005')
        self.assertTrue(compatible(base, dict(base)))
        for key, value in [('scores_sha256','t'),('clusters_sha256','x'),('shares',20),
                           ('hold_seconds',60),('fee_bps',20),('paper_fee','0.006')]:
            self.assertFalse(compatible(base, dict(base, **{key: value})))

    def test_terms_and_unknown_cost(self):
        row = dict(ts_ms=20, exit_ms=40, event_id='e', condition='m', token='1', shares='10',
                   hold_seconds=30, status='closed', fee_per_share='0.005', net='0.4')
        def price(r):
            return dict(estimated_net_usd=D(r['net']),
                        stress_net_usd=None if r.get('no_stress') else D(r['net'])-1)
        different = dict(row, fee_per_share='0.006')
        self.assertEqual(compare([row], [different], 10, 40, price)['counts'],
                         {'different_terms': 1})
        unknown = dict(row, token='3', no_stress=True)
        self.assertEqual(compare([unknown], [dict(row, token='3')], 10, 40, price)['counts'],
                         {'unknown_cost': 1})
        never_exited = dict(row, token='4', status='open', exit_ms=None)
        self.assertEqual(compare([never_exited], [dict(row, token='4')], 10, 40, price)['counts'],
                         {'incomplete': 1})

    def test_window_direction_and_missing(self):
        a=dict(ts_ms=20,exit_ms=40,event_id='e',condition='m',token='1',shares='10',
               hold_seconds=30,status='closed',net='0.4')
        b=dict(a,ts_ms=15,net='0.7')
        def price(r):
            return dict(estimated_net_usd=D(r['net']),stress_net_usd=D(r['net'])-1)
        result=compare([a,dict(a,token='2')],[b],10,40,price)
        self.assertEqual(result['counts'],{'api_only':1,'matched':1})
        self.assertEqual(result['pairs'][0]['chain_lead_ms'],5)
        self.assertEqual(result['chain_minus_api_usd'],D('0.3'))
        self.assertIsNone(compare([a],[b],15,40,price)['chain_minus_api_usd'])
        self.assertEqual(compare([a],[b],10,39,price)['counts'],{'incomplete':1})
        self.assertEqual(compare([a,a],[b],10,40,price)['counts'],{'ambiguous':1})
