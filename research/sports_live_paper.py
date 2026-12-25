"""Single-writer sports paper observer. Public GETs only; no order submission."""

import argparse
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import closing
from decimal import Decimal as D
import fcntl
import json
from pathlib import Path
import shutil
import sqlite3
from statistics import median
import time

import books
import markets
import sports_feed
import sports_probe
from sports_tiers import forward_review
from sports_confidence import evaluate, bucket_key
from fee_audit import leg
from sports import segment, kickoff, snapshots
from sports_ledger import CAPITAL, STAKE, MAX_AGE_MS, DELAY_MS, simulate
from sports_view import render


def roster(frozen, history):
    strict = defaultdict(list)
    for p in frozen["profiles"]:
        if p["candidate"]:
            strict[p["wallet"]].append(p["segment"])
    shadow = {h["wallet"]: ["*"] for h in history if h.get("complete") and any(
        s["category"] == "sports" and s["eligible"] and s["wallet"] == h["wallet"]
        for s in h["coarse_scores"])}
    return dict(strict=dict(strict), shadow=shadow, training=frozen["training_events"],
                cutoff_ms=frozen["cutoff_ms"], version=3)


def init(db, config, *, dynamic=False):
    markets.init(db)
    sports_feed.init(db)
    sports_probe.init(db)
    db.executescript("""
    CREATE TABLE IF NOT EXISTS paused(wallet TEXT,segment TEXT,stamp INTEGER,reason TEXT,
        PRIMARY KEY(wallet,segment));
    CREATE TABLE IF NOT EXISTS config(id INTEGER PRIMARY KEY, enrolled INTEGER, body TEXT);
    CREATE TABLE IF NOT EXISTS watch(wallet TEXT PRIMARY KEY, last_ok_ms INTEGER,
        gaps INTEGER DEFAULT 0, polls INTEGER DEFAULT 0, trades INTEGER DEFAULT 0);
    CREATE TABLE IF NOT EXISTS activity(wallet TEXT, slug TEXT, PRIMARY KEY(wallet,slug));
    CREATE TABLE IF NOT EXISTS source(id INTEGER PRIMARY KEY, seen INTEGER, body TEXT, decision TEXT);
    CREATE TABLE IF NOT EXISTS orders(id INTEGER PRIMARY KEY, pool TEXT, slug TEXT,
        status TEXT, body TEXT, book TEXT, settlement TEXT, source_id INTEGER, event_id TEXT);
    CREATE UNIQUE INDEX IF NOT EXISTS one_fill ON orders(pool,event_id)
        WHERE status IN ('pending','won','lost');
    CREATE INDEX IF NOT EXISTS by_source ON orders(source_id);
    CREATE TABLE IF NOT EXISTS errors(id INTEGER PRIMARY KEY, stamp INTEGER, message TEXT);
    """)
    wallets = set(config["strict"]) | set(config["shadow"])
    if not (0 if dynamic else 1) <= len(wallets) <= 20 or config["cutoff_ms"] >= books.now_ms():
        raise ValueError("invalid frozen roster")
    encoded = json.dumps(config, sort_keys=True)
    with db:
        db.execute("INSERT OR IGNORE INTO config VALUES(1,?,?)", (books.now_ms(), encoded))
        enrolled, stored = db.execute("SELECT enrolled,body FROM config WHERE id=1").fetchone()
        if stored != encoded:
            raise ValueError("roster changed; use a separate trial")
        db.executemany("INSERT OR IGNORE INTO watch(wallet) VALUES(?)", [(w,) for w in wallets])
    return enrolled


def record_error(db, task, exc):
    message = f"{task}: {type(exc).__name__} {str(exc)[:140]}"
    with db:
        db.execute("INSERT INTO errors(stamp,message) VALUES(?,?)", (books.now_ms(), message))
        db.execute("DELETE FROM errors WHERE id <= (SELECT max(id)-100 FROM errors)")
    print(message, flush=True)


