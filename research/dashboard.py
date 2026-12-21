"""Build a standalone, read-only Chinese HTML research snapshot."""

import argparse
from collections import Counter
from contextlib import closing
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from heapq import nlargest
from html import escape
import json
from pathlib import Path
import sqlite3


UNKNOWN = '未知'
STYLE = '''
*{box-sizing:border-box}body{margin:auto;padding:32px 4%;max-width:1300px;background:#f4f6fa;
color:#162843;font:15px/1.6 system-ui,sans-serif;font-variant-numeric:tabular-nums}
header{background:#122843;color:white;padding:26px 30px;border-radius:18px}
h1,h2,p{margin:0}h1{font-size:28px}h2{font-size:19px}header small{color:#79e2cb;letter-spacing:2px}
header p{color:#d6e0ee}section{margin-top:18px;padding:22px;border:1px solid #dee4ef;
background:white;border-radius:16px}section p,footer{margin-top:10px;color:#50647e;overflow-wrap:anywhere}
dl{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:10px;margin:14px 0}
dl div{background:#f0f7f8;border-radius:10px;padding:12px}dt{font-size:13px;color:#41576d}
dd{margin:0;color:#00675e;font-size:21px;font-weight:650;overflow-wrap:anywhere}
.scroll{overflow-x:auto;margin-top:12px}table{border-collapse:collapse;width:100%;white-space:nowrap}
th,td{text-align:left;padding:9px 12px;border-bottom:1px solid #e5eaf2}th{color:#485d76;background:#f5f7fa}
tr:hover{background:#f4faf9}.chart{display:flex;align-items:end;gap:4px;height:90px;margin:14px 0 0}
.chart i{background:#16877e;flex:1;border-radius:3px 3px 0 0}.chart i:hover{background:#e19237}
@media(max-width:600px){body{padding:12px}section,header{padding:14px}h1{font-size:23px}}
'''


def text(value):
    return escape(str(value)) if value is not None and value != '' else UNKNOWN


def number(value):
    try:
        n = Decimal(str(value))
        if n.is_finite() and -100 <= n.adjusted() <= 100:
            return n
    except InvalidOperation:
        pass
    return None


def usd(value):
    n = number(value)
    return f'${n:,.2f}' if n is not None else UNKNOWN


def stamp(ms):
    try:
        return datetime.fromtimestamp(int(ms) / 1000, timezone.utc).strftime('%Y-%m-%d %H:%M:%S')
    except (ValueError, TypeError, OSError, OverflowError):
        return UNKNOWN


def cards(items):
    return '<dl>' + ''.join(f'<div><dt>{k}</dt><dd>{text(v)}</dd></div>'
                           for k, v in items.items()) + '</dl>'


def table(labels, rows):
    header = ''.join(f'<th>{label}</th>' for label in labels)
    body = ''.join('<tr>' + ''.join(f'<td>{text(v)}</td>' for v in row) + '</tr>' for row in rows)
    if not body:
        return '<p>暂无记录</p>'
    return f'<div class="scroll"><table><thead><tr>{header}</tr></thead><tbody>{body}</tbody></table></div>'


