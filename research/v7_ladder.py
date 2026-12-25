"""V7.9 research: market depth and same-game nested binary contracts. No order API."""
from collections import Counter, defaultdict
from decimal import Decimal as D, ROUND_CEILING, ROUND_FLOOR, localcontext
from itertools import pairwise

UNIT = D("0.000000001")
QTY = D(100)
BUDGETS = (500, 1000, 5000)
BAD = (KeyError, TypeError, ValueError, ArithmeticError, AttributeError)


def number(x):
    if isinstance(x, bool) or len(str(x)) > 40:
        raise ValueError("invalid number")
    n = D(str(x))
    if not n.is_finite() or n.copy_abs()>10**12 or int(n.as_tuple().exponent) < -9:
        raise ValueError("unsupported precision")
    return n


def verified_axis(m, approval):
    # Never infer team orientation, cancellation rules or overtime from prices.
    required = ("condition", "event", "league", "start", "kind", "tokens", "outcomes",
                "line", "description", "source", "question", "slug", "event_slug")
    if any(not m[k] or approval[k] != m[k] for k in required):
        return None
    if (approval["reviewed"] is not True or type(approval["confirmed"]) is not int
            or not 0 < approval["confirmed"] <= m["confirmed"] or not approval["rule"].strip()):
        return None
    if not all(isinstance(m[k],str) and m[k].strip() for k in ("source","description","question","slug","event_slug")):
        return None
    if any(approval.get(k)!=m.get(k) for k in ("group_title","neg_risk")) or m.get("neg_risk") is not False:
        return None
    if (approval.get("scope")!="full_game" or approval.get("subject")!="game"
            or approval.get("period")!="full" or type(approval.get("overtime")) is not bool
            or approval.get("first_team")!=m["outcomes"][0]):
        return None
    if any(k in m and approval[k]!=m[k] for k in ("period","subject","overtime")):
        return None
    pos, neg = approval["positive"], approval["negative"]
    if pos == neg or set((pos,neg)) != set(m["tokens"]):
        return None
    index = m["tokens"].index(pos)
    labels = m["outcomes"]
    line, threshold = number(m["line"]), number(approval["threshold"])
    if abs(threshold) % 1 != D("0.5") or abs(line) != abs(threshold):
        return None  # no pushes or split outcomes
    if m["kind"] == "totals":
        if line != threshold or line <= 0 or labels[index] != "Over" or labels[1-index] != "Under":
            return None
    elif m["kind"] in ("spreads", "spread"):
        if threshold != (line if index else -line):
            return None  # only verified signed handicap on the first outcome
    else:
        return None
    if approval["axis"] != labels[index] or labels[index] == labels[1-index]:
        return None
    group = (m["event"], m["start"], m["league"], m["kind"], approval["rule"],
             approval["axis"], labels[1-index], m["source"], approval["overtime"],m["event_slug"])
    return group, threshold, pos, neg


def pairs(markets, approvals):
    by_id = defaultdict(list)
    for a in approvals:
        by_id[a["condition"]].append(a)
    groups = defaultdict(list)
    for m in markets:
        try:
            approval, = by_id[m["condition"]]
            spec = verified_axis(m,approval)
            if spec:
                group, threshold, pos, neg = spec
                groups[group].append((threshold,pos,neg))
        except BAD:
            continue
    found = []
    for group in sorted(groups):
        ladder = sorted(groups[group])
        if len({x[0] for x in ladder}) != len(ladder):
            continue
        # X > low OR X < high. At least one wins under the reviewed rules.
        for low,high in pairwise(ladder):
            if len(set(low[1:]+high[1:])) == 4:
                found.append((low[1],high[2]))
    return found