def ingest(db, config, wallet, page, *, pools=("confidence", "candidate", "strict", "shadow")):
    """Persist the feed cursor, observed path and first attempts in one transaction."""
    db.execute("""UPDATE watch SET polls=polls+1, last_ok_ms=?, gaps=gaps+?, trades=trades+?
                  WHERE wallet=?""", (page["seen_ms"], page["gap"], len(page["rows"]), wallet))
    def archive(r, decision):
        return db.execute("INSERT INTO source(seen,body,decision) VALUES(?,?,?)",
                          (r["seen_ms"], json.dumps(r), decision)).lastrowid

    for reason, group in (("late", page.get("late", [])),
                          ("gap" if page["gap"] else "baseline", page["prior"])):
        for r in group:
            slug = r["raw"].get("event_slug") or r["condition"]
            db.execute("INSERT OR IGNORE INTO activity VALUES(?,?)", (wallet, slug))
            archive(r, reason)
    batches = defaultdict(list)
    for r in page["rows"]:
        batches[r["raw"].get("event_slug") or r["condition"]].append(r)
    for slug, rows in batches.items():
        new = db.execute("INSERT OR IGNORE INTO activity VALUES(?,?)", (wallet, slug)).rowcount
        if not new or not any(r["side"] == "BUY" for r in rows):
            for r in rows:
                archive(r, "prior_activity" if not new else "sell_only")
            continue
        buys = [r for r in rows if r["side"] == "BUY"]
        first = buys[0]
        mixed = any(r["token"] != first["token"] or r["side"] != "BUY" for r in rows)
        raw = first["raw"]
        initial = [r for r in buys if r["token"] == first["token"] and r["ts_ms"] - first["ts_ms"] <= 5000]
        cost = sum((D(r["price"]) * D(r["size"]) for r in initial), D(0))
        qty = sum((D(r["size"]) for r in initial), D(0))
        order = dict(first, title=raw.get("title"), outcome=raw.get("outcome"), event=slug,
                     source_usd=str(cost), price=str(cost / qty), size=str(qty),
                     status="queued", net_usd=None)
        if mixed or not raw.get("event_slug"):
            order.update(status="rejected", reason="mixed_batch" if mixed else "unknown_event")
        for r in rows:
            ref = archive(r, order.get("reason", "queued") if r is first else "same_batch")
            if r is first:
                order["source_id"] = ref
        for pool in pools:
            if wallet not in config.get(pool, {}):
                continue
            attempt = dict(order)
            if pool not in ("strict", "shadow"):
                attempt["screen"] = config[pool][wallet]
            db.execute("INSERT INTO orders(pool,slug,status,body,source_id) VALUES(?,?,?,?,?)",
                       (pool, slug, attempt["status"], json.dumps(attempt), order["source_id"]))


def risk(db, pool, row):
    """Limits on reserved stakes and realized equity; not mark-to-market."""
    cash, exposure, _ = account(db, pool)
    if cash < STAKE or exposure + STAKE > CAPITAL * D("0.30"):
        return "budget"
    pending = [json.loads(x) for x, in db.execute(
        "SELECT body FROM orders WHERE pool=? AND status='pending'", (pool,))]
    if sum(r["wallet"] == row["wallet"] for r in pending) >= 3:
        return "wallet_limit"
    sport = row["segment"].split(":")[0]
    if sum(r["segment"].split(":")[0] == sport for r in pending) >= 9:
        return "sport_limit"
    equity = peak = CAPITAL
    daily = D(0)
    for at, net in db.execute("""SELECT json_extract(body,'$.resolved_ms'), json_extract(body,'$.net_usd')
            FROM orders WHERE pool=? AND status IN ('won','lost') ORDER BY 1,id""", (pool,)):
        equity += D(net)
        peak = max(equity, peak)
        if at // 86400000 == row["meta_ms"] // 86400000:
            daily += D(net)
    if daily <= -CAPITAL * D("0.03"):
        return "day_stop"
    if equity <= peak * D("0.90"):
        return "drawdown_stop"


def performance(db):
    # Only actually filled and settled paper orders count. Rejected orders and
    # source-wallet results stay in the separate diagnostic tables.
    grouped = defaultdict(list)
    for body, in db.execute("""SELECT body FROM orders WHERE pool='candidate'
            AND status IN ('won','lost') ORDER BY id"""):
        r = json.loads(body)
        grouped[r["wallet"], r["segment"]].append(r)
    locks = set(db.execute("SELECT wallet,segment FROM paused"))
    reviews = []
    for (wallet, name), rows in grouped.items():
        review = forward_review(rows)
        if (wallet, name) in locks:
            review.update(paused=True, reviewable=False)
        reviews.append(dict(review, wallet=wallet, segment=name, pool="candidate"))
    return sorted(reviews, key=lambda x: (not x["paused"], x["reviewable"], x["n"]), reverse=True)


