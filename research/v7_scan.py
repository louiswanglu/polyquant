"""V7.9 bounded public research probe. No subscriptions, keys, orders or existing databases."""
import argparse
from collections import Counter, defaultdict
from datetime import datetime
from decimal import Decimal as D
from http.client import HTTPException
import json
from pathlib import Path
import re
import time
from urllib.parse import urlencode
from urllib.request import Request, urlopen

import v7_ladder as ladder

SPORTS = set("nba wnba nfl nhl mlb cs2 dota2 lol atp wta".split())
ERRORS = ladder.BAD + (OSError, HTTPException)


def now():
    return time.time_ns()//1000000


def array(value):
    return json.loads(value) if isinstance(value,str) else value


def market(event,m,confirmed):
    if any(x.get("live",False) is not False or x.get("ended",False) is not False or x.get("closed") is not False
           or x.get("active") is not True for x in (event,m)):
        raise ValueError("inactive")
    if m.get("acceptingOrders") is not True or m.get("enableOrderBook") is not True:
        raise ValueError("disabled")
    if m["sportsMarketType"] not in ("totals","moneyline","spread","spreads"):
        raise ValueError("kind")
    dt=datetime.fromisoformat(m["gameStartTime"].replace("Z","+00:00"))
    if dt.tzinfo is None or dt.timestamp()*1000<=confirmed+60000:
        raise ValueError("not_prematch")
    event_id=event.get("id")
    if type(event_id) not in (str,int) or not str(event_id).strip():
        raise ValueError("event")
    if m.get("events") and [str(x["id"]) for x in m["events"]] != [str(event_id)]:
        raise ValueError("event")
    tokens=array(m["clobTokenIds"])
    outcomes=array(m["outcomes"])
    if (not isinstance(tokens,list) or not isinstance(outcomes,list) or len(tokens)!=2 or len(outcomes)!=2
            or len(set(tokens))!=2 or len(set(outcomes))!=2
            or not all(isinstance(x,str) and re.fullmatch(r"[1-9][0-9]{0,77}",x) and int(x)<2**256 for x in tokens)
            or not all(isinstance(x,str) and x.strip() for x in outcomes)):
        raise ValueError("tokens")
    cid=m["conditionId"].lower()
    if not re.fullmatch(r"0x[0-9a-f]{64}",cid):
        raise ValueError("condition")
    if m.get("feesEnabled") is False:
        if m.get("feeSchedule") is not None and ladder.number(m["feeSchedule"]["rate"])!=0:
            raise ValueError("fee")
        fee=D(0)
    elif m.get("feesEnabled") is True:
        f=m["feeSchedule"]
        fee=ladder.number(f["rate"])
        if f["takerOnly"] is not True or type(f["exponent"]) is not int or f["exponent"]!=1 or not 0<fee<=1:
            raise ValueError("fee")
    else:
        raise ValueError("fee")
    league=event["slug"].lower().partition("-")[0]
    if league not in SPORTS:
        league="soccer" if any(t.get("slug")=="soccer" for t in event.get("tags") or []) else "other"
    return dict(event=str(event_id),league=league,condition=cid,kind=m["sportsMarketType"],
                start=int(dt.timestamp()*1000),confirmed=confirmed,rate=str(fee),tokens=tokens,outcomes=outcomes,
                line=str(m["line"]) if m.get("line") is not None else None,
                question=m.get("question"),slug=m.get("slug"),event_slug=event["slug"],group_title=m.get("groupItemTitle"),
                neg_risk=m.get("negRisk"),description=m.get("description"),source=m.get("resolutionSource"),
                **{k:m[k] for k in ("period","subject","overtime") if k in m})


