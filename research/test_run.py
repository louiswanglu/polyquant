import unittest

from run import evidence, experiment, remeasure


class ExperimentTest(unittest.TestCase):
    def test_forward_evidence_pairs_distinct_events_and_days(self):
        trades = [dict(id=str(i), event_id=str(i), ts_ms=(i%3)*86400000, strategy='single',
                       token='1', condition='m', status='filled') for i in range(30)]
        report = dict(trades=trades, reasons=[], passed=True, strategy_version='1')
        paper = [dict(t, status='closed', strategy_version='1', net_usd='1',
                      entry_ms=t['ts_ms']+1, exit_ms=t['ts_ms']+2) for t in trades]
        self.assertFalse(evidence(report, None)['ready_for_review'])
        ok = evidence(report, paper)
        self.assertTrue(ok['ready_for_review'])
        self.assertFalse(ok['live_enabled'])
        self.assertFalse(evidence(report, paper+paper[:1])['ready_for_review'])
        self.assertFalse(evidence(report, paper[:-1])['ready_for_review'])
        paper[0]['token'] = 'wrong'
        self.assertEqual(evidence(report, paper)['paired_events'], 29)
        for t, row in zip(trades, paper):
            row['token'] = t['token']
            row['ts_ms'] = t['ts_ms'] = 0
        self.assertIn('need_3_paired_utc_days', evidence(report, paper)['reasons'])

    def test_freeze_and_isolation(self):
        args = ['single', b'pool', None, 10, '0.005']
        original = experiment(*args)
        self.assertEqual(original, experiment(*args[:-1], '0.0050'))
        for i, replacement in enumerate(['consensus', b'other', b'{}', 20, '0.006']):
            changed = args.copy()
            changed[i] = replacement
            self.assertNotEqual(original['experiment_id'], experiment(*changed)['experiment_id'])
        self.assertNotEqual(experiment(*args[:-1], None), experiment(*args[:-1], '0'))

    def test_invalid_cost(self):
        for fee in ('-1', 'NaN', 'Infinity', '2'):
            with self.assertRaises(ValueError):
                experiment('single', b'pool', None, 10, fee)

    def test_remeasure_extends_without_mutating(self):
        original = experiment('single', b'pool', None, 10, '0.005')
        extended = remeasure(original, ('forward', 'books'), source='test')
        self.assertEqual(set(extended['config']['modules']) - set(original['config']['modules']),
                         {'forward', 'books'})
        self.assertNotIn('forward', original['config']['modules'])
        self.assertNotIn('source', original['config'])
        self.assertEqual(extended['config']['source'], 'test')
        self.assertNotEqual(original['experiment_id'], extended['experiment_id'])