def parse_book(m, raw, request, received, decision):
    if raw.get("neg_risk") is not None and raw["neg_risk"] is not m.get("neg_risk"):
        return None
    if not str(raw["timestamp"]).isdecimal():
        return None
    ts = int(raw["timestamp"])
    if (raw["market"].lower()!=m["condition"] or not 0<m["confirmed"]<=request<=received<=decision
            or not request<=ts<=received or decision-ts>1500 or decision+60000>=m["start"]):
        return None
    minimum, tick, rate = number(raw["min_order_size"]),number(raw["tick_size"]),number(m["rate"])
    if not (minimum>0 and 0<tick<1 and 0<=rate<=1) or not isinstance(raw["asks"],list):
        return None
    levels = {}
    for item in raw["asks"]:
        p,size=number(item["price"]),number(item["size"])
        if p in levels or not 0<p<1 or p%tick or size<=0:
            return None
        levels[p]=(size/4).quantize(UNIT,rounding=ROUND_FLOOR)
    best = min(levels,default=None)
    cap = best+min(D("0.02"),best*D("0.03")) if best else D(0)
    return dict(levels=sorted(levels.items()), best=best, cap=cap, rate=rate,
                minimum=minimum, ts=ts, request=request,received=received,decision=decision,
                event=m["event"], condition=m["condition"])


def books(markets, raw, request, received, decision):
    if not isinstance(raw,list):
        return {}
    matches=defaultdict(list)
    for b in raw:
        if isinstance(b,dict) and isinstance(b.get("asset_id"),str):
            matches[b["asset_id"]].append(b)
    counts=Counter(t for m in markets for t in m["tokens"])
    out={}
    for m in markets:
        for token in m["tokens"]:
            if counts[token]!=1 or len(matches[token])!=1:
                continue
            try:
                q=parse_book(m,matches[token][0],request,received,decision)
                if q is not None:
                    out[token]=q
            except BAD:
                continue
    return out


def fill(q,cap,*,budget=None,quantity=None):
    """Budget includes fees. Debit both principal and fee conservatively."""
    if (budget is None)==(quantity is None):
        raise ValueError("provide exactly one limit")
    with localcontext() as ctx:
        ctx.prec=60
        up=lambda x:x.quantize(UNIT,rounding=ROUND_CEILING)
        cost=shares=fees=D(0)
        for p,available in q["levels"]:
            if p>cap:
                break
            fee=up(q["rate"]*p*(1-p))
            if quantity is not None:
                take=min(available,quantity-shares)
            else:
                if budget is None:
                    raise ValueError("missing budget")
                remaining=budget-cost
                qty=(remaining/(p+fee)).quantize(UNIT,rounding=ROUND_FLOOR)
                take=min(available,qty)
                if up(take*p)+up(take*fee)>remaining:
                    take=min(take,max(D(0),((remaining-2*UNIT)/(p+fee)).quantize(UNIT,rounding=ROUND_FLOOR)))
            if take<=0:
                break
            shares+=take
            fees+=up(take*fee)
            cost+=up(take*p)+up(take*fee)
        return (shares,cost,fees) if shares>=q["minimum"] else (D(0),D(0),D(0))


def capacity(q,budget):
    if q is None:
        return "missing"
    shares,cost,_=fill(q,q["cap"],budget=D(budget))
    if not shares:
        return "zero"
    return "full" if budget-cost<=D("0.01") else "partial"


def evaluate(pair,snapshot,caps=None):
    a,b=(snapshot.get(t) for t in pair)
    if not a or not b:
        return dict(reason="missing")
    if a["event"]!=b["event"] or a["condition"]==b["condition"]:
        return dict(reason="identity")
    if abs(a["ts"]-b["ts"])>500:
        return dict(reason="skew")
    if a["best"] is None or b["best"] is None:
        return dict(reason="empty")
    if caps is None:
        caps=(a["cap"],b["cap"])
    result=dict(caps=caps, top_edge=1-a["best"]-b["best"])
    legs=[fill(q,cap,quantity=QTY) for q,cap in zip((a,b),caps)]
    if any(s!=QTY for s,_,_ in legs):
        return dict(result,reason="partial")
    debit=sum(c for _,c,_ in legs)
    net=QTY-debit-D("0.01")*QTY
    return dict(result,reason="positive" if net>0 else "nonpositive",net=net,
                fees=sum(f for _,_,f in legs),orphan=max(c for _,c,_ in legs))
