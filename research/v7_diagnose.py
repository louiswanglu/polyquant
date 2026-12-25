"""Read-only rejection classification; never alters the ladder admission rules."""
from collections import Counter
import v7_ladder as ladder

PROTOCOL="ladder-diagnostic-v1"
ACCEPTED="valid"


def _classify(m,raw,request,received,decision):
    # Same order as ladder.parse_book, with explicit absence and envelope reasons.
    if not isinstance(raw,dict):
        return "bad_entry"
    if raw.get("asset_id") not in m["tokens"]:
        return "unexpected_asset"
    try:
        if not 0<m["confirmed"]<=request<=received<=decision or decision+60000>=m["start"]:
            return "premise_failed"
        if raw.get("neg_risk") is not None and raw["neg_risk"] is not m.get("neg_risk"):
            return "neg_risk_mismatch"
        ts=str(raw["timestamp"])
        if not ts.isdecimal():
            return "bad_timestamp"
        ts=int(ts)
        if raw["market"].lower()!=m["condition"]:
            return "market_mismatch"
        if ts<request:
            return "before_request"
        if ts>received:
            return "after_response"
        if decision-ts>1500:
            return "after_cutoff"
        if "asks" not in raw or not isinstance(raw["asks"],list):
            return "bad_schema"
        minimum,tick = ladder.number(raw["min_order_size"]),ladder.number(raw["tick_size"])
        rate=ladder.number(m["rate"])
        if not (minimum>0 and 0<tick<1 and 0<=rate<=1):
            return "bad_schema"
        seen=set()
        for item in raw["asks"]:
            p,size=ladder.number(item["price"]),ladder.number(item["size"])
            if p in seen or not 0<p<1 or p%tick or size<=0:
                return "bad_levels"
            seen.add(p)
        return ACCEPTED
    except ladder.BAD:
        return "bad_schema"


def audit(markets, raw, request, received, decision):
    tokens=[t for m in markets for t in m["tokens"]]
    if len(set(tokens))!=len(tokens):
        return {}, dict(counts={"duplicate_market":len(tokens)},agrees_with_legacy=False,records=0)
    if not isinstance(raw,list):
        blank={"bad_envelope":len(tokens)}
        return {t:"bad_envelope" for t in tokens}, dict(counts=blank,records=0,malformed=0,unexpected=0,agrees_with_legacy=False)
    if not isinstance(decision,int) or not isinstance(request,int) or not isinstance(received,int) or not request<=received<=decision:
        raise ValueError("invalid capture clock")
    seen=Counter()
    malformed=0
    for row in raw:
        if isinstance(row,dict) and isinstance(row.get("asset_id"),str):
            seen[row["asset_id"]]+=1
        else:
            malformed+=1
    known=set(tokens)
    found={}
    for m in markets:
        for token in m["tokens"]:
            if seen[token]==0:
                found[token]="not_returned"
            elif seen[token]>1:
                found[token]="duplicate_response"
            else:
                row=next(v for v in raw if isinstance(v,dict) and str(v.get("asset_id"))==token)
                found[token]=_classify(m,row,request,received,decision)
    counts=Counter(found.values())
    valid=ladder.books(markets,raw,request,received,decision)
    return found,dict(counts=dict(counts),records=len(raw),malformed=malformed,
                      unexpected=sum(n for k,n in seen.items() if k not in known),
                      agrees_with_legacy=set(valid)=={t for t,v in found.items() if v==ACCEPTED})


import argparse
from pathlib import Path
import json
import time
import v7_scan as scan


def now():
    return time.time_ns()//1000000


def time_bins(raw, request, received):
    counts = Counter(unreadable=0, before_request=0, within_window=0, after_response=0)
    for row in raw:
        if not isinstance(row, dict):
            counts["unreadable"] += 1
            continue
        ts = str(row.get("timestamp"))
        if not ts.isdecimal():
            counts["unreadable"] += 1
            continue
        ts = int(ts)
        if ts < request:
            counts["before_request"] += 1
        elif ts > received:
            counts["after_response"] += 1
        else:
            counts["within_window"] += 1
    return dict(counts)


