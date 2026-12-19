import unittest
from decimal import Decimal as D

from markout import report, vwap


class MarkoutTest(unittest.TestCase):
    def setUp(self):
        self.levels = [{'price': '0.5', 'size': '2'}, {'price': '0.4', 'size': '1'}]
        trade = dict(side='BUY', token_id='a', condition_id='m', timestamp=1, price='0.3')
        self.rows = [dict(kind='trades', payload=dict(data=[trade]), received_ms=1100),
                     dict(kind='signal', index=0),
                     dict(kind='entry', request_ms=1110, received_ms=1200,
                          payload=dict(asset_id='a', market='m', asks=self.levels)),
                     dict(kind='exit', request_ms=2200, received_ms=2300,
                          payload=dict(asset_id='a', market='m', bids=[{'price':'0.42', 'size':'2'}]))]

    def test_depth(self):
        self.assertEqual(vwap(self.levels, D(2)), D('0.45'))
        self.assertEqual(vwap(self.levels[::-1], D(2), sell=True), D('0.5'))
        for qty in ('0', '4', 'NaN'):
            with self.assertRaises(ValueError):
                vwap(self.levels, D(qty))

    def test_cost_and_time(self):
        self.assertNotIn('estimated_net_per_share', report(self.rows, D(2), None))
        result = report(self.rows, D(2), D('0.01'))
        self.assertEqual(result['estimated_net_per_share'], D('-0.04'))
        self.assertEqual(result['hold_ms'], 1100)

    def test_reject_bad_pairs(self):
        with self.assertRaises(ValueError):
            report(self.rows[:-1], D(1), None)
        self.rows[-1]['payload']['market'] = 'other'
        with self.assertRaises(ValueError):
            report(self.rows, D(1), None)