def discover(fetch, limit=100):
    """Explicitly flag capped, invalid and missing pages. Never call this total market volume."""
    if not 1<=limit<=100:
        raise ValueError("pilot cap")
    counts=Counter()
    ids,tokens,event_ids=Counter(),Counter(),Counter()
    rows=[]
    cursor=None
    seen=set()
    for _ in range(5):
        size=min(20,limit-counts["events"])
        page,stamp=fetch(cursor,size)
        events=page["events"]
        if not isinstance(events,list) or len(events)>size:
            raise ValueError("event page")
        counts["events"]+=len(events)
        for event in events:
            if isinstance(event,dict):
                event_ids[str(event.get("id"))]+=1
            if not isinstance(event,dict) or not isinstance(event.get("markets"),list):
                counts["missing_event"]+=1
                continue
            for item in event["markets"]:
                counts["contracts"]+=1
                if isinstance(item,dict):
                    ids[str(item.get("conditionId")).lower()]+=1
                    try:
                        assets=array(item.get("clobTokenIds"))
                        if isinstance(assets,list):
                            tokens.update(str(t) for t in assets)
                    except ladder.BAD:
                        pass
                try:
                    rows.append(market(event,item,stamp))
                except ladder.BAD as exc:
                    label=str(exc)
                    counts[label if label in ("event","condition","tokens","fee","kind","inactive","disabled","not_prematch") else "malformed"]+=1
        cursor=page.get("next_cursor")
        if not cursor:
            break
        if not isinstance(cursor,str) or cursor in seen or not events:
            raise ValueError("stalled pagination")
        if counts["events"]>=limit:
            break
        seen.add(cursor)
    counts["page_cap"]=int(bool(cursor))
    unique=[m for m in rows if event_ids[m["event"]]==1 and ids[m["condition"]]==1 and all(tokens[t]==1 for t in m["tokens"])]
    counts["conflict"]=len(rows)-len(unique)
    counts["eligible"]=len(unique)
    return unique,dict(counts)


def candidate_pairs(rows):
    """Unverified ordering hints for human review. Not a settlement implication."""
    groups=defaultdict(list)
    for m in rows:
        try:
            line=ladder.number(m["line"])
            if abs(line)%1!=D("0.5"):
                continue
            labels=m["outcomes"]
            if m["kind"]=="totals" and set(labels)=={"Over","Under"} and line>0:
                idx=labels.index("Over")
                threshold=line
            elif m["kind"] in ("spread","spreads"):
                idx=0
                threshold=-line
            else:
                continue
            key=m["event"],m["start"],m["kind"],labels[idx],labels[1-idx]
            groups[key].append((threshold,m["tokens"][idx],m["tokens"][1-idx]))
        except ladder.BAD:
            continue
    for group in groups.values():
        if len({t[0] for t in group})!=len(group):
            continue
        group.sort()
        for low,high in zip(group,group[1:]):
            yield low[1],high[2]


def select(rows, approvals):
    # Put pre-reviewed adjacent pairs first. Keep both outcomes together; never select by later quotes.
    pairs=ladder.pairs(rows,approvals)
    order={token:i for i,p in reversed(list(enumerate(pairs))) for token in p}
    return sorted(rows,key=lambda m:min(order.get(t,len(pairs)) for t in m["tokens"]))[:40]