def trades(path):
    with closing(sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True)) as db:
        db.execute('BEGIN')
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='trades'").fetchone():
            return '<p>未找到成交表 · 未知</p>'
        # Separate aggregates let SQLite use its indexes for each count/min/max.
        # One combined count(DISTINCT token) scan of a multi-GB archive is slow.
        count = db.execute('SELECT count(*) FROM trades').fetchone()[0]
        wallets = db.execute('SELECT count(DISTINCT lower(wallet)) FROM trades').fetchone()[0]
        tokens = db.execute('SELECT count(*) FROM (SELECT DISTINCT token FROM trades)').fetchone()[0]
        start, end = db.execute('SELECT min(ts), max(ts) FROM trades').fetchone()
        summary = cards({'成交笔数': f'{count:,}', '独立钱包': f'{wallets:,}', '资产数': f'{tokens:,}'})
        if start is None or end is None:
            return summary + '<p>覆盖时间 · 未知</p>'
        width = (end - start) // 24 + 1
        bins = dict(db.execute('SELECT (ts - ?) / ? AS bucket, count(*) FROM trades GROUP BY bucket',
                               (start, width)))
    peak = max(bins.values())
    bars = []
    for i in range((end - start) // width + 1):
        n = bins.get(i, 0)
        title = f'{stamp((start + i * width) * 1000)} 起 · {n:,} 笔'
        bars.append(f'<i title="{title}" style="height:{100*n/peak:.2f}%"></i>')
    return (summary + f'<p>{stamp(start*1000)} 至 {stamp(end*1000)} · 每 {width} 秒成交笔数 · 峰值 {peak:,}</p>'
            + '<div class="chart">' + ''.join(bars) + '</div>')


def records(path):
    with path.open(encoding='utf-8') as stream:
        for i, line in enumerate(stream, 1):
            if not line.strip():
                continue
            row = json.loads(line, parse_float=Decimal)
            if not isinstance(row, dict):
                raise ValueError(f'{path}:{i}: expected JSON object')
            yield row


def ranking(rows, field):
    def key(row):
        n = number(row.get(field))
        return n if n is not None else Decimal('-Infinity')
    return nlargest(10, rows, key=key)


def wallets(path):
    top = ranking(records(path), 'turnover_usd')
    return '<p>按成交额取前 10 名，不代表盈利能力。净现金流不等于利润。</p>' + table(
        ['钱包', '成交笔数', '市场数', '成交额', '净现金流', '利润', '观测截止'],
        ((r.get('wallet'), r.get('trades'), r.get('markets'), usd(r.get('turnover_usd')),
          usd(r.get('cash_flow_usd')), usd(r.get('pnl_usd')), stamp(r.get('as_of_ms'))) for r in top))


def signals(path):
    top = ranking(records(path), 'ts_ms')
    return table(['信号时间', '策略', '分类', '钱包数', '事件', '信号 ID', '市场', '资产'],
                 ((stamp(r.get('ts_ms')), r.get('strategy'), r.get('category'),
                   len(r['wallets']) if isinstance(r.get('wallets'), list) else None,
                   r.get('event_id'), r.get('id'), r.get('condition'), r.get('token')) for r in top))


def paper(path):
    counts = Counter()
    net = Decimal(0)

    def observed():
        nonlocal net
        for row in records(path):
            status = row.get('status')
            counts[status] += 1
            if status == 'closed' and net is not None:
                amount = number(row.get('net_usd'))
                net = net + amount if amount is not None else None
            yield row

    top = ranking(observed(), 'ts_ms')
    labels = {'open': '持仓', 'closed': '已平仓', 'rejected': '已拒绝',
              'settled_unfilled': '已结算未成交'}
    summary = {label: counts[status] for status, label in labels.items()}
    if set(counts) - set(labels):
        summary['未知状态'] = sum(n for status, n in counts.items() if status not in labels)
    summary['已平仓净收益'] = usd(net) if counts['closed'] else UNKNOWN
    return cards(summary) + table(['信号 ID', '状态', '入场时间', '退出时间', '净收益', '原因'],
        ((r.get('id'), labels.get(r.get('status'), UNKNOWN), stamp(r.get('entry_ms')),
          stamp(r.get('exit_ms')), usd(r.get('net_usd')) if r.get('status') == 'closed' else None,
          r.get('reason')) for r in top))


def replay(path):
    report = json.loads(path.read_text(encoding='utf-8'), parse_float=Decimal)
    if not isinstance(report, dict) or not isinstance(report.get('summary') or {}, dict):
        raise ValueError('expected replay report object with summary')
    s = report.get('summary') or {}
    passed = report.get('passed')
    verdict = ('通过' if passed else '未通过') if isinstance(passed, bool) else UNKNOWN
    rate = number(s.get('fill_rate'))
    metrics = cards({'研究门槛': verdict, '窗口数': s.get('windows'), '事件数': s.get('events'),
                     '信号数': s.get('signals'), '成交数': s.get('filled'), '拒绝数': s.get('rejected'),
                     '成交率': f'{rate:.1%}' if rate is not None else UNKNOWN,
                     '净收益': usd(s.get('net_usd')), '压力净收益': usd(s.get('stress_net_usd')),
                     '事件平均净收益': usd(s.get('event_mean_usd'))})
    reasons = report.get('reasons') or []
    if reasons:
        metrics += '<p>门槛说明：' + '；'.join(map(text, reasons)) + '</p>'
    if s.get('rejections'):
        metrics += table(['拒绝原因', '次数'], s['rejections'].items())
    return metrics


def render(db=None, wallets_path=None, signals_path=None, paper_path=None, replay_path=None):
    sections = []
    for title, path, builder in [('成交覆盖', db, trades), ('钱包画像', wallets_path, wallets),
                                 ('最新信号 · 至多 10 条', signals_path, signals),
                                 ('模拟交易', paper_path, paper), ('样本外回测', replay_path, replay)]:
        body = builder(path) if path and path.is_file() else '<p>未提供数据 · 未知</p>'
        sections.append(f'<section><h2>{title}</h2>{body}</section>')
    now = datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M:%S')
    return f'''<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>PolyQuant · 研究面板</title><style>{STYLE}</style></head><body>
<header><small>POLYQUANT / RESEARCH</small><h1>预测市场研究面板</h1>
<p>生成于 {now} UTC · 全部时间为 UTC · 各数据源可能覆盖不同时间段</p></header>
{''.join(sections)}<footer>本地静态快照 · 模拟与回测不代表实盘收益 · 不含交易功能</footer></body></html>'''


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--db', type=Path, default=Path('data/trades.sqlite'))
    for name in ('wallets', 'signals', 'paper', 'replay'):
        parser.add_argument('--' + name, type=Path)
    parser.add_argument('--output', type=Path, default=Path('data/dashboard.html'))
    args = parser.parse_args()
    inputs = (args.db, args.wallets, args.signals, args.paper, args.replay)
    out = args.output
    try:
        if out.suffix.lower() != '.html' or any(p and p.exists() and out.exists() and p.samefile(out) for p in inputs):
            parser.error('output must be a separate .html file')
        page = render(*inputs)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(page, encoding='utf-8')
    except (OSError, sqlite3.Error, ValueError) as exc:
        parser.error(str(exc))
    print(out)


if __name__ == '__main__':
    main()
