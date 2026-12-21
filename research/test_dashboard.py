from html.parser import HTMLParser
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest

from dashboard import render


class Tags(HTMLParser):
    def __init__(self):
        super().__init__()
        self.tags = []

    def handle_starttag(self, tag, attrs):
        self.tags.append(tag)


class DashboardTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def save(self, name, *items):
        path = self.root / name
        path.write_text('\n'.join(json.dumps(item) for item in items), encoding='utf-8')
        return path

    def test_missing_and_empty(self):
        db = self.root / 'empty.sqlite'
        self.assertEqual(render(db).count('未提供数据 · 未知'), 5)
        self.assertFalse(db.exists())
        conn = sqlite3.connect(db)
        conn.execute('CREATE TABLE trades(wallet,token,ts)')
        conn.close()
        blank = self.save('empty')
        page = render(db, blank, blank, blank, self.save('report', {}))
        self.assertIn('覆盖时间 · 未知', page)
        self.assertIn('已平仓净收益</dt><dd>未知', page)
        self.assertIn('研究门槛</dt><dd>未知', page)
        self.assertNotIn('$0.00', page)

    def test_escape_all_sources(self):
        attack = '<script>alert(1)</script><img src=x onerror="1">&'
        wallet = self.save('wallet', dict(wallet=attack, turnover_usd='99.9'))
        signal = self.save('signal', dict(strategy=attack, wallets=['a', 'b']))
        paper = self.save('paper', dict(reason=attack, status='rejected'))
        replay = self.save('replay', dict(passed=False, reasons=[attack],
                           summary=dict(rejections={attack: 1}, fill_rate=0.75, stress_net_usd='-2')))
        page = render(None, wallet, signal, paper, replay)
        parser = Tags()
        parser.feed(page)
        self.assertFalse({'script', 'img', 'iframe'} & set(parser.tags))
        self.assertEqual(page.count('&lt;script&gt;'), 5)
        self.assertIn('75.0%', page)
        self.assertIn('$-2.00', page)
        self.assertIn('未通过', page)

    def test_buckets_order_and_partial_results(self):
        db = self.root / 'trades.sqlite'
        conn = sqlite3.connect(db)
        conn.execute('CREATE TABLE trades(wallet,token,ts)')
        conn.executemany('INSERT INTO trades VALUES(?,?,?)', [('A', 'y', 1), ('a', 'n', 3)])
        conn.commit()
        conn.close()
        candidates = [dict(wallet=f'id-{i:02}', turnover_usd=str(i)) for i in range(11)]
        path = self.save('wallet', *candidates)
        closed = [dict(status='closed', net_usd=v) for v in ('1.20', '-0.15')]
        paper = self.save('paper', *closed, dict(status='open', net_usd='100'))
        page = render(db, path, paper_path=paper)
        self.assertIn('独立钱包</dt><dd>1', page)
        self.assertEqual(page.count('<i title='), 3)
        self.assertNotIn('id-00', page)
        self.assertLess(page.index('id-10'), page.index('id-09'))
        self.assertIn('已平仓净收益</dt><dd>$1.05', page)
        partial = self.save('partial', *closed, dict(status='closed'))
        self.assertIn('已平仓净收益</dt><dd>未知', render(paper_path=partial))

    def test_malformed(self):
        with self.assertRaises(ValueError):
            render(signals_path=self.save('signal', []))

    def test_settled_unfilled_is_named_not_unknown(self):
        paper = self.save('paper', dict(status='settled_unfilled'))
        page = render(paper_path=paper)
        self.assertIn('已结算未成交</dt><dd>1', page)
        self.assertNotIn('未知状态', page)
