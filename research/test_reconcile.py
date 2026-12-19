import unittest
from decimal import Decimal as D
from reconcile import reconcile


class ReconcileTest(unittest.TestCase):
    def setUp(self):
        base = dict(id='i', strategy='single', token='1', condition='c', event_id='e',
                    ts_ms=1000, train_end_ms=1, category='crypto', entry_ms=2000, exit_ms=32000)
        self.paper = dict(base, status='closed', strategy_version='v', shares='10', entry_price='0.91',
                          exit_price='0.855', gross_usd='-0.55', fee_per_share='0.005',
                          fee_usd='0.05', net_usd='-0.60')
        self.report = dict(strategy_version='v', config=dict(shares='10',fee_bps='10'), trades=[
            dict(base, status='filled',entry_vwap='0.91',exit_vwap='0.855',gross_usd='-0.55',
                 fee_usd='0.01765',net_usd='-0.56765')])

    def test_cost_and_timing(self):
        row = reconcile(self.report,[self.paper])['differences'][0]
        self.assertEqual(row['reason'], 'fee_only')
        self.assertEqual(row['net_difference_usd'], D('-0.03235'))
        self.paper['entry_ms'] += 1
        self.assertEqual(reconcile(self.report,[self.paper])['counts'], {'time_difference':1})

    def test_conflicts_and_partial(self):
        for changes, code in [({'token':'2'},'identity_mismatch'),({'shares':'11'},'quantity_mismatch'),
                              ({'fee_usd':'0'},'accounting_mismatch'),({'status':'open'},'open/filled')]:
            self.assertEqual(reconcile(self.report,[dict(self.paper,**changes)])['counts'], {code:1})
        with self.assertRaises(ValueError):
            reconcile(self.report,[self.paper,self.paper])
