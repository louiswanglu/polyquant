"""Bounded foreground supervisor for public-data research on macOS/Linux."""

import argparse
from concurrent.futures import ThreadPoolExecutor
import fcntl
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import threading
import time

from run import experiment


ROOT = Path('data/observation')
COLLECT = 'target/release/collect'
GIB = 1024**3


def atomic(path, content):
    tmp = path.with_suffix(path.suffix + '.tmp')
    tmp.write_bytes(content)
    tmp.replace(path)


def lock(stream):
    try:
        fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        raise SystemExit('observation already running') from None


def disk_ok(root, reserve=20*GIB, cap=30*GIB):
    return (shutil.disk_usage(root).free >= reserve and
            sum(p.stat().st_size for p in root.rglob('*') if p.is_file()) < cap)


def invoke(*command, timeout=180):
    proc = subprocess.run(list(map(str, command)), capture_output=True, timeout=timeout)
    if proc.returncode:
        raise RuntimeError(proc.stderr.decode(errors='replace')[-400:] or f'exit {proc.returncode}')
    return proc.stdout, (proc.stderr or proc.stdout).decode(errors='replace')[-400:].strip()


def script(name, *args, timeout=180):
    return invoke(sys.executable, f'research/{name}.py', *args, timeout=timeout)


def tasks(frozen, key):
    def tick():
        output, summary = script('signals', '--scores', frozen)
        rows = [line for line in output.splitlines() if json.loads(line)['strategy']=='consensus']
        path = ROOT/'signals.jsonl'
        atomic(path, b''.join(line+b'\n' for line in rows))
        script('paper', 'tick', path, '--fee-per-share', '0.005', '--hold-seconds', 30,
               '--db', f'data/paper-{key}.sqlite')
        return summary

    def books():
        path = ROOT/'signals.jsonl'
        recent = path.exists() and any(json.loads(line)['ts_ms'] >= time.time()*1000-90000
                                       for line in path.read_bytes().splitlines())
        args = ['--signals', path] if recent else ['--exclude-updown']
        return script('books', *args, '--limit', 2, '--interval', 0.5)[1]

    def report():
        output, _ = script('run', '--strategy', 'consensus', '--scores', frozen,
                           '--fee-bps', 10, '--paper-fee', '0.005', timeout=600)
        return output.decode().strip()

    return {
        'report': (3600, report),
        'chain': (15, lambda: script('polygon', '--sync', 1, '--blocks', 15)[1]),
        'books': (5, books),
        'follow': (30, lambda: invoke(COLLECT, 'follow', frozen)[1]),
        'tick': (5, tick),
        'sync': (90, lambda: invoke(COLLECT, 'sync', 8)[1]),
        'markets': (300, lambda: script('markets', '--limit', 60)[1]),
        'discover': (3600, lambda: script('positions', '--discover', '--limit', 5, '--pages', 2)[1]),
    }


def supervise(frozen, hours, stop):
    key = experiment('consensus', frozen.read_bytes(), None, 10, '0.005')['experiment_id']
    jobs = tasks(frozen, key)
    state = {k: dict(runs=0, errors=0) for k in jobs}
    deadline = time.time() + hours*3600
    pending, due = {}, dict.fromkeys(jobs, 0)
    guard = 0
    reason = 'stopped'
    def publish(status):
        data = dict(pid=os.getpid(), status=status, heartbeat=time.time(), deadline=deadline,
                    experiment_id=key, live_enabled=False, tasks=state)
        atomic(ROOT/'status.json', json.dumps(data, indent=2).encode())
    with ThreadPoolExecutor(max_workers=5) as pool:
        while not stop.is_set() and time.time() < deadline:
            now = time.monotonic()
            if now >= guard:
                try:
                    if not disk_ok(Path('data')):
                        reason = 'disk_limit'
                        break
                except FileNotFoundError:  # SQLite can remove a journal during stat.
                    continue
                guard = now+30
            if (ROOT/'STOP').exists():
                break
            for name, (interval, fn) in jobs.items():
                task = state[name]
                if name in pending and pending[name].done():
                    future = pending.pop(name)
                    task['runs'] += 1
                    try:
                        task.update(message=future.result(), errors=0, last_ok=time.time())
                    except Exception as exc:
                        task.update(message=str(exc)[-400:], errors=task['errors']+1)
                    task['running'] = False
                    if task['errors'] or task['runs']==1 or name=='report':
                        print(name, task, flush=True)
                    delay = max(interval, min(900, 15*2**min(6,task['errors']))) if task['errors'] else interval
                    due[name] = now+delay
                if name in pending or now < due[name]:
                    continue
                if name in ('books','tick') and due['report'] <= now:
                    continue
                if any({name, other} in ({'tick','report'}, {'sync','follow'}, {'books','report'})
                       for other in pending):
                    continue
                task['running'] = True
                pending[name] = pool.submit(fn)
            publish('running')
            stop.wait(1)
        publish('draining')
    publish(reason)
    print(reason, flush=True)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--scores', type=Path, required=True)
    p.add_argument('--hours', type=int, default=72)
    args = p.parse_args()
    if not 1 <= args.hours <= 168 or not Path(COLLECT).is_file():
        p.error('require 1..168 hours and release collect binary')
    ROOT.mkdir(parents=True, exist_ok=True)
    with (ROOT/'lock').open('a') as stream:
        lock(stream)
        frozen = ROOT/'scores.jsonl'
        content = args.scores.read_bytes()
        if frozen.exists() and frozen.read_bytes()!=content:
            p.error('different frozen pool; use an independent data directory')
        if not any(json.loads(line)['eligible'] for line in content.splitlines()):
            p.error('no eligible candidates')
        atomic(frozen, content)
        stop = threading.Event()
        for sig in (signal.SIGINT, signal.SIGTERM):
            signal.signal(sig, lambda *_: stop.set())
        supervise(frozen, args.hours, stop)


if __name__ == '__main__':
    main()