def screening_data(row):
    frozen = row["screen"]
    data = frozen["segments"].get(row["segment"])
    if (not data or not frozen["observed_ms"] <= frozen["published_ms"] < row["ts_ms"]
            or row["ts_ms"] - frozen["observed_ms"] >= 2 * 86400000):
        return None, "unqualified_history"
    samples = data["samples"]
    if not samples or any(s["ts_ms"] >= frozen["observed_ms"] or str(s["event"]) == row["event"] for s in samples):
        return None, "training_overlap"
    sizes = [D(s["source_usd"]) for s in samples if s.get("source_usd") and D(s["source_usd"]) > 0]
    if len(sizes) >= 10:
        row["source_multiple"] = float(D(row["source_usd"]) / median(sizes))
    return data, None


def candidate_gate(db, row):
    data, reason = screening_data(row)
    if reason or not data:
        return reason or "unqualified_history"
    if db.execute("SELECT 1 FROM paused WHERE wallet=? AND segment=?",
                  (row["wallet"], row["segment"])).fetchone():
        return "forward_paused"
    row["candidate_metrics"] = data["metrics"]
    if D(row["source_usd"]) < STAKE:
        return "tiny_source"
    if D(row["price"]) >= D("0.90"):
        return "price_bucket"


def screen(row, price):
    if D(row["source_usd"]) < STAKE:
        return "tiny_source"
    data, reason = screening_data(row)
    if reason or not data:
        return reason or "unqualified_history"
    frozen = row["screen"]
    result = evaluate(data["samples"], price, row["fee_rate"], trials=frozen["trials"])
    row["confidence"] = result
    if result["bucket"] not in data["buckets"] or bucket_key(row["price"]) != result["bucket"]:
        return "price_bucket"
    if not result["eligible"]:
        return "confidence_gate"


def account(db, pool):
    cash, exposure, net = CAPITAL, D(0), D(0)
    for body, in db.execute("SELECT body FROM orders WHERE pool=? AND status IN ('pending','won','lost')", (pool,)):
        r = json.loads(body)
        if r["status"] == "pending":
            exposure += D(r["cost_usd"])
        else:
            net += D(r["net_usd"])
    return cash + net - exposure, exposure, net


def reject(row, reason):
    return dict(row, status="rejected", reason=reason)


def price_order(db, pool, config, row, evidence, *, quote_only=False):
    now = books.now_ms()
    if not row["ts_ms"] <= row["seen_ms"] <= now <= row["ts_ms"] + MAX_AGE_MS:
        return reject(row, "stale_signal")
    c, token = row["condition"], row["token"]
    data, stamp = markets.fetch([c], False)
    row["meta_ms"] = stamp
    if len(data) != 1:
        return reject(row, "no_open_market")
    m = data[0]
    matches = markets.parse(m, c, {token}, stamp)
    if not matches or not matches[0][4] or m["events"][0].get("slug") != row["event"]:
        return reject(row, "market_mismatch")
    event = str(matches[0][4])
    row.update(event=event, segment=segment(m), start_ms=kickoff(m), outcome=matches[0][6])
    with db:
        db.execute("INSERT OR IGNORE INTO markets VALUES(?,?,?,?,?,?,?,?)", matches[0])
    if not row["segment"] or m.get("closed") is not False or m.get("active") is not True or m.get("acceptingOrders") is not True:
        return reject(row, "unsupported_or_inactive")
    if pool == "strict" and (event in config["training"] or row["segment"] not in config[pool][row["wallet"]]):
        return reject(row, "outside_training_scope")
    if not row["start_ms"] or row["start_ms"] <= stamp or m["events"][0].get("live") is True:
        return reject(row, "not_prematch")
    fee = leg(db, dict(row, entry_price=row["price"], shares="1"), "entry", stamp)
    if not fee:
        return reject(row, "unknown_fee")
    row["fee_rate"] = str(fee["rate"])
    if not quote_only and db.execute("""SELECT 1 FROM orders WHERE pool=? AND event_id=?
                     AND status IN ('pending','won','lost')""", (pool,event)).fetchone():
        return reject(row, "duplicate_event")
    reason = None if quote_only else risk(db, pool, row)
    if not reason and pool == "confidence":
        reason = screen(row, row["price"])
    if not reason and pool == "candidate":
        reason = candidate_gate(db, row)
    if reason:
        return reject(row, reason)
    delay = row["seen_ms"] + DELAY_MS - books.now_ms()
    if delay > 0:
        time.sleep(delay / 1000)
    raw: dict = books.fetch(token, c)
    evidence.append(json.dumps(raw))
    row.update(request_ms=raw["request_ms"], received_ms=raw["received_ms"])
    book, = snapshots(evidence, {token}, raw["received_ms"])
    result, = simulate([row], [book], [])
    if result["status"] == "pending" and D(result["shares"]) < D(str(raw["payload"]["min_order_size"])):
        return reject(row, "below_minimum")
    if pool == "candidate" and result["status"] == "pending":
        if D(result["price_vwap"]) >= D("0.90"):
            return reject(row, "price_bucket")
        if book["exchange_ms"] < row["ts_ms"]:
            return reject(row, "pre_signal_book")
    if pool == "confidence" and result["status"] == "pending":
        if book["exchange_ms"] < row["ts_ms"]:
            return reject(row, "pre_signal_book")
        # Check that half of displayed depth can still absorb the full stake.
        thin = dict(book, asks=[[p, str(D(q) / 2)] for p, q in book["asks"]])
        stressed, = simulate([row], [thin], [])
        if stressed["status"] != "pending" or screen(row, stressed["price_vwap"]):
            return reject(row, "depth_stress")
        result["stress_vwap"] = stressed["price_vwap"]
        reason = screen(row, result["price_vwap"])
        if reason:
            return reject(row, reason)
        result["confidence"] = row["confidence"]
    return result


