"""One bounded research cycle. No signing, authenticated APIs or live orders."""

import argparse
import json
from pathlib import Path
import subprocess
import sys
import time


def run(script, *args, out=None):
    command = [sys.executable, f'research/{script}.py', *map(str, args)]
    if out is None:
        subprocess.run(command, check=True)
    else:
        with out.open('x', encoding='utf-8') as stream:
            subprocess.run(command, check=True, stdout=stream)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--strategy', choices=['single', 'consensus', 'abnormal'], default='consensus')
    p.add_argument('--fee-bps', required=True, type=int, help='assumed fee on each leg of replay')
    p.add_argument('--paper-fee', help='enable one paper tick, using round-trip USD/share')
    p.add_argument('--sync', action='store_true', help='refresh public metadata and trades first')
    p.add_argument('--scores', type=Path, default=Path('data/scores.jsonl'))
    p.add_argument('--clusters', type=Path)
    args = p.parse_args()
    if not 0 < args.fee_bps <= 10000:
        p.error('positive fee in basis points required')
    if not args.scores.is_file():
        p.error('first freeze a score file using research/scores.py')
    if args.sync:
        run('markets', '--limit', 60)
        subprocess.run(['cargo', 'run', '--quiet', '--locked', '--bin', 'collect', '--', 'sync', '20'], check=True)
    dest = Path('data/runs') / str(time.time_ns())
    dest.mkdir(parents=True)
    scores = dest / 'scores.jsonl'
    scores.write_bytes(args.scores.read_bytes())
    cluster_args = []
    if args.clusters:
        clusters = dest / 'clusters.json'
        clusters.write_bytes(args.clusters.read_bytes())
        cluster_args = ['--clusters', clusters]
    signals = dest / 'signals.jsonl'
    run('signals', '--scores', scores, '--audit', dest/'screening.json', *cluster_args, out=dest/'all.jsonl')
    with (dest/'all.jsonl').open() as src, signals.open('x') as out:
        for line in src:
            if json.loads(line)['strategy'] == args.strategy:
                out.write(line)
    paper_db = Path('data') / f'paper-{args.strategy}.sqlite'
    if args.paper_fee is not None:
        run('paper', 'tick', signals, '--fee-per-share', args.paper_fee, '--hold-seconds', 30, '--db', paper_db)
    if paper_db.is_file():
        run('paper', 'export', '--db', paper_db, out=dest/'paper.jsonl')
    books = Path('data/books.jsonl')
    inputs = ['--books', books] if books.is_file() else []
    run('replay', '--signals', signals, '--strategy', args.strategy, '--fee-bps', args.fee_bps,
        *inputs, out=dest/'replay.json')
    run('wallets', out=dest/'wallets.jsonl')
    run('dashboard', '--wallets', dest/'wallets.jsonl', '--signals', signals,
        '--paper', dest/'paper.jsonl', '--replay', dest/'replay.json', '--output', dest/'dashboard.html')
    report = json.loads((dest/'replay.json').read_text())
    print(json.dumps(dict(replay_passed=report['passed'], reasons=report['reasons'], live_enabled=False)))


if __name__ == '__main__':
    main()
