"""Independent Polygon consensus paper trial; no API feed or order transport."""

from contextlib import closing
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
import time

from chain_screen import screen
from forward import cycle
from observe import ROOT, atomic, disk_ok, lock
from run import experiment
from settlement import retire


def candidates(chain, markets, pool, enrolled):
    shadow = []
    screen(chain, markets, pool, {}, shadow=shadow)
    return [json.dumps(dict(s, strategy='polygon_consensus')) for s in shadow
            if s['strategy']=='consensus' and s['ts_ms']>enrolled]


def main():
    frozen = (ROOT/'scores.jsonl').read_bytes()
    pool = [json.loads(line) for line in frozen.splitlines()]
    spec = experiment('polygon_consensus', frozen, None, 10, '0.005')['config']
    spec['source'] = 'polygon_shadow'
    for module in ('chain_screen','chain_forward','forward','polygon'):
        spec['modules'][module] = sha256(Path(__file__).with_name(module+'.py').read_bytes()).hexdigest()
    key = sha256(json.dumps(spec,sort_keys=True).encode()).hexdigest()
    folder = ROOT/('polygon-consensus-'+key)
    folder.mkdir(exist_ok=True)
    with (ROOT/'polygon-consensus.lock').open('a') as stream, closing(sqlite3.connect(folder/'paper.sqlite')) as db:
        lock(stream)
        meta = folder/'experiment.json'
        if not meta.exists():
            atomic(meta,json.dumps(dict(config=spec,experiment_id=key,enrolled_ms=time.time_ns()//1000000)).encode())
        enrolled = json.loads(meta.read_text())['enrolled_ms']
        tip, next_check = None, 0
        lines = []
        while True:
            state = json.loads((ROOT/'status.json').read_text())
            if (state['status']!='running' or state['live_enabled'] is not False or (ROOT/'STOP').exists()
                    or time.time()>=state['deadline'] or time.time()-state['heartbeat']>90):
                return
            with closing(sqlite3.connect('file:data/polygon.sqlite?mode=ro',uri=True)) as chain:
                chain.execute('BEGIN')
                height = chain.execute('SELECT max(height) FROM verified_blocks').fetchone()[0]
                if height != tip:
                    with closing(sqlite3.connect('file:data/markets.sqlite?mode=ro',uri=True)) as markets:
                        markets.execute('BEGIN')
                        lines = candidates(chain,markets,pool,enrolled)
                    atomic(folder/'signals.jsonl', ''.join(s+'\n' for s in lines).encode())
                    tip = height
            result = cycle(db,folder,lines,enrolled,strategy='polygon_consensus')
            if time.monotonic() >= next_check:
                if not disk_ok(ROOT.parent):
                    return
                retire(db,time.time_ns()//1000000)
                print(json.dumps(dict(height=tip,signals=result['signals'],closed=result['closed'])),flush=True)
                next_check = time.monotonic()+60
            time.sleep(1)


if __name__ == '__main__':
    main()