def execute(db, config):
    jobs = db.execute("SELECT id,pool,body FROM orders WHERE status='queued' ORDER BY id").fetchall()
    for key, pool, body in jobs:
        row, evidence = json.loads(body), []
        with db:
            try:
                result = price_order(db, pool, config, row, evidence)
            except (OSError, ValueError, TypeError, KeyError, ArithmeticError, IndexError) as exc:
                result = reject(row, "quote_error:" + type(exc).__name__)
                print(result["reason"], flush=True)
            db.execute("UPDATE orders SET status=?,body=?,book=?,event_id=? WHERE id=?",
                       (result["status"], json.dumps(result), evidence[0] if evidence else None, result["event"], key))


def settle(db):
    pending = db.execute("SELECT id,body,pool FROM orders WHERE status='pending' ORDER BY id").fetchall()
    conditions = sorted({json.loads(body)["condition"] for _, body, _ in pending})
    for i in range(0, len(conditions), 20):
        batch = conditions[i:i+20]
        data, stamp = markets.fetch(batch, True)
        by_condition = defaultdict(list)
        for m in data:
            by_condition[m["conditionId"].lower()].append(m)
        for key, body, pool in pending:
            r = json.loads(body)
            c = r["condition"]
            if c not in batch or len(by_condition[c]) != 1 or stamp <= r["fill_ms"]:
                continue
            m = by_condition[c][0]
            parsed = markets.parse(m, c, {r["token"]}, stamp)
            if not parsed or str(parsed[0][4]) != r["event"] or parsed[0][5] not in ("0", "1"):
                continue
            payout = str(parsed[0][5])
            proceeds = D(payout) * D(r["shares"])
            r.update(status="won" if payout == "1" else "lost", payout=payout, resolved_ms=stamp,
                     proceeds_usd=str(proceeds), net_usd=str(proceeds-D(r["cost_usd"])))
            with db:
                db.execute("UPDATE orders SET status=?,body=?,settlement=? WHERE id=? AND status='pending'",
                           (r["status"], json.dumps(r), parsed[0][7], key))
                if pool == "candidate":
                    for review in performance(db):
                        if review["paused"]:
                            db.execute("INSERT OR IGNORE INTO paused VALUES(?,?,?,?)",
                                       (review["wallet"], review["segment"], stamp, json.dumps(review["reasons"])))