def capture_diagnosis(rows, fetch=scan.request, clock=now):
    payload = [{"token_id": t} for m in rows for t in m["tokens"]]
    if not 1 <= len(payload) <= 80:
        raise ValueError("token cap")
    requested = clock()
    raw, received = fetch("https://clob.polymarket.com/books", payload)
    decision = clock()
    status, meta = audit(rows, raw, requested, received, decision)
    meta.update(requested_ms=requested, received_ms=received, decision_ms=decision,
                elapsed_ms=decision-requested)
    valid = ladder.books(rows, raw, requested, received, decision)
    meta["agrees_with_legacy"] = set(valid) == {t for t, v in status.items() if v == ACCEPTED}
    if isinstance(raw, list):
        meta["bins"] = time_bins(raw, requested, received)
        ages = []
        for row in raw:
            if isinstance(row, dict) and isinstance(row.get("asset_id"), str):
                ts = str(row.get("timestamp"))
                if ts.isdecimal():
                    ages.append(requested - int(ts))
        if ages:
            ages.sort()
            meta["age_ms_min"] = min(ages)
            meta["age_ms_max"] = max(ages)
            meta["age_ms_median"] = ages[len(ages)//2]
    return status, meta, valid



def run(rows, fetch=scan.request, clock=now, sleep=time.sleep):
    expected = [t for m in rows for t in m["tokens"]]
    if not expected or len(set(expected)) != len(expected) or len(expected) > 80:
        raise ValueError("invalid diagnosis roster")
    frames = []
    for i in range(3):
        if i:
            sleep(1)
        try:
            status, meta, valid = capture_diagnosis(rows, fetch, clock)
        except scan.ERRORS:
            frames.append(dict(error=True, threshold_ms=1500, total_tokens=len(expected),
                               response_records=None, categories=None, bins=None))
            continue
        counts = meta["counts"]
        if (not isinstance(counts, dict) or len(valid) != counts.get(ACCEPTED, 0)
                or sum(counts.values()) != len(expected)
                or any(type(n) is not int or n < 0 for n in counts.values())):
            raise ValueError("diagnostic output mismatch")
        frames.append(dict(error=False, threshold_ms=1500, decision_at_ms=meta["decision_ms"],
                           total_tokens=len(expected), categories=counts, bins=meta["bins"],
                           response_records=meta["records"], malformed=meta["malformed"],
                           unexpected=meta["unexpected"], elapsed_ms=meta["elapsed_ms"],
                           agrees_with_legacy=meta["agrees_with_legacy"],
                           age_ms_min=meta.get("age_ms_min"), age_ms_max=meta.get("age_ms_max"),
                           age_ms_median=meta.get("age_ms_median")))
    if len(frames) != 3:
        raise ValueError("frame count")
    return frames


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--diagnose-pilot",action="store_true",required=True)
    parser.add_argument("--catalog",type=Path,required=True)
    parser.add_argument("--out",type=Path,required=True)
    args=parser.parse_args()
    rows=json.loads(args.catalog.read_text())
    if not isinstance(rows,list) or not 1<=len(rows)<=4096:
        raise ValueError("catalog cap")
    rows=scan.select(rows,[])
    if not isinstance(rows,list) or not 1<=len(rows)<=40 or len({t for m in rows for t in m["tokens"]})!=80:
        raise ValueError("selection cap")
    args.out.mkdir(mode=0o700,parents=False,exist_ok=False)
    def save(name,data):
        with (args.out/name).open("x") as f:
            json.dump(data,f,ensure_ascii=False,allow_nan=False,default=str)
    save("protocol.json",dict(protocol=PROTOCOL,start_ms=now(),pilot=True))
    frames=run(rows)
    save("frames.json",frames)
    print(json.dumps(frames,ensure_ascii=False))
    if any(f["error"] for f in frames):
        raise SystemExit(2)


if __name__ == "__main__":
    main()
