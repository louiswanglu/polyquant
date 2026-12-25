"""Time-only research diagnostics for one frozen public roster. Never changes admission."""
from collections import Counter
from hashlib import sha256
from math import ceil
import argparse, json, time, urllib.request
from pathlib import Path
import v7_scan as scan
import v7_diagnose as base

PROTOCOL = "ladder-time-v1"
FROZEN_ROSTER_HASH = "9d78872960c5a1b0fb6afd51c6d1f0e71b82b2b440a61d859ccb9ab4cbb63899"


def lag_stats(xs):
    values = sorted(xs)
    n = len(values)
    def quant(p):
        return values[ceil(n*p)-1] if n else None
    return dict(n=n, min=values[0] if n else None, p25=quant(.25), p50=quant(.5),
                p75=quant(.75), p90=quant(.9), max=values[-1] if n else None,
                unique_times=len(set(xs)), largest_tie=max(Counter(xs).values(), default=0))


def clock_window(before_ms, after_ms, server_sec):
    """Bounds on server minus local seconds, including integer rounding uncertainty."""
    if not (type(before_ms) is int and type(after_ms) is int and 0 <= after_ms-before_ms <= 3000
            and type(server_sec) is int and 1000000000 < server_sec < 4102444800):
        raise ValueError("invalid clock sample")
    lo = server_sec*1000 - after_ms
    hi = (server_sec+1)*1000 - before_ms
    beyond = lo > 1000 or hi < -1000
    unable = (not beyond) and not (lo >= -1000 and hi <= 1000)
    return dict(lo=lo, hi=hi, width=hi-lo, mid=(lo+hi)//2, rtt=after_ms-before_ms,
                beyond_one_second=bool(beyond), cannot_exclude=bool(unable))


def _wall_clock_window(wall_before, wall_after, server_sec, mono_elapsed):
    """If wall and monotonic durations disagree, widen and flag rather than claim precision."""
    if not (type(wall_before) is int and type(wall_after) is int and type(server_sec) is int
            and type(mono_elapsed) is int and 0 <= mono_elapsed <= 3000
            and -1000 <= wall_after-wall_before <= 3000):
        raise ValueError("invalid bounded clock")
    span = wall_after - wall_before
    inconsistent = span < 0 or abs(span-mono_elapsed) > 250
    out = clock_window(wall_before, wall_after, server_sec)
    if inconsistent:
        out["lo"] -= 3000
        out["hi"] += 3000
        out["width"] = out["hi"] - out["lo"]
        out["mid"] = (out["lo"] + out["hi"]) // 2
        out["rtt"] = max(span, mono_elapsed, 0)
        out["beyond_one_second"] = out["lo"] > 1000 or out["hi"] < -1000
        out["cannot_exclude"] = (not out["beyond_one_second"]) and not (out["lo"] >= -1000 and out["hi"] <= 1000)
    out["mono_wall_disagreement"] = bool(inconsistent)
    return out


def probe_clock(clock, wall, open_url=urllib.request.urlopen):
    before = clock()
    wall_before = wall()
    req = urllib.request.Request("https://clob.polymarket.com/time", headers={"User-Agent": "PolyQuant/research"})
    try:
        with open_url(req, timeout=4) as response:
            body = response.read(44)
    finally:
        after = clock()
        wall_after = wall()
    elapsed = after-before
    if not body or not body.isdigit() or elapsed < 0 or elapsed > 3000 or wall_after-wall_before < -1000:
        raise ValueError("clock response")
    return _wall_clock_window(wall_before, wall_after, int(body.decode()), elapsed)


def frames_compare(first, second):
    a, b = set(first), set(second)
    common = sorted(a & b)
    unchanged = sum(first[t] == second[t] for t in common)
    changed = [first[t] - second[t] for t in common if first[t] != second[t]]
    return dict(comparable=len(common), unchanged=unchanged, changed=len(changed),
                added=len(b-a), removed=len(a-b),
                changed_timestamp_delta=sorted(changed), grouped_changes=len(set(changed)))


def summary(frames):
    errors = sum(bool(f.get("error")) for f in frames)
    clock_errors = sum(bool(f.get("clock_error")) or any(
        isinstance(f.get(k), dict) and f[k].get("error") is True for k in ("clock_before", "clock_after"))
        for f in frames)
    deltas = [z for f in frames for z in f.get("changed_timestamp_delta", [])]
    categories = sorted({k for f in frames for k in f.get("lags_by_category", {})})
    return dict(errors=errors, clock_errors=clock_errors, valid_frames=len(frames)-errors,
                incomplete=bool(errors or clock_errors or len(frames) != 3),
                capacity=None, profit=None, paper_profit=None,
                comparable=sum(f.get("transition", {}).get("comparable", 0) for f in frames),
                changed=sum(f.get("transition", {}).get("changed", 0) for f in frames),
                unchanged=sum(f.get("transition", {}).get("unchanged", 0) for f in frames),
                timestamp_changes=sorted(deltas), changed_timestamp_deltas=sorted(deltas),
                change_stats=lag_stats(deltas) if deltas else None,
                by_category={k: lag_stats([x for f in frames for x in f.get("lags_by_category", {}).get(k, [])])
                             for k in categories})


