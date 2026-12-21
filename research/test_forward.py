import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest

from forward import configuration, cycle


class ForwardTest(unittest.TestCase):
    def test_equal_enrollment_timestamp_is_not_forward(self):
        with TemporaryDirectory() as tmp:
            db = sqlite3.connect(':memory:')
            self.addCleanup(db.close)
            lines = [json.dumps(dict(id='a', ts_ms=100, strategy='single', strategy_version='0.5.0',
                                     condition='c', token='1', event_id='e', category='crypto',
                                     train_end_ms=1))]
            def fetch(token, market):
                self.fail('unexpected book request')
            result = cycle(db, Path(tmp), lines, 100, fetch, lambda: 5000)
            self.assertEqual(result['signals'], 0)
            self.assertEqual(db.execute('SELECT count(*) FROM paper').fetchone()[0], 0)

    def test_configuration_covers_forward_and_books(self):
        config = configuration('single', b'pool')
        for name in ('forward', 'books', 'observe', 'run'):
            self.assertIn(name, config['config']['modules'])
        self.assertEqual(config['config']['strategy'], 'single')

    def test_enrollment_delay_recovery_and_replay(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp)
            db = sqlite3.connect(':memory:')
            self.addCleanup(db.close)
            lines = [json.dumps(dict(id=str(i), ts_ms=ts, strategy=name, strategy_version='0.5.0',
                        condition='c', token='1', event_id='e', category='crypto', train_end_ms=1))
                     for i, (ts, name) in enumerate([(99,'single'),(100,'consensus'),(101,'single')])]
            calls = []
            def fetch(token, market):
                calls.append(now)
                return dict(request_ms=now, received_ms=now, payload=dict(asset_id=token,
                    market=market, timestamp=str(now), asks=[dict(price='0.6',size='10')],
                    bids=[dict(price='0.5',size='10')]))
            for now in (1100,1101,1102,31101,31102):
                result = cycle(db,path,lines,100,fetch,lambda: now)
            self.assertEqual(calls,[1101,31101])
            self.assertEqual(result['paired_fills'],1)
            self.assertEqual(result['paper_net_usd'],'-1.050')
            self.assertFalse(result['ready_for_review'])

    def test_consensus_skips_pre_enrollment_and_control(self):
        with TemporaryDirectory() as tmp:
            db = sqlite3.connect(':memory:')
            self.addCleanup(db.close)
            lines = [json.dumps(dict(id=str(i), ts_ms=ts, strategy=name, strategy_version='0.5.0',
                        condition='c', token='1', event_id='e', category='crypto', train_end_ms=1))
                     for i,(ts,name) in enumerate([(99,'consensus'),(100,'single'),(101,'consensus')])]
            def fetch(token, market):
                return dict(request_ms=now, received_ms=now, payload=dict(asset_id=token,
                    market=market, timestamp=str(now), asks=[dict(price='0.6',size='10')],
                    bids=[dict(price='0.5',size='10')]))
            for now in (1101,31101):
                result = cycle(db,Path(tmp),lines,100,fetch,lambda: now,strategy='consensus')
            self.assertEqual(result['paired_fills'], 1)
            self.assertEqual(db.execute('SELECT id FROM paper').fetchall(), [('2',)])
            self.assertEqual(result['strategy'], 'consensus')
