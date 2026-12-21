"""Isolated prospective trials with paired entry and exit book captures."""

import argparse
from contextlib import closing
from decimal import Decimal
import json
from pathlib import Path
import sqlite3
import time

import books
from observe import ROOT, atomic, disk_ok, lock, script
from paper import tick, export
from replay import Config, replay, read_rows
from run import evidence, experiment, remeasure


def configuration(strategy, frozen):
    return remeasure(experiment(strategy, frozen, None, 10, '0.005'),
                     ('forward', 'books', 'observe', 'run'))


def cycle(db, directory, lines, enrolled, fetch=books.fetch, clock=books.now_ms, *, strategy='single'):
    rows = []
    for line in lines:
        s = json.loads(line)
        if s['strategy'] == strategy and s['ts_ms'] > enrolled:
            rows.append(s)
    identities = {s['token']:s['condition'] for s in rows}
    if any(identities[s['token']] != s['condition'] for s in rows):
        raise ValueError('conflicting token identity')
    path = directory/'books.jsonl'
    def quote(token):
        snapshot = fetch(token, identities[token])
        with path.open('a') as out:
            print(json.dumps(snapshot), file=out)
        return snapshot['payload']
    # Defer new entries until at least one second after observation, as in replay.
    now = clock()
    accepted = [s for s in rows if s['ts_ms']+1000 <= now]
    tick(db, map(json.dumps, accepted), fee_per_share=Decimal('0.005'),
         hold_seconds=30, get_book=quote, clock=clock)
    paper = [json.loads(x) for x in export(db)]
    report = replay(accepted, read_rows([path]) if path.exists() else [],
                    Config(strategy=strategy, fee_bps=Decimal(10)))
    result = evidence(report, paper)
    result.update(strategy=strategy, enrolled_ms=enrolled, heartbeat_ms=clock(), signals=len(accepted),
                  closed=sum(r['status']=='closed' for r in paper),
                  rejected=sum(r['status']=='rejected' for r in paper))
    for name, obj in [('replay', report), ('status', result)]:
        atomic(directory/(name+'.json'), json.dumps(obj).encode())
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--strategy', choices=('single','consensus'), default='single')
    strategy = parser.parse_args().strategy
    group = 'control' if strategy == 'single' else 'paired-consensus'
    frozen = ROOT/'scores.jsonl'
    config = configuration(strategy, frozen.read_bytes())
    directory = ROOT/(group+'-'+config['experiment_id'])
    directory.mkdir(exist_ok=True)
    with (ROOT/(group+'.lock')).open('a') as stream, closing(sqlite3.connect(directory/'paper.sqlite')) as db:
        lock(stream)
        meta = directory/'experiment.json'
        if not meta.exists():
            atomic(meta, json.dumps(dict(**config, enrolled_ms=books.now_ms())).encode())
        enrolled = json.loads(meta.read_text())['enrolled_ms']
        print(directory, flush=True)
        prior = None
        while True:
            state = json.loads((ROOT/'status.json').read_text())
            if (state['status'] != 'running' or state['live_enabled'] is not False
                    or time.time() >= state['deadline'] or time.time()-state['heartbeat'] > 90
                    or (ROOT/'STOP').exists() or not disk_ok(ROOT.parent)):
                break
            if strategy == 'consensus':
                source = ROOT/'signals.jsonl'
                output = source.read_bytes() if source.exists() else b''
            else:
                output, _ = script('signals', '--scores', frozen)
            result = cycle(db, directory, output.splitlines(), enrolled, strategy=strategy)
            counts = result['signals'], result['closed'], result['rejected']
            if counts != prior:
                print(result, flush=True)
                prior = counts
            time.sleep(2)


if __name__ == '__main__':
    main()
