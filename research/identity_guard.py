"""Continue the shared roster quarantine without opening any order ledger."""
from concurrent.futures import ThreadPoolExecutor, as_completed
import fcntl
import json
from pathlib import Path
import time

from v4_paper import ERRORS, fetch, now_ms, selection


def refresh(root, workers):
    path = root / "blocked.json"
    stamp = now_ms()
    blocked = json.loads(path.read_text()) if path.exists() else {}
    blocked = {w: until for w, until in blocked.items() if until > stamp}
    _, roster = selection(root, stamp)
    wallets = (set(roster["model"]) | set(roster["control"])) - blocked.keys()
    jobs = {workers.submit(fetch, w, root): w for w in wallets}
    for job in as_completed(jobs):
        try:
            _, seen, audit, _ = job.result()
            if any(a["reason"] != "verified" for a in audit):
                blocked[jobs[job]] = seen + 6 * 3600000
        except ERRORS as exc:
            print("identity check incomplete:", type(exc).__name__, flush=True)
    tmp = path.with_suffix(".guard.tmp")
    tmp.write_text(json.dumps(blocked, allow_nan=False))
    tmp.replace(path)


if __name__ == "__main__":
    data = Path("data")
    with (data / "paper.lock").open("a") as lock, ThreadPoolExecutor(max_workers=4) as pool:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        while not (data / "STOP").exists():
            refresh(data, pool)
            time.sleep(8)
