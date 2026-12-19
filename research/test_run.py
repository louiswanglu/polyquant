import unittest

from run import experiment


class ExperimentTest(unittest.TestCase):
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