def frame(rows, raw, request, received, decision, elapsed_ms):
    status, meta = base.audit(rows, raw, request, received, decision)
    if meta.get("agrees_with_legacy") is not True:
        raise ValueError("classification differs from legacy")
    if sum(meta["counts"].values()) != len(status):
        raise ValueError("coverage mismatch")
    seen = Counter(row["asset_id"] for row in raw if isinstance(row, dict) and isinstance(row.get("asset_id"), str))
    by_token = {}
    for row in raw:
        if not isinstance(row, dict): continue
        token = row.get("asset_id")
        if token not in status or seen[token] != 1: continue
        ts = str(row.get("timestamp"))
        if ts.isdecimal(): by_token[token] = int(ts)
    lags_by_category = {}
    for token, ts in by_token.items():
        lags_by_category.setdefault(status[token], []).append(request-ts)
    lags = sorted(request-ts for ts in by_token.values())
    return dict(error=False, categories=meta["counts"], records=meta["records"], lags=lags,
                lag_stats=lag_stats(lags), lags_by_category=lags_by_category,
                by_token=by_token, elapsed_ms=elapsed_ms)


def capture(rows, fetch=scan.request, clock=None, wall=None):
    if clock is None: clock = monotonic_ms
    if wall is None: wall = wall_ms
    tokens = [t for m in rows for t in m["tokens"]]
    if len(tokens) != 80 or len(set(tokens)) != 80:
        raise ValueError("must retain the frozen 80 results")
    payload = [{"token_id": t} for t in tokens]
    mono_start = clock()
    request = wall()
    raw, received = fetch("https://clob.polymarket.com/books", payload)
    received_at = wall()
    decision = wall()
    elapsed = decision-request
    mono_elapsed = clock()-mono_start
    if not (0 <= elapsed <= 3000 and 0 <= mono_elapsed <= 3000
            and abs(elapsed-mono_elapsed) <= 250 and request <= received_at <= decision):
        raise ValueError("invalid local time interval")
    if not isinstance(raw, list):
        raise ValueError("invalid records envelope")
    return frame(rows, raw, request, received_at, decision, elapsed)


def select_rows(rows):
    if not isinstance(rows, list) or not 1 <= len(rows) <= 4096:
        raise ValueError("bad old catalog")
    selected = scan.select(rows, [])
    if len(selected) != 40 or len({t for m in selected for t in m["tokens"]}) != 80:
        raise ValueError("not the original list")
    return selected


def pair_transitions(first,second):
    # Build unordered paired labels only from the anonymous token-level mapping.
    common=sorted(set(first)&set(second))
    return {"paired_unchanged":sum(first[a]==second[a] for a in common),
            "paired_changed":[first[a]-second[a] for a in common if first[a]!=second[a]]}


def group_transitions(first,second):
    groups={}
    changed=[]
    for k in sorted(first):
        if k in second:
            if first[k]==second[k]:
                groups[first[k]]=groups.get(first[k],0)+1
            else:
                changed.append(first[k]-second[k])
    from collections import Counter
    freq=Counter(changed)
    return dict(unchanged=sum(groups.values()),changed=len(changed),
                unchanged_groups=len([n for n in groups.values() if n>1]),
                same_delta_pairs=sum(n for n in freq.values() if n>1),
                different_changed=sum(n for n in freq.values() if n==1),
                changed_delta_counts=[[d,n] for d,n in sorted(freq.items())])


def roster_hash(rows):
    tokens = sorted(t for m in rows for t in m["tokens"])
    return sha256("\n".join(tokens).encode()).hexdigest()


def assert_roster(rows, expected=FROZEN_ROSTER_HASH):
    tokens = sorted(t for m in rows for t in m["tokens"])
    if len(rows) != 40 or len(tokens) != 80 or len(set(tokens)) != 80:
        raise ValueError("wrong roster size")
    if isinstance(expected, str):
        ok = roster_hash(rows) == expected
    else:
        ok = tokens == sorted(expected)
    if not ok: raise ValueError("roster differs from frozen set")
    return tokens


def monotonic_ms():
    return time.monotonic_ns()//1000000


def wall_ms():
    return time.time_ns()//1000000


