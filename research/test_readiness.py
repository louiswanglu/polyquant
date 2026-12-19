from decimal import Decimal as D
import unittest

from readiness import review


class ReviewTest(unittest.TestCase):
    def test_market_cost_gate_cannot_be_overridden_by_flat_fee_pass(self):
        trades, paper = [], []
        for i in range(30):
            ts = (i+1)*86400000
            common = dict(id=str(i), event_id=str(i), strategy='consensus', category='sports',
                          token='1', condition='c', ts_ms=ts, train_end_ms=1,
                          entry_ms=ts+1000, exit_ms=ts+31000, gross_usd='1')
            trades.append(dict(common, status='filled', entry_vwap='0.5', exit_vwap='0.6',
                               fee_usd='0.011', net_usd='0.989'))
            paper.append(dict(common, strategy_version='v', status='closed', shares='10',
                              entry_price='0.5', exit_price='0.6', fee_per_share='0.005',
                              fee_usd='0.05', net_usd='0.95'))
        report = dict(strategy='consensus', strategy_version='v', trades=trades, passed=True,
                      reasons=[], config=dict(shares='10',fee_bps='10'))
        costs = dict(estimated_net_usd=D('0.1'), stress_net_usd=D('-0.8'))
        result = review(report,paper,lambda r: costs)
        self.assertEqual(result['reasons'], ['nonpositive_stress_net_usd'])
        self.assertFalse(result['ready_for_review'])
        costs['stress_net_usd'] = D('0.05')
        self.assertTrue(review(report,paper,lambda r: costs)['ready_for_review'])
        costs['estimated_net_usd'] = None
        self.assertIn('missing_market_fee_evidence', review(report,paper,lambda r: costs)['reasons'])
