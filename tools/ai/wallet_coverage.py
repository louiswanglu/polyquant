"""授权远端四版只读核对；仅输出组汇总，不将现行名单倒推为历史部署。"""
from contextlib import ExitStack, closing
import json
from pathlib import Path
import sqlite3
import sys
import time

import discovery_supply
import evidence


DAY = evidence.acceptance.DAY


def require(condition):
    if not condition:
        raise ValueError("invalid evidence")


def roster(selection, engine, epoch, end, clock):
    updated = selection["updated_ms"]
    require(type(updated) is int and updated <= end <= clock and clock-updated <= 900000
            and not selection.get("stale"))
    require(engine["version"] == "v7-paper-8")
    start = max(epoch, end-DAY)
    pools = {}
    for name in ("model", "control"):
        members = selection[name]
        require(isinstance(members, dict) and len(members) <= 6)
        for wallet, row in members.items():
            require(len(wallet)==42 and wallet.startswith("0x") and all(c in "0123456789abcdef" for c in wallet[2:]))
            require((wallet[-1] in "0123") == (name == "control"))
            admitted = row["admitted_ms"]
            require(type(admitted) is int and 0 < admitted <= updated)
            start = max(start, admitted)
        pools[name] = set(members)
    require(type(engine["wallets"]) is int and start < end and 0 < sum(map(len,pools.values())) == engine["wallets"])
    return pools, start


def model_support(events, model):
    # 旧版名单已被原子覆盖，不用今天的模型为入选前的信号背书。
    counts = dict(same_segment=0, other_segment=0, unknown=0)
    for wallet, _, segment, at, delay in events:
        row = model.get(wallet)
        if row is None:
            continue
        published = row.get("published_ms")
        if (type(delay) is not int or delay<0 or type(published) is not int
                or not row["admitted_ms"] <= published < at-delay or not isinstance(row.get("segments"),dict)):
            counts["unknown"] += 1
        else:
            counts["same_segment" if segment in row["segments"] else "other_segment"] += 1
    return counts


def coverage(selection, engine, epoch, end, clock, feed, direct, ledger):
    pools, start = roster(selection, engine, epoch, end, clock)
    active = pools["model"] | pools["control"]
    polls = {wallet: set() for wallet in active}
    latest = {}
    for wallet, stamp, state, decision in feed.execute("""SELECT wallet,stamp,state,decision FROM polls
            WHERE stamp>=? AND stamp<=decision AND decision<?""", (start,end)):
        if wallet in polls:
            polls[wallet].add(state)
            ok = stamp >= end-120000 and state in ("continuous","recovered")
            # 同毫秒状态冲突时不算成功。
            latest[wallet] = max(latest.get(wallet, (0, False)), (decision, not ok))

    # 水位仅限制已推进到的行号，不证明重启前后每条都被处理。
    buys = {source:set() for source in ("wallet","chain","direct")}
    visible = set()
    timely = set()
    for db, cursor, is_direct in ((feed,engine["v5"],False),(direct,engine["direct"],True)):
        require(type(cursor) is int and cursor >= 0)
        for source, stamp, raw in db.execute("""SELECT source,stamp,body FROM observations
                WHERE source IN ('wallet','chain') AND channel='rows' AND stamp>=? AND stamp<? AND id<=?""",
                (start,end,cursor)):
            row = json.loads(raw, object_pairs_hook=evidence._unique)
            wallet = row["wallet"].lower()
            if wallet not in active or not row.get("condition") or not row.get("token"):
                continue
            visible.add(wallet)
            if row.get("side") == "BUY" and row.get("tx"):
                key = (wallet,row["token"],row["tx"].lower())
                buys["direct" if is_direct else source].add(key)
                ts, seen = row.get("ts_ms"), row.get("seen_ms",stamp)
                if type(ts) is int and type(seen) is int and start<=ts<=seen<end and seen-ts<=12000:
                    timely.add(key)

    intents = set(ledger.execute("SELECT DISTINCT wallet,token,tx FROM intent_buys WHERE seen>=? AND seen<?", (start,end)))
    events = list(ledger.execute("""SELECT wallet,reason,segment,at,json_extract(audit,'$.source_ms')
                                  FROM samples WHERE at>=? AND at<?""", (start,end)))
    result = dict(start_ms=start, end_ms=end, roster_ms=selection["updated_ms"],
                  model_support=model_support(events,selection["model"]),
                  outside_current_events=sum(e[0] not in active for e in events))
    for name, members in pools.items():
        keys = {k: {x for x in group if x[0] in members} for k,group in buys.items()}
        combined = set.union(*keys.values())
        seen = {x for x in intents if x[0] in members}
        main = [(w,r) for w,r,*_ in events if w in members]
        result[name] = dict(wallets=len(members), polled=sum(bool(polls[w]) for w in members),
            latest_ok_120s=sum(w in latest and not latest[w][1] for w in members),
            gap_wallets=sum("gap" in polls[w] for w in members),
            no_observed_rows=len(members-visible),
            buy_keys={k:len(group) for k,group in keys.items()}, buy_union=len(combined),
            seen_within_12s=len(combined & timely), intent_with_timely_source=len(seen & timely),
            buy_wallets=len({x[0] for x in combined}), intent_keys=len(seen),
            intent_wallets=len({x[0] for x in seen}), intent_with_source=len(seen & combined),
            main_events=len(main), event_wallets=len({w for w,_ in main}),
            cold_start=sum(r=="cold_start" for _,r in main))
    return result


