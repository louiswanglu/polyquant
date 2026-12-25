"""Independent read-only reproduction of V7 paper gates. Does not run the engine."""
from contextlib import closing
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3
import sys
import time

UNIT = 10**9
DAY = 86400000
MONTH = 30 * DAY
SLOT = 300000
STAGES = ((10000, 3, 500, .75), (100000, 6, 2000, .80))


def lower(n, wins):
    if n < 100:
        return None
    z = 2.576
    p = wins/n
    radius = z*(wins*(1-p)+z*z/4)**.5
    return int(UNIT * (wins+z*z/2-radius)/(n+z*z)) / UNIT


def stage(db, now, epoch, capital, goal, months, minimum, required):
    start = max(epoch,now-months*MONTH)
    first = (start+SLOT-1)//SLOT
    stop = now//SLOT
    beats = db.execute("SELECT count(*) FROM lab_pulses WHERE slot>=? AND slot<?",(first,stop)).fetchone()[0]
    coverage = beats/(stop-first) if stop>first else None
    total = wins = cost_sum = pnl = excluded = 0
    peak = capital
    drawdown = 0.
    delays = []
    periods = [dict(net=0,stress=0) for _ in range(months)]
    cursor = db.execute("""SELECT at,resolved,cost,shares,won,audit,reason FROM samples
        WHERE cost>0 AND at>=? AND resolved>=? AND resolved<? ORDER BY resolved,rowid""",(start,start,now))
    for at,resolved,cost,shares,won,raw,reason in cursor:
        if reason!="paper" or resolved<=at or shares<=0 or won not in (0,1):
            raise ValueError("invalid settled position")
        audit = json.loads(raw)
        if (audit["fill"]["cost_u"]!=cost or audit["fill"]["shares_u"]!=shares
                or cost > min(audit["budget_u"],capital//200) or audit["lower_u"]<750000000
                or (audit["lower_u"]-UNIT//200)*shares*100 < cost*UNIT*103):
            raise ValueError("position conflicts with frozen risk or net-edge evidence")
        total += 1
        wins += won
        cost_sum += cost
        net = shares*won-cost
        pnl += net
        peak = max(peak,capital+pnl)
        drawdown = max(drawdown,(peak-capital-pnl)/peak)
        delay = audit.get("seen_ms")
        valid = type(delay) is int and delay>=0
        if valid:
            delays.append(delay)
        lost_credit = 0 if valid and delay<300 else max(0,net)
        excluded += lost_credit
        p = periods[(now-1-resolved)//MONTH]
        p["net"] += net
        p["stress"] += net-lost_credit
    completed = max(0,(now-start)//MONTH)
    passed = sum(p["net"] >= goal*UNIT for p in periods[:completed])
    robust = sum(p["stress"] >= goal*UNIT for p in periods[:completed])
    p95 = sorted(delays)[(95*len(delays)+99)//100-1] if delays else None
    rate = wins/total if total else None
    roi = pnl/cost_sum if cost_sum else None
    bound = lower(total,wins)
    gates = dict(time=completed==months,heartbeat=coverage is not None and coverage>=.99,
                 sample=total>=minimum,hit=rate is not None and rate>=required,
                 lower=bound is not None and bound>=required,roi=roi is not None and roi>=.03,
                 risk=total>0 and drawdown<.10, speed=len(delays)==total and p95 is not None and p95<300,
                 profit=passed==months,stress=robust==months)
    return dict(goal=goal,settled=total,minimum=minimum,missing_samples=max(0,minimum-total),
                earliest_utc=datetime.fromtimestamp((epoch+months*MONTH)/1000,timezone.utc).isoformat(),
                completed=completed,periods=months,coverage=coverage,passed_periods=passed,robust_periods=robust,
                rate=rate,lower=bound,roi=roi,drawdown=drawdown if total else None,p95=p95,slow_profit=excluded/UNIT,
                realized_usd=pnl/UNIT,failed=[k for k,v in gates.items() if not v],qualified=all(gates.values()))


def audit(db, snapshot, clock):
    if snapshot.get("paper_only") is not True:
        raise ValueError("not paper")
    now = snapshot["asof_ms"]
    if not 0<=clock-now<=20000 or not 0<=clock-snapshot["engine"]["heartbeat_ms"]<=20000:
        raise ValueError("stale heartbeat or snapshot")
    capital,enrolled = db.execute("SELECT capital,enrolled FROM account").fetchone()
    epoch, = db.execute("SELECT at FROM lab_epoch WHERE id=1").fetchone()
    if not enrolled<=epoch<=now or enrolled!=snapshot["enrolled_ms"] or capital!=snapshot["capital_usd"]*UNIT:
        raise ValueError("ledger identity mismatch")
    expected = [stage(db,now,epoch,capital,*args) for args in STAGES]
    if len(snapshot["targets"])!=len(expected):
        raise ValueError("wrong number of targets")
    for result, shown in zip(expected,snapshot["targets"]):
        for key in ("goal","settled","minimum","completed","periods","coverage","passed_periods",
                    "robust_periods","rate","lower","roi","drawdown","p95","slow_profit","qualified"):
            a,b = result[key],shown[key]
            if a!=b and not (type(a) is float and type(b) in (float,int) and abs(a-b)<=1e-9):
                raise ValueError(f"dashboard mismatch: {key}")
    return dict(asof_ms=now,epoch_ms=epoch,age_hours=round((now-epoch)/3600000,3),
                ledger_matches=True,targets=expected)


if __name__=="__main__":
    path = Path(sys.argv[1]).resolve()
    report = json.loads(path.with_suffix(".status.json").read_text())
    with closing(sqlite3.connect(path.as_uri()+"?mode=ro",uri=True,timeout=1)) as db:
        db.execute("BEGIN")
        print(json.dumps(audit(db,report,int(time.time()*1000)),allow_nan=False,indent=2))

