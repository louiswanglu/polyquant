"""Paper-only, outcome-blind comparisons over the complete V4 ledger.

Entry fields and globally increasing order IDs must be immutable. Appending later
fills or settling earlier ones never revises an allocation. Retrospective inserts
or truncated ledgers cannot reproduce this property. No strategy sees this output.
"""

from decimal import Decimal as D


POOLS = ("model", "unfiltered", "control")
FILLED = ("pending", "won", "lost")
WINDOW = 6 * 3600000
LEAD = 30 * 60000
PRICE = D("0.03")


def _number(x):
    try:
        v = D(str(x))
    except (ArithmeticError, TypeError, ValueError):
        return None
    return v if v.is_finite() else None


def _identity(r):
    event = r.get("event")
    if type(event) not in (int, str) or not str(event).strip():
        raise ValueError("entry requires event identity")
    return str(event).strip()


def _entry(r):
    """Use entry information only. Missing depth precludes a matched comparison."""
    seen, fill, start = (r.get(k) for k in ("seen_ms", "fill_ms", "start_ms"))
    price, depth = _number(r.get("price_vwap")), _number(r.get("depth_usd"))
    if (not all(type(t) is int for t in (seen, fill, start)) or not 0 <= seen <= fill < start
            or not r.get("segment") or not r.get("wallet") or price is None or not 0 < price < 1
            or depth is None or depth <= 0):
        return None
    return dict(id=r["id"], pool=r["pool"], event=_identity(r), segment=r["segment"],
                wallet=str(r["wallet"]).lower(), fill=fill, start=start, price=price, depth=depth)


def _match(fills):
    """Return pairs of IDs. No payouts, pending flags, probabilities or PnLs here."""
    entries = []
    for pool in ("model", "control"):
        for row in fills[pool]:
            entry = _entry(row)
            if entry is not None:
                entries.append(entry)
    available, used, pairs = [], set(), []
    for m in sorted(entries, key=lambda r: (r["fill"], r["id"])):
        if m["pool"] == "control":
            available.append(m)
            continue
        if m["event"] in used:
            continue
        available = [c for c in available if c["event"] not in used and
                     m["fill"] - c["fill"] <= WINDOW and m["fill"] < c["start"]]
        candidates = []
        for c in available:
            if (c["segment"] != m["segment"] or c["event"] == m["event"]
                    or c["wallet"] == m["wallet"] or c["id"] >= m["id"]):
                continue
            gap = m["fill"] - c["fill"]
            price = abs(m["price"] - c["price"])
            lead = abs((m["start"] - m["fill"]) - (c["start"] - c["fill"]))
            ratio = max(m["depth"], c["depth"]) / min(m["depth"], c["depth"])
            if price <= PRICE and lead <= LEAD and ratio <= 2:
                distance = price/PRICE + D(lead)/LEAD + D(gap)/WINDOW + (ratio - 1)
                candidates.append((distance, c["id"], c["event"]))
        if candidates:
            _, control_id, control_event = min(candidates)
            used.update((m["event"], control_event))
            pairs.append((m["id"], control_id))
    return pairs


def _ratio(x, y):
    return float(x / y) if y else None


def _diff(a, b):
    return float(D(str(a)) - D(str(b))) if a is not None and b is not None else None


def _metrics(rows) -> dict:
    cost = net = brier = market = D(0)
    won = scored = 0
    for r in rows:
        amount, pnl, payout = (_number(r.get(k)) for k in ("cost_usd", "net_usd", "payout"))
        if (amount is None or amount <= 0 or pnl is None or pnl < -amount or payout not in (0, 1)
                or int(r["status"] == "won") != payout):
            raise ValueError("invalid settlement evidence")
        cost += amount
        net += pnl
        won += int(payout)
        prob, price = _number(r.get("probability")), _number(r.get("price_vwap"))
        if prob is not None and 0 <= prob <= 1 and price is not None and 0 < price < 1:
            scored += 1
            brier += (prob - payout)**2
            market += (price - payout)**2
    n = len(rows)
    return dict(settled=n, won=won, win_rate=_ratio(won, n), cost_usd=str(cost),
                net_usd=str(net) if n else None, roi=_ratio(net, cost), brier_n=scored,
                brier=_ratio(brier, scored), market_brier=_ratio(market, scored))


def _joint(pairs) -> dict:
    closed = [(m, c) for m, c in pairs if m["status"] != "pending" and c["status"] != "pending"]
    left, right = (_metrics([pair[i] for pair in closed]) for i in range(2))
    net = D(left["net_usd"]) - D(right["net_usd"]) if closed else None
    return dict(n=len(pairs), settled=len(closed), pending=len(pairs)-len(closed),
                model_roi=left["roi"], control_roi=right["roi"],
                roi_diff=_diff(left["roi"], right["roi"]),
                net_diff_usd=str(net) if net is not None else None)


def compare(orders) -> dict:
    """Consecutive full snapshots, not deltas. Empty samples never imply zero ROI."""
    seen, fills = {}, {k: [] for k in POOLS}
    counts = {k: dict(attempts=0, rejected=0, queued=0) for k in POOLS}
    for r in orders:
        pool, oid, status = r["pool"], r["id"], r["status"]
        if pool not in counts or type(oid) is not int or status not in (*FILLED, "rejected", "queued"):
            raise ValueError("invalid paper order")
        if oid in seen:
            if seen[oid] != r:
                raise ValueError("conflicting order ID")
            continue
        seen[oid] = r
        counts[pool]["attempts"] += 1
        if status in FILLED:
            fills[pool].append(r)
        else:
            counts[pool][status] += 1

    allocation = _match(fills)
    groups = {}
    for k, rows in fills.items():
        metrics = _metrics([r for r in rows if r["status"] != "pending"])
        groups[k] = dict(**counts[k], **metrics, filled=len(rows), pending=len(rows)-metrics["settled"])
    matched = _joint([(seen[i], seen[j]) for i, j in allocation])
    matched.update(unmatched_model=len(fills["model"])-len(allocation),
                   unused_control=len(fills["control"])-len(allocation))

    # For overlapping portfolios, use the first fill of each event in each pool.
    first = {}
    for k in ("model", "unfiltered"):
        first[k] = {}
        for r in sorted(fills[k], key=lambda x: (x["fill_ms"], x["id"])):
            first[k].setdefault(_identity(r), r)
    overlap = [(r, first["unfiltered"][e]) for e, r in first["model"].items() if e in first["unfiltered"]]
    same_source = [(r, u) for r, u in overlap if r.get("source_id") is not None
                   and r["source_id"] == u.get("source_id")]
    raw: dict = dict(roi_diff=_diff(groups["model"]["roi"], groups["unfiltered"]["roi"]))
    for key, pairs in (("same_event", overlap), ("same_source", same_source)):
        joint = _joint(pairs)
        for field in ("n", "settled", "net_diff_usd"):
            raw[key+"_"+field] = joint[field]
    return dict(groups=groups, matched=matched, model_vs_unfiltered=raw,
                limitations=["仅观察性对照，未排除选择偏差、关联钱包与未观察混杂，不代表因果效果。",
                             "收益按已结算投入加权，配对需双方结算；未结、拒单、未配对均可能造成偏差。",
                             "Brier 仅比较同批有预测概率的结算，成交均价是市场概率代理。",
                             "未筛选组整体差异含交易构成影响，同事件不一定是同一方向或来源。",
                             "需完整追加式账本，不允许倒填成交或修改入场证据。"])