def stats(db):
    counters = dict(db.execute("SELECT decision,count(*) FROM source GROUP BY decision"))
    new, buys = db.execute("""SELECT count(*),coalesce(sum(json_extract(body,'$.side')='BUY'),0)
        FROM source WHERE decision NOT IN ('late','baseline','gap')""").fetchone()
    counts = dict(db.execute("SELECT status,count(*) FROM orders GROUP BY status"))
    reasons = dict(db.execute("""SELECT json_extract(body,'$.reason'),count(*) FROM orders
        WHERE status='rejected' GROUP BY 1 ORDER BY 2 DESC"""))
    recent = []
    for ref, body, decision in db.execute("""SELECT id,body,decision FROM source
            ORDER BY decision IN ('baseline','gap'),json_extract(body,'$.ts_ms') DESC,id DESC LIMIT 25"""):
        r = json.loads(body)
        choices = [pool + ":" + (reason or state) for pool,state,reason in db.execute(
            "SELECT pool,status,json_extract(body,'$.reason') FROM orders WHERE source_id=?", (ref,))]
        recent.append(dict(wallet=r["wallet"], title=r["raw"].get("title"), side=r["side"], price=r["price"],
                           ts_ms=r["ts_ms"], seen_ms=r["seen_ms"], decision=" / ".join(choices) or decision))
    return dict(new_trades=new, buys=buys, attempts=sum(counts.values()), rejected=counts.get("rejected", 0),
                filled=sum(counts.get(s, 0) for s in ("pending", "won", "lost")), reason_counts=reasons,
                **{k:counters.get(k, 0) for k in ("late", "baseline", "prior_activity", "sell_only")}), recent


def matched_metrics(db, pool):
    """Matched fills only. Closing quote is a midpoint, not a sell price."""
    closed = db.execute("""SELECT json_extract(body,'$.price'),json_extract(body,'$.payout'),
            json_extract(body,'$.cost_usd'),json_extract(body,'$.net_usd')
        FROM orders WHERE pool=? AND status IN ('won','lost')""", (pool,)).fetchall()
    gross = sum((D(payout)/D(price)-1 for price,payout,_,_ in closed), D(0))
    cost = sum((D(c) for _,_,c,_ in closed), D(0))
    net = sum((D(n) for _,_,_,n in closed), D(0))
    marks = defaultdict(list)
    for point, mid, vwap in db.execute("""SELECT m.point,m.mid,json_extract(o.body,'$.price_vwap')
        FROM probe_marks m JOIN orders o ON o.id=m.oid WHERE o.pool=?
        AND o.status IN ('pending','won','lost') AND m.state='ok'
        AND m.due > json_extract(o.body,'$.fill_ms')""", (pool,)):
        marks[point].append(D(mid) - D(vwap))
    return dict(n=len(closed), source_hold_roi=float(gross/len(closed)) if closed else None,
                copy_roi=float(net/cost) if cost else None,
                changes={k:dict(n=len(v), mean=float(sum(v)/len(v))) for k,v in marks.items()})


def status(db, config, enrolled) -> dict:
    groups = []
    for pool in ("candidate", "confidence", "strict", "shadow"):
        cash, exposure, net = account(db, pool)
        orders = [json.loads(body) for body, in db.execute(
            "SELECT body FROM orders WHERE pool=? ORDER BY id DESC LIMIT 100", (pool,))]
        for order in orders:
            order.pop("raw", None)
            order.pop("screen", None)
        counts = dict(db.execute("SELECT status,count(*) FROM orders WHERE pool=? GROUP BY status", (pool,)))
        groups.append(dict(name=pool, wallet_count=len(config.get(pool, {})), cash=str(cash), exposure=str(exposure),
                           net=str(net), counts=counts, orders=orders, matched=matched_metrics(db,pool)))
    keys = ("wallet", "last_ok_ms", "gaps", "polls", "trades")
    wallets = [dict(zip(keys, row)) for row in db.execute("SELECT * FROM watch ORDER BY wallet")]
    errors = [f"{stamp}: {msg}" for stamp, msg in db.execute("SELECT stamp,message FROM errors ORDER BY id DESC LIMIT 8")]
    funnel, recent = stats(db)
    return dict(now_ms=books.now_ms(), enrolled_ms=enrolled, wallets=wallets, errors=errors, groups=groups,
                funnel=funnel, recent=recent, performance=performance(db), probes=sports_probe.summary(db))


def publish(root, state):
    for name, text in (("status.json", json.dumps(state)), ("index.html", render(state))):
        tmp = root / (name + ".tmp")
        tmp.write_text(text, encoding="utf-8")
        tmp.replace(root / name)


def load_research(root):
    path = root / "research.json"
    if not path.exists():
        return {}, {}
    info = json.loads(path.read_text())
    pools = dict(confidence=info.pop("pool"), candidate=info.pop("explorers", {}))
    if not 0 <= books.now_ms() - info["updated_ms"] <= 900000:
        info["eligible"] = 0
        info["candidate_count"] = 0
        info["stale"] = True
        return info, {}
    return info, pools


