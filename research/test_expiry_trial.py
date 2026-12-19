from decimal import Decimal as D
import unittest

from expiry_trial import compare


class TrialTest(unittest.TestCase):
    def test_future_only_and_incomplete(self):
        def price(r):
            return dict(estimated_net_usd=D(r['net_usd']),stress_net_usd=D(r['net_usd'])-1)
        def result():
            return compare(rows,100,lambda r:r['label'],price)
        rows = [dict(ts_ms=100)]
        self.assertIsNone(result()['filtered_minus_baseline']['estimated_net_usd'])
        row = dict(ts_ms=101, strategy='single',status='closed',event_id='e',condition='c',
                   token='t',exit_ms=300,net_usd='-2',label='60-120s')
        rows.append(row)
        self.assertEqual(result()['filtered_minus_baseline']['estimated_net_usd'],2)
        rows.append(dict(row,ts_ms=102,label='over_120s',net_usd='3'))
        self.assertEqual(result()['signals'],2)
        self.assertEqual(result()['kept'],1)
        self.assertEqual(result()['filtered_minus_baseline']['stress_net_usd'],3)
        rows.append(dict(row,ts_ms=103,status='open',label='unknown'))
        self.assertIsNone(result()['filtered_minus_baseline']['stress_net_usd'])