def report(rows, approvals, frames, *, catalog=None):
    by_token={t:m for m in rows for t in m["tokens"]}
    # Do not resurrect conflicting ladders by cutting the book request to 80 tokens.
    pairs=[p for p in ladder.pairs(rows if catalog is None else catalog,approvals)
           if all(t in by_token for t in p)]
    primary={}
    for pair in pairs:
        primary.setdefault(by_token[pair[0]]["event"],pair)
    result,details=Counter(),[]
    confirmed=set()
    first=frames[0][1] if frames else {}
    hints=[]
    for a,b in candidate_pairs(rows):
        if (a,b) in pairs:
            continue
        left,right=first.get(a),first.get(b)
        apparent=None
        if left and right and left["best"] and right["best"] and abs(left["ts"]-right["ts"])<=500:
            apparent=left["best"]+right["best"]<1
        hints.append(dict(legs=[a,b],apparent=apparent))
    any_leg,individual={},{}
    events=defaultdict(list)
    for t,m in by_token.items():
        events[m["league"],m["event"]].append(t)
    def buckets():
        return {str(b):dict(full=0,partial=0,zero=0,missing=0) for b in ladder.BUDGETS}
    for (league,event),tokens in events.items():
        group=any_leg.setdefault(league,buckets())
        token_group=individual.setdefault(league,buckets())
        for b in ladder.BUDGETS:
            states=[ladder.capacity(first.get(t),b) for t in tokens]
            for state in states:
                token_group[str(b)][state]+=1
            label=next(k for k in ("full","partial","missing","zero") if k in states)
            group[str(b)][label]+=1
    coverage=Counter(left_missing=0,right_missing=0,both_valid=0,both_full=0,positive=0,first_retested=0)
    for pair in pairs:
        event=by_token[pair[0]]["event"]
        main=primary[event]==pair
        caps=None
        previous=None
        if main:
            for side,t in zip(("left","right"),pair):
                book=first.get(t)
                if book is None:
                    state="missing"
                else:
                    amount=ladder.fill(book,book["cap"],quantity=ladder.QTY)[0]
                    state="full" if amount==ladder.QTY else "partial" if amount else "zero"
                coverage[side+"_"+state]+=1
        for index,(at,frame) in enumerate(frames):
            x=ladder.evaluate(pair,frame,caps)
            result[x["reason"]]+=1
            if main and index==0:
                coverage["both_valid"]+=int(x["reason"] not in ("identity","missing","skew"))
                coverage["both_full"]+=int("net" in x)
                coverage["positive"]+=int(x["reason"]=="positive")
            if x.get("top_edge",0)>0:
                result["apparent"]+=1
            if x["reason"]!="positive":
                previous=None
                continue
            if caps is None:
                caps=x["caps"]
            stamps=tuple(frame[t]["ts"] for t in pair)
            repeat=previous is not None and 1000<=at-previous<=5000 and min(stamps)>=previous+1000
            if repeat and main:
                confirmed.add(event)
                coverage["first_retested"]+=int(index==1)
            details.append(dict(event=event,pair=list(pair),frame=index,primary=main,
                                same_limits_retest=repeat,net=str(x["net"]),fees=str(x["fees"]),
                                single_leg_at_risk=str(x["orphan"]),elapsed_ms=at-previous if repeat and previous is not None else None))
            previous=at
    return dict(any_leg_capacity=any_leg,token_capacity=individual,events=len(events),reviewed_pairs=len(pairs),
                review_candidates=len(hints),unverified_top_inversions=sum(h["apparent"] is True for h in hints),
                review_only=hints,
                primary_events=len(primary),primary=dict(coverage),comparisons=dict(result),
                repeat_snapshot_events=len(confirmed),diagnostics=details,atomic_execution=None,
                missing_tokens=[len(by_token)-len(f) for _,f in frames],
                paper_profit=None,window_complete=False)


def request(url, payload=None):
    body=json.dumps(payload).encode() if payload is not None else None
    req=Request(url,data=body,headers={"User-Agent":"PolyQuant/research","Content-Type":"application/json"})
    with urlopen(req,timeout=8) as response:
        raw=response.read(16000001)
        received=now()
    if len(raw)>16000000:
        raise ValueError("response cap")
    return json.loads(raw,parse_float=D),received


def public_page(cursor,size):
    params=dict(limit=size,tag_slug="sports",closed="false",order="liquidity",ascending="false")
    if cursor:
        params["after_cursor"]=cursor
    return request("https://gamma-api.polymarket.com/events/keyset?"+urlencode(params))


def capture(rows, fetch=request):
    payload=[{"token_id":t} for m in rows for t in m["tokens"]]
    if not 1<=len(payload)<=80:
        raise ValueError("token cap")
    requested=now()
    data,received=fetch("https://clob.polymarket.com/books",payload)
    decision=now()
    return decision,ladder.books(rows,data,requested,received,decision)


def main():
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--public-pilot",action="store_true",required=True)
    ap.add_argument("--out",type=Path,required=True)
    ap.add_argument("--rules",type=Path)
    args=ap.parse_args()
    approvals=json.loads(args.rules.read_text()) if args.rules else []
    args.out.mkdir(mode=0o700,parents=False,exist_ok=False)
    def save(name,data):
        with (args.out/name).open("x") as f:
            json.dump(data,f,ensure_ascii=False,allow_nan=False,default=str)
    save("protocol.json",dict(start_ms=now(),rules=approvals,protocol="ladder-capacity-v1",pilot=True))
    rows,coverage=discover(public_page)
    save("catalog.json",rows)
    chosen=select(rows,approvals)
    frames=[]
    if chosen:
        for i in range(3):
            if i:
                time.sleep(1)
            try:
                frame=capture(chosen)
            except ERRORS:
                coverage["failed_books"]=coverage.get("failed_books",0)+1
                frame=(now(),{})
            save(f"frame-{i}.json",frame)
            frames.append(frame)
    summary=report(chosen,approvals,frames,catalog=rows)
    summary.update(discovery=coverage,selected_tokens=2*len(chosen))
    save("summary.json",summary)
    from ladder_view import project
    save("dashboard.json",project(summary,now()))
    print(json.dumps({k:v for k,v in summary.items() if k not in ("diagnostics","review_only")},ensure_ascii=False))


if __name__=="__main__":
    main()