def run_worker(path, task, *args):
    with closing(sqlite3.connect(path, timeout=20)) as worker:
        task(worker, *args)


def observe(db, root, config, once=False):
    enrolled = init(db, config)
    fixed = set(config["strict"]) | set(config["shadow"])
    next_check = 0
    path = root / "paper.sqlite"
    # Never retry an ambiguous quote after interruption.
    with db:
        for key, body in db.execute("SELECT id,body FROM orders WHERE status='queued'").fetchall():
            db.execute("UPDATE orders SET status='rejected',body=? WHERE id=?",
                       (json.dumps(reject(json.loads(body), "interrupted")), key))
    pricing = settlement = probing = None
    next_probe = 0
    with ThreadPoolExecutor(max_workers=6) as feeds, ThreadPoolExecutor(max_workers=3) as workers:
        while not (root / "STOP").exists():
            if shutil.disk_usage(root).free < 20 * 1024**3 or path.stat().st_size >= 2 * 1024**3:
                print("storage limit: stopped", flush=True)
                return
            info, pools = load_research(root)
            current = dict(config, **pools)
            wallets = sorted(fixed.union(*pools.values()))
            with db:
                db.executemany("INSERT OR IGNORE INTO watch(wallet) VALUES(?)", [(w,) for w in wallets])
            if pricing is not None and pricing.done():
                pricing.result()
                pricing = None
            if settlement is not None and settlement.done():
                try:
                    settlement.result()
                except (OSError, ValueError, KeyError, TypeError, ArithmeticError) as exc:
                    record_error(db, "settlement", exc)
                settlement = None
            if probing is not None and probing.done():
                try:
                    probing.result()
                except (OSError, ValueError, KeyError, TypeError, ArithmeticError) as exc:
                    record_error(db, "probe", exc)
                probing = None
            if probing is None and time.monotonic() >= next_probe:
                probing = workers.submit(run_worker, path, sports_probe.tick, books.now_ms())
                next_probe = time.monotonic() + 15
            if settlement is None and time.monotonic() >= next_check:
                settlement = workers.submit(run_worker, path, settle)
                next_check = time.monotonic() + 60
            requests = {feeds.submit(sports_feed.fetch, w): w for w in wallets}
            for request in as_completed(requests):
                w = requests[request]
                try:
                    with db:
                        page = sports_feed.poll(db, w, enrolled, response=request.result())
                        ingest(db, current, w, page)
                except (OSError, ValueError, KeyError, TypeError, ArithmeticError) as exc:
                    record_error(db, w[:8], exc)
                if pricing is not None and pricing.done():
                    pricing.result()
                    pricing = None
                if pricing is None and db.execute("SELECT 1 FROM orders WHERE status='queued' LIMIT 1").fetchone():
                    pricing = workers.submit(run_worker, path, execute, current)
            if once:
                if probing is not None:
                    probing.result()
                if pricing is not None:
                    pricing.result()
                if settlement is not None:
                    settlement.result()
                run_worker(path, execute, current)
            db.execute("BEGIN")
            with db:
                state = status(db, current, enrolled)
            state["wallets"] = [r for r in state["wallets"] if r["wallet"] in wallets]
            state["research"] = info
            if info.get("stale"):
                state["errors"].insert(0, "研究快照已过期，候选和高置信组暂停新信号")
            if (info.get("discovery") or [None,None])[1]:
                state["errors"].insert(0, "新钱包发现接口异常")
            publish(root, state)
            if once:
                print(json.dumps(dict(polls=[w["polls"] for w in state["wallets"]], errors=state["errors"])))
                return
            time.sleep(5)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--root", type=Path, default=Path("data"))
    p.add_argument("--once", action="store_true")
    p.add_argument("--enroll", nargs=2, type=Path, metavar=("FROZEN", "HISTORY"))
    args = p.parse_args()
    root = args.root
    root.mkdir(mode=0o700, exist_ok=True)
    with (root / "lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        path = root / "roster.json"
        if args.enroll:
            frozen, history = args.enroll
            config = roster(json.loads(frozen.read_text()), [json.loads(line) for line in history.read_text().splitlines()])
            with path.open("x") as out:
                json.dump(config, out)
        config = json.loads(path.read_text())
        with closing(sqlite3.connect(root / "paper.sqlite")) as db:
            observe(db, root, config, args.once)


if __name__ == "__main__":
    main()
