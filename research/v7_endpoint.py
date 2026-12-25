"""Bounded endpoint comparison: one batch /books then single /book calls for the same fixed 20 tokens. Read-only; unchanged gates."""
from collections import Counter
from hashlib import sha256
from math import ceil
import argparse, json, time, urllib.parse, urllib.request
from pathlib import Path
import v7_scan as scan
import v7_time as tm
import v7_diagnose as base

PROTOCOL = "ladder-endpoint-v1"
MAX_SINGLE = 20
ENDPOINT_ROSTER_SHA256 = "774b338b7e63551d4abf6432788498e9d0c4139a83fabd1ebd7def2ac02edf4c"


def _snapshot(rows, raw, request, received, decision, elapsed_ms, expected=None):
    """Per-token minimal facts retained only in memory during a call; no raw quotes persisted."""
    if expected is None:
        if len(rows) != 10 or sum(len(m["tokens"]) for m in rows) != 20:
            raise ValueError("frozen endpoint subset is 20 tokens")
        expected = [t for m in rows for t in m["tokens"]]
    status, meta = base.audit(rows, raw, request, received, decision)
    if set(status) != set(expected):
        raise ValueError("unexpected audit roster")
    if meta.get("agrees_with_legacy") is not True:
        raise ValueError("audit differs from original validation")
    seen = Counter(r.get("asset_id") for r in raw if isinstance(r,dict))
    facts = {}
    for r in raw:
        if not isinstance(r,dict): continue
        token = r.get("asset_id")
        if token not in status or seen[token] != 1: continue
        ts = str(r.get("timestamp"))
        h = r.get("hash")
        if not ts.isdecimal() or not isinstance(h,str) or not h: continue
        facts[token] = dict(timestamp=int(ts), hash=h)
    return dict(request=request, received=received, decision=decision, elapsed_ms=elapsed_ms,
                status=status, counts=meta["counts"], records=meta["records"], facts=facts)


def _classify_delta(single, batch):
    """Independent diagnostics only; do not compare gate outcomes beyond original rules."""
    if "timestamp" not in single or "timestamp" not in batch: return "missing_time"
    delta = single["timestamp"] - batch["timestamp"]
    if delta == 0: return "same_timestamp"
    if delta > 0: return "single_newer"
    return "batch_newer"


def run(rows, fetch_batch, fetch_single, clock=tm.monotonic_ms, wall=tm.wall_ms):
    """Fetch one batch and at most one single GET per prespecified token, then stop on error."""
    tokens = [t for m in rows for t in m["tokens"]]
    if len(tokens) != 20 or len(set(tokens)) != 20:
        raise ValueError("frozen endpoint subset is 20 tokens")
    payload = [{"token_id": t} for t in tokens]
    m0 = clock(); req = wall(); raw, rec = fetch_batch("https://clob.polymarket.com/books", payload)
    dec = wall(); mono = clock()-m0; elapsed = dec-req
    if not (0 <= elapsed <= 3000 and 0 <= mono <= 3000 and abs(elapsed-mono) <= 250 and req <= rec <= dec):
        raise ValueError("invalid batch local time")
    batch = _snapshot(rows, raw, req, rec, dec, elapsed)
    pairs = {}
    for token in tokens:
        m0 = clock(); req = wall()
        try:
            raw1, rec1 = fetch_single(token)
            dec1 = wall(); elapsed1 = dec1-req; mono1 = clock()-m0
            rec1_at = rec1
            if not (0 <= elapsed1 <= 3000 and 0 <= mono1 <= 3000 and abs(elapsed1-mono1) <= 250 and req <= rec1_at <= dec1):
                raise ValueError("invalid single local time")
            if not isinstance(raw1, dict) or raw1.get("asset_id") != token:
                raise ValueError("single response identity")
            statuses, meta = base.audit(rows, [raw1], req, rec1_at, dec1)
            if (meta.get("agrees_with_legacy") is not True or meta.get("records") != 1
                    or meta.get("malformed") or meta.get("unexpected") or statuses.get(token) == "not_returned"):
                raise ValueError("single envelope or identity")
            st = statuses[token]
        except Exception as exc:
            pairs[token] = dict(error=True, error_type=type(exc).__name__)
            break
        h = raw1.get("hash"); ts = str(raw1.get("timestamp"))
        facts = {"timestamp": int(ts), "hash": h} if ts.isdecimal() and isinstance(h, str) and h else None
        pairs[token] = dict(error=False, request=req, received=rec1_at, decision=dec1, elapsed_ms=elapsed1,
                            timestamp=facts["timestamp"] if facts else None, hash=facts["hash"] if facts else None,
                            valid_original=st == base.ACCEPTED, status=st)
    return dict(batch=batch, pairs=pairs, attempted=len(pairs), errors=sum(bool(x.get("error")) for x in pairs.values()))


def single_url(token):
    return "https://clob.polymarket.com/book?" + urllib.parse.urlencode({"token_id": token})


def request_single(token):
    req = urllib.request.Request(single_url(token), headers={"User-Agent":"PolyQuant/research"})
    with urllib.request.urlopen(req, timeout=8) as response:
        raw = response.read(1000001)
        received = tm.wall_ms()
    if len(raw) > 1000000:
        raise ValueError("single response cap")
    return json.loads(raw), received