def run(rows, fetch=scan.request, clock=monotonic_ms, sleep=time.sleep, probe=probe_clock,
        wall=wall_ms, expected=FROZEN_ROSTER_HASH):
    rows = select_rows(rows)
    assert_roster(rows, expected)
    frames = []
    previous = None
    for i in range(3):
        if i: sleep(1)
        try: anchor_before = probe(clock, wall)
        except scan.ERRORS:
            frames.append(dict(error=True, frame_index=i, clock_error=True))
            break
        try: result = capture(rows, fetch, clock, wall)
        except scan.ERRORS:
            frames.append(dict(error=True, frame_index=i, clock_error=False))
            break
        try: anchor_after = probe(clock, wall)
        except scan.ERRORS:
            frames.append(dict(error=True, frame_index=i, clock_error=True))
            break
        view: dict = {k:v for k,v in result.items() if k != "by_token"}
        view.update(frame_index=i, clock_before=anchor_before, clock_after=anchor_after)
        if previous is not None:
            match = frames_compare(previous, result["by_token"])
            view["transition"] = {k:v for k,v in match.items() if k != "changed_timestamp_delta"}
            view["transition"].update(group_transitions(previous, result["by_token"]))
            view["changed_timestamp_delta"] = match["changed_timestamp_delta"]
            # Both timestamp deltas for the same original pair remain public and anonymous.
            view["pair_transitions"] = pair_transitions(previous, result["by_token"])
        previous = result["by_token"]
        frames.append(view)
    return frames


def public_frame(f):
    keys = ("error", "clock_error", "frame_index", "categories", "records", "elapsed_ms",
            "lag_stats", "clock_before", "clock_after", "transition", "changed_timestamp_delta")
    out = {k: f[k] for k in keys if k in f}
    if "lags_by_category" in f:
        out["by_category"] = {k: lag_stats(v) for k, v in f["lags_by_category"].items()}
    for k in ("changed_timestamp_delta", "pair_transitions"):
        if k in f: out[k] = f[k]
    return out


def rebuild_summary(path):
    """Describe only a completed frozen three-frame report; never refetch or invent pair detail."""
    protocols=json.loads((path/"protocol.json").read_text())
    if protocols.get("protocol")!=PROTOCOL or protocols.get("roster_sha256")!=FROZEN_ROSTER_HASH:
        raise ValueError("protocol mismatch")
    frames=json.loads((path/"frames.json").read_text())
    if len(frames)!=3 or any(f.get("error") or not isinstance(f.get("lag_stats"),dict) for f in frames):
        raise ValueError("incomplete raw frames")
    nums=[0,80]
    for i,f in enumerate(frames):
        if f.get("frame_index")!=i: raise ValueError("frame order")
        if not isinstance(f.get("records"),int) or sum(f.get("categories",{}).values())!=80:
            raise ValueError("categories must total 80")
        if f.get("lag_stats",{}).get("n")==f.get("records"):
            nums[1]=f["records"]
    detailed=dict(source_frames="time-trial/frames.json",raw_trial_unchanged=True,
                  pairwise_deltas_recoverable=False,capacity=None,profit=None)
    detailed["by_frame"]=[dict(frame_index=f["frame_index"],categories=f.get("categories"),
                              by_category=f.get("by_category"),lag_stats=f.get("lag_stats"),
                              transition=f.get("transition"),
                              clock_before=f.get("clock_before"),clock_after=f.get("clock_after")) for f in frames]
    return detailed


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--time-pilot", action="store_true", required=True)
    parser.add_argument("--catalog", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    rows = json.loads(args.catalog.read_text())
    rows = select_rows(rows)
    assert_roster(rows)
    args.out.mkdir(mode=0o700, parents=False, exist_ok=False)
    def save(name, data):
        with (args.out/name).open("x") as f:
            json.dump(data, f, ensure_ascii=False, allow_nan=False, default=str)
    save("protocol.json", dict(protocol=PROTOCOL, start_ms=wall_ms(), roster_sha256=FROZEN_ROSTER_HASH))
    frames = run(rows)
    total = summary(frames)
    save("frames.json", [public_frame(f) for f in frames])
    safe = {k:v for k,v in total.items() if k != "changed_timestamp_deltas"}
    save("summary.json", safe)
    # Keep the measured detail in a new report, not in the immutable raw trial.
    # Raw trial artifacts are immutable. Detailed results use their own new report only.
    detailed = {k:v for k,v in total.items() if k != "timestamp_changes"}
    if any("pair_transitions" in f for f in frames):
        detailed["pairwise_comparison_available"] = True
        detailed["per_frame"] = [{k:f[k] for k in ("frame_index","categories","lag_stats","by_category","transition","changed_timestamp_delta","pair_transitions") if k in f} for f in frames]
    else:
        detailed["pairwise_comparison_available"] = False
    save("summary-v2.json", detailed)
    print(json.dumps(detailed, ensure_ascii=False))
    if total["incomplete"]: raise SystemExit(2)


if __name__ == "__main__":
    main()
