from decimal import Decimal as D
import unittest

from feed_pairs import compare


class PairTest(unittest.TestCase):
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