def summary(rows, trial):
    b = trial["batch"]; pairs = trial["pairs"]
    tokens = [t for m in rows for t in m["tokens"]]
    if len(tokens) != 20 or len(set(tokens)) != 20:
        raise ValueError("frozen endpoint subset is 20 tokens")
    if not set(pairs).issubset(set(tokens)):
        raise ValueError("pair keys outside roster")
    if len(pairs) > MAX_SINGLE:
        raise ValueError("single call limit exceeded")
    if not isinstance(b.get("records"), int) or not 0 <= b["records"] <= 20:
        raise ValueError("batch record count")
    seen = [x for x in pairs.values() if not x.get("error")]
    if any(not isinstance(x.get("status"), str) for x in pairs.values() if not x.get("error")):
        raise ValueError("missing classification")
    same = sum(t in b["facts"] and t in pairs and not pairs[t].get("error")
               and pairs[t].get("hash") == b["facts"][t]["hash"] for t in tokens)
    deltas = [pairs[t]["timestamp"]-b["facts"][t]["timestamp"] for t in tokens
              if t in pairs and not pairs[t].get("error") and t in b["facts"]
              and isinstance(pairs[t].get("timestamp"), int)]
    counts_b = Counter(b["status"].get(t) for t in tokens)
    counts_s = Counter(pairs[t].get("status") for t in tokens if t in pairs)
    return dict(protocol=PROTOCOL, tokens=20, batch_records=b["records"], batch_elapsed_ms=b["elapsed_ms"],
                batch_facts=len(b["facts"]), batch_status=dict(counts_b), single_status=dict(counts_s),
                attempted=len(pairs), single_errors=trial["errors"], single_returned=len(seen),
                batch_valid=counts_b.get(base.ACCEPTED,0), single_valid=counts_s.get(base.ACCEPTED,0),
                same_hash=same, deltas=sorted(deltas), delta_stats=tm.lag_stats(deltas) if deltas else None,
                comparable=len(deltas), complete=len(pairs)==20 and len(seen)==20, capacity=None, profit=None)


def choose_subset(catalog, expected_full=None, expected_subset=None):
    """Fail before any request unless catalog selects exactly the frozen full 80 and its first 20."""
    if expected_full is None: expected_full = tm.FROZEN_ROSTER_HASH
    if expected_subset is None: expected_subset = ENDPOINT_ROSTER_SHA256
    selected = scan.select(catalog, [])
    if len(selected) != 40 or len({t for m in selected for t in m["tokens"]}) != 80:
        raise ValueError("not the original 80-token directory")
    if tm.roster_hash(selected) != expected_full:
        raise ValueError("catalog is not the frozen 80-token roster")
    chosen = selected[:10]
    tokens = [t for m in chosen for t in m["tokens"]]
    if len(chosen) != 10 or len(tokens) != 20 or len(set(tokens)) != 20:
        raise ValueError("subset is not 10 conditions/20 tokens")
    if sha256("\n".join(sorted(tokens)).encode()).hexdigest() != expected_subset:
        raise ValueError("first 10 conditions differ from the frozen subset")
    return chosen


def anonymous_rows(rows, trial):
    """Order-preserving diagnostics without asset ids, hashes or quote levels."""
    out = []
    for i, token in enumerate(t for m in rows for t in m["tokens"]):
        b = trial["batch"]; p = trial["pairs"].get(token)
        bf = b["facts"].get(token); row = dict(index=i, batch_status=b["status"].get(token),
                                              batch_timestamp=bf["timestamp"] if bf else None)
        if p is None: row["single"] = "not_attempted"
        elif p.get("error"): row["single"] = "error"; row["single_error"] = p.get("error_type")
        else:
            row.update(single_status=p.get("status"), single_timestamp=p.get("timestamp"),
                       single_elapsed_ms=p.get("elapsed_ms"),
                       single_minus_batch_ts=(p["timestamp"]-bf["timestamp"]
                                               if bf and isinstance(p.get("timestamp"), int) else None),
                       same_hash=(p.get("hash")==bf["hash"] if bf else None))
        out.append(row)
    return out


def main():
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--endpoint-pilot", action="store_true", required=True)
    ap.add_argument("--catalog", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    args=ap.parse_args()
    rows=json.loads(args.catalog.read_text())
    chosen=choose_subset(rows)
    roster_sha=sha256("\n".join(sorted(t for m in chosen for t in m["tokens"])).encode()).hexdigest()
    assert roster_sha == ENDPOINT_ROSTER_SHA256
    args.out.mkdir(mode=0o700, parents=False, exist_ok=False)
    (args.out/"protocol.json").write_text(json.dumps(dict(protocol=PROTOCOL,start_ms=tm.wall_ms(),
        tokens=20, full_roster_sha256=tm.FROZEN_ROSTER_HASH, roster_sha256=roster_sha,
        endpoints=["https://clob.polymarket.com/books", "https://clob.polymarket.com/book"])))
    trial=run(chosen, scan.request, request_single)
    r=summary(chosen,trial)
    r["roster_sha256"]=roster_sha
    r["at_ms"]=tm.wall_ms()
    safe={k:v for k,v in r.items() if not k.endswith("_tokens") and k not in ("deltas",)}
    (args.out/"display.json").write_text(json.dumps(safe,ensure_ascii=False))
    (args.out/"anonymous.json").write_text(json.dumps(anonymous_rows(chosen,trial),ensure_ascii=False))
    print(json.dumps(safe))


if __name__=="__main__": main()
