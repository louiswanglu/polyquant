"""One bounded research cycle. No signing, authenticated APIs or live orders."""

import argparse
from decimal import Decimal, InvalidOperation
from hashlib import sha256
import json
from pathlib import Path
import subprocess
import sys
import time


def digest(content):
    return sha256(content).hexdigest()


def experiment(strategy, scores, clusters, fee_bps, paper_fee):
    fee = Decimal(paper_fee) if paper_fee is not None else None
    if fee is not None and (not fee.is_finite() or not 0 <= fee <= 1):
        raise ValueError('expected round-trip fee between 0 and 1 USD per share')
    if fee is not None and (len(fee.as_tuple().digits) > 18 or fee.as_tuple().exponent < -18):
        raise ValueError('paper fee precision exceeds 18 digits')

    config = dict(strategy=strategy, scores_sha256=digest(scores),
                  clusters_sha256=digest(clusters) if clusters is not None else None,
                  fee_bps=fee_bps, paper_fee=str(fee.normalize()) if fee else ('0' if fee is not None else None),
                  hold_seconds=30, shares=10,
                  modules={name: digest(Path(__file__).with_name(name+'.py').read_bytes())
                           for name in ('signals', 'paper', 'markout', 'markets', 'replay')})
    return dict(config=config, experiment_id=digest(json.dumps(config, sort_keys=True).encode()))


def remeasure(config, names, **changes):
    """Return a copy of an experiment whose ID also covers the named research modules."""
    spec = dict(config['config'], **changes)
    spec['modules'] = dict(config['config']['modules'])
    for name in names:
        spec['modules'][name] = digest(Path(__file__).with_name(name+'.py').read_bytes())
    return dict(config=spec, experiment_id=digest(json.dumps(spec, sort_keys=True).encode()))


def run(script, *args, out=None):
    command = [sys.executable, f'research/{script}.py', *map(str, args)]
    if out is None:
        subprocess.run(command, check=True)
    else:
        with out.open('x', encoding='utf-8') as stream:
            subprocess.run(command, check=True, stdout=stream)


def evidence(report, paper):
    """Count distinct forward events and UTC days, independent of replay bin width."""
    reasons = list(report['reasons'])
    if report['passed'] is not True:
        reasons.append('replay_not_accepted')
    if paper is None:
        reasons.append('paper_not_observed')
    replayed = {r['id']: r for r in report['trades'] if r['status'] == 'filled'}
    days, events, ids = set(), set(), set()
    net = Decimal(0)
    for row in paper or ():
        t = replayed.get(row['id'])
        if (not t or row['status'] != 'closed' or row['id'] in ids
                or row.get('strategy_version') != report['strategy_version']
                or any(row.get(k) != t[k] for k in ('strategy','event_id','token','condition','ts_ms'))
                or not row['ts_ms'] <= row['entry_ms'] < row['exit_ms']):
            reasons.append('unpaired_or_incomplete_paper')
            continue
        amount = Decimal(row['net_usd'])
        if not amount.is_finite():
            raise ValueError('invalid paper net')
        net += amount
        ids.add(row['id'])
        days.add(row['ts_ms'] // 86400000)
        events.add(row['event_id'])
    if ids != replayed.keys():
        reasons.append('missing_paper_pairs')
    if len(events) < 30:
        reasons.append('need_30_paired_events')
    if len(days) < 3:
        reasons.append('need_3_paired_utc_days')
    if ids and net <= 0:
        reasons.append('nonpositive_paper_net')
    return dict(paired_events=len(events), paired_utc_days=len(days), paired_fills=len(ids),
                paper_net_usd=str(net) if ids else None, reasons=sorted(set(reasons)),
                ready_for_review=not reasons, live_enabled=False)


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
    frozen = args.scores.read_bytes()
    labels = args.clusters.read_bytes() if args.clusters else None
    try:
        manifest = experiment(args.strategy, frozen, labels, args.fee_bps, args.paper_fee)
    except (InvalidOperation, ValueError) as exc:
        p.error(str(exc))
    if args.sync:
        run('markets', '--limit', 60)
        subprocess.run(['cargo', 'run', '--quiet', '--locked', '--bin', 'collect', '--', 'sync', '20'], check=True)
    dest = Path('data/runs') / str(time.time_ns())
    dest.mkdir(parents=True)
    scores = dest / 'scores.jsonl'
    scores.write_bytes(frozen)
    (dest/'experiment.json').write_text(json.dumps(manifest, indent=2))
    cluster_args = []
    if args.clusters:
        clusters = dest / 'clusters.json'
        clusters.write_bytes(labels)
        cluster_args = ['--clusters', clusters]
    signals = dest / 'signals.jsonl'
    run('signals', '--scores', scores, '--audit', dest/'screening.json', *cluster_args, out=dest/'all.jsonl')
    with (dest/'all.jsonl').open() as src, signals.open('x') as out:
        for line in src:
            if json.loads(line)['strategy'] == args.strategy:
                out.write(line)
    paper_db = Path('data') / f"paper-{manifest['experiment_id']}.sqlite"
    if args.paper_fee is not None:
        config = manifest['config']
        run('paper', 'tick', signals, '--fee-per-share', config['paper_fee'], '--shares', config['shares'],
            '--hold-seconds', config['hold_seconds'], '--db', paper_db)
        run('paper', 'export', '--db', paper_db, out=dest/'paper.jsonl')
    books = Path('data/books.jsonl')
    inputs = ['--books', books] if books.is_file() else []
    run('replay', '--signals', signals, '--strategy', args.strategy, '--fee-bps', args.fee_bps,
        *inputs, out=dest/'replay.json')
    run('wallets', out=dest/'wallets.jsonl')
    run('dashboard', '--wallets', dest/'wallets.jsonl', '--signals', signals,
        '--paper', dest/'paper.jsonl', '--replay', dest/'replay.json', '--output', dest/'dashboard.html')
    report = json.loads((dest/'replay.json').read_text())
    paper = dest/'paper.jsonl'
    observations = [json.loads(line) for line in paper.read_text().splitlines()] if paper.exists() else None
    result = dict(experiment_id=manifest['experiment_id'], replay_passed=report['passed'],
                  **evidence(report, observations))
    (dest/'evidence.json').write_text(json.dumps(result, indent=2))
    print(json.dumps(result))


if __name__ == '__main__':
    main()