def identity_gaps(db):
    # 限最新审核且唯一标签为 invalid_trade_rows；按钱包计数，不回传原始异常。
    counts = dict(reports=0, empty_slug=0, also_outcome=0, also_index=0)
    for raw, in db.execute("""SELECT h.report FROM lane l JOIN history h
            ON l.wallet=h.wallet AND l.last_ms=h.stamp WHERE l.reason='invalid_trade_rows'"""):
        rows = json.loads(raw).get("identity", [])
        missing = [item for item in rows if item.get("reason")=="invalid_event_slug"
                   and item.get("raw", {}).get("event_slug")==""]
        counts["reports"] += 1
        counts["empty_slug"] += bool(missing)
        counts["also_outcome"] += any("outcome" in row.get("invalid_fields", []) for row in missing)
        counts["also_index"] += any("outcome_index" in row.get("invalid_fields", []) for row in missing)
    return counts


def vetoes(db):
    # lane.reason 是当前审核状态，标签有重叠。只输出已知类别，不输出异常原文。
    quality = set("history_truncated invalid_trade_rows low_metadata_coverage market_error "
                  "cache_error trade_page_error pagination_error cache_mismatch".split())
    allowed = quality | set("high_early_sell high_overlap high_reverse high_cross_market "
                            "high_density high_reduction inconsistent_path no_pregame_segment segment_gate".split())
    counts = {}
    quality_counts = {}
    quality_only = 0
    for raw, n in db.execute("SELECT reason,count(*) FROM lane WHERE reason IS NOT NULL GROUP BY reason"):
        tags = set(raw.split(","))
        if tags and tags <= quality:
            quality_only += n
            for tag in tags:
                quality_counts[tag] = quality_counts.get(tag,0) + n
        for tag in tags & allowed:
            counts[tag] = counts.get(tag,0) + n
    return dict(current_tags=counts, only_quality_tags=quality_only, quality_breakdown=quality_counts)


def discovery(db, end):
    # 候选发现表仅保留近期数据。队列为累计登记，不能当作七日新增量。
    pairs, wallets, repeat, existing, novel = db.execute("""
        WITH x AS (SELECT wallet,count(DISTINCT event) n FROM discovery_seen
                   WHERE stamp>=? AND stamp<? GROUP BY wallet)
        SELECT coalesce(sum(n),0),count(*),count(CASE WHEN n>=2 THEN 1 END),
               count(CASE WHEN n>=2 AND l.wallet IS NOT NULL THEN 1 END),
               count(CASE WHEN n>=2 AND l.wallet IS NULL THEN 1 END)
        FROM x LEFT JOIN lane l USING(wallet)""", (end-7*DAY,end)).fetchone()
    queued, studied, models = db.execute("""SELECT count(*), count(l.last_ms), count(l.models)
        FROM discovery_queue q JOIN lane l USING(wallet) WHERE q.stamp<?""", (end,)).fetchone()
    return dict(**vetoes(db),retained_pairs_7d=pairs, wallets=wallets, repeated=repeat,
                repeated_in_lane_now=existing, repeated_not_in_lane_now=novel,
                queued_all=queued, studied_now=studied, with_model_now=models)


def audit(root):
    root = Path(root).resolve(strict=True)
    def file(rel):
        path = root / rel
        require(path.is_file() and path.resolve() == path)
        return path
    selection = json.loads(file("v4/data/selection.json").read_text(encoding="utf-8"),
                           object_pairs_hook=evidence._unique)
    snapshot = evidence._snapshot(file("v7/data/forward.status.json"))
    with ExitStack() as stack:
        def reader(rel):
            db = stack.enter_context(closing(sqlite3.connect(file(rel).as_uri()+"?mode=ro",uri=True,timeout=1)))
            db.execute("PRAGMA query_only=ON")
            db.execute("BEGIN")
            return db
        ledger = reader("v7/data/forward.v7db")
        clock = int(time.time()*1000)
        checked = evidence.acceptance.audit(ledger, snapshot, clock)
        require(checked["ledger_matches"] is True)
        end = checked["asof_ms"]
        groups = coverage(selection,snapshot["engine"],checked["epoch_ms"],end,clock,
                          reader("v5/data/forward.sqlite"),reader("v6/data/direct.sqlite"),ledger)
        lane = reader("v4/data/research.sqlite")
        research = discovery(lane,end)
        research["invalid_rows_only"] = identity_gaps(lane)
        supply = discovery_supply.summarize(lane, end,
                                             max(checked["epoch_ms"], end - discovery_supply.DAY))
    return dict(ok=True, paper_only=True, live_authorized=False, pools=groups,
                discovery=research, supply_window=supply)


if __name__ == "__main__":
    if len(sys.argv)!=2:
        sys.exit("usage: wallet_coverage.py SPORTS_ROOT")
    try:
        print(json.dumps(audit(sys.argv[1]), separators=(",",":"), allow_nan=False))
    except (OSError, sqlite3.Error, ValueError, TypeError, LookupError, AttributeError,
            ArithmeticError, RuntimeError):
        print(json.dumps(dict(ok=False, live_authorized=False, error="coverage_unavailable")))
        sys.exit(1)
