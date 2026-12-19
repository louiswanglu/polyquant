from dataclasses import replace
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from execution import Denied, Limits, OfflineBroker, check_report


class ExecutionTest(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / 'orders.sqlite'
        self.report = Path(tmp.name) / 'replay.json'
        self.payload = dict(schema_version='polyquant.replay.v1', passed=True, reasons=[],
                            strategy='S', strategy_version='v1', as_of_ms=850,
                            oos_passed=True, stress_passed=True, summary=dict(
                                signals=40, filled=40, rejected=0, events=30, windows=3,
                                net_usd='2', stress_net_usd='1', event_mean_usd='0.05'))
        self.report.write_text(json.dumps(self.payload))
        self.limits = Limits('S', self.digest(), 5000, 1500, 2000, 3000, 3, 100, 2, 900, 2000,
                             'v1', 1200)
        self.b = self.open()

    def digest(self):
        return sha256(self.report.read_bytes()).hexdigest()

    def open(self):
        broker = OfflineBroker(self.path, self.limits, self.report)
        self.addCleanup(broker.close)
        return broker

    def submit(self):
        return self.b.submit('a', 'm', 't', 10, 100, 990, 1000)

    def test_partial_cancel_idempotence(self):
        self.assertEqual(self.submit(), self.submit())
        self.assertEqual(self.b.snapshot()['reserved'], 1020)
        with self.assertRaises(Denied):
            self.b.submit('a', 'm', 't', 9, 100, 990, 1000)
        fill = self.b.fill('a', 'x', 4, 90, 1010)
        self.assertEqual(fill['status'], 'PARTIAL')
        self.assertEqual(self.b.fill('a', 'x', 4, 90, 1011), fill)
        with self.assertRaises(Denied):
            self.b.fill('a', 'x', 4, 99, 1011)
        self.assertEqual(self.b.snapshot()['available'], 5000-368-612)
        self.assertEqual(self.b.cancel('a')['status'], 'CANCELLED')
        self.b.cancel('a')
        self.assertEqual(self.b.snapshot()['available'], 5000-368)
        with self.assertRaises(Denied):
            self.b.fill('a', 'y', 1, 90, 1012)

    def test_restart_and_full_fill(self):
        self.submit()
        self.b.fill('a', 'x', 4, 90, 1010)
        self.b.close()
        b = self.open()
        with self.assertRaises(Denied):
            b.fill('a', 'y', 6, 90, 1020)
        b.reconcile(spent=368, reserved=612, positions={'t': 4}, pending={'a': 6})
        for qty, price, ts in [(7, 90, 1020), (6, 101, 1020), (6, 90, 1001)]:
            with self.assertRaises(Denied):
                b.fill('a', 'y', qty, price, ts)
        self.assertEqual(b.fill('a', 'y', 6, 90, 1020)['status'], 'FILLED')
        self.assertEqual(b.snapshot()['reserved'], 0)
        with self.assertRaises(Denied):
            b.cancel('a')

    def test_mismatch_latches_halt(self):
        self.submit()
        with self.assertRaises(Denied):
            self.b.reconcile(spent=0, reserved=0, positions={}, pending={})
        b = self.open()
        with self.assertRaises(Denied):
            b.reconcile(spent=0, reserved=1020, positions={}, pending={'a': 10})
        self.assertEqual(b.snapshot()['halt'], 'statement mismatch')
        b.cancel('a')

    def test_manual_halt(self):
        self.submit()
        self.b.halt('stale feed')
        with self.assertRaises(Denied):
            self.b.fill('a', 'x', 1, 100, 1010)
        self.b.cancel('a')

    def test_caps(self):
        self.submit()
        with self.assertRaisesRegex(Denied, 'token market conflict'):
            self.b.submit('b', 'n', 't', 1, 100, 990, 1000)
        for qty, market in [(16, 'n'), (10, 'm'), (True, 'n')]:
            with self.assertRaises(Denied):
                self.b.submit('b', market, 't2', qty, 100, 990, 1000)
        self.b.submit('b', 'n', 't2', 10, 100, 990, 1000)
        with self.assertRaisesRegex(Denied, 'total cap'):
            self.b.submit('c', 'p', 't3', 10, 100, 990, 1000)
        self.b.submit('c', 'p', 't3', 1, 100, 990, 1000)
        with self.assertRaisesRegex(Denied, 'open cap'):
            self.b.submit('d', 'p', 't4', 1, 100, 990, 1000)
        with self.assertRaises(Denied):
            OfflineBroker(self.path, replace(self.limits, cash=6000), self.report)

    def test_cash_and_expiry(self):
        b = OfflineBroker(':memory:', replace(self.limits, cash=1020), self.report)
        self.addCleanup(b.close)
        b.submit('a', 'm', 't', 10, 100, 1990, 1990)
        with self.assertRaisesRegex(Denied, 'cash'):
            b.submit('b', 'm', 't', 1, 100, 1990, 1995)
        with self.assertRaisesRegex(Denied, 'expired'):
            b.fill('a', 'x', 1, 100, 2000)
        b.cancel('a')
        self.assertEqual(b.snapshot()['available'], 1020)

    def test_evidence_and_freshness(self):
        for signal, now in [(800, 1000), (1001, 1000), (2000, 2000), (890, 890)]:
            with self.assertRaises(Denied):
                self.b.submit('a', 'm', 't', 1, 100, signal, now)
        self.submit()
        with self.assertRaises(Denied):
            self.b.fill('a', 'x', 1, 100, 1091)
        self.report.write_text('{}')
        with self.assertRaises(Denied):
            self.b.fill('a', 'x', 1, 100, 1010)
        with self.assertRaises(Denied):
            check_report(None, self.limits, 1000)
        for change in [dict(passed=False), dict(passed=1), dict(reasons=['fail']),
                       dict(strategy='X'), dict(strategy_version=None), dict(strategy_version='v2'),
                       dict(oos_passed=False), dict(stress_passed=False), dict(as_of_ms=901),
                       dict(summary=dict(self.payload['summary'], stress_net_usd='0')),
                       dict(summary=dict(self.payload['summary'], events=29))]:
            self.report.write_text(json.dumps(self.payload | change))
            with self.assertRaises(Denied):
                check_report(self.report, replace(self.limits, report_sha256=self.digest()), 1000)

    def test_signed_off_but_stale_replay(self):
        with self.assertRaisesRegex(Denied, 'stale report'):
            check_report(self.report, replace(self.limits, max_report_age_ms=149), 1000)
