"""Candidate paper cohort only. Neither history nor review authorizes live trading."""

from decimal import Decimal as D


DAY = 86_400_000
FEE = D("0.05")
SLIP = D("0.02")
MIN_N = 30
MIN_DAYS = 7


def _event(row):
    value = row["event"]
    if type(value) not in (int, str) or not str(value).strip():
        raise ValueError("missing event")
    return str(value).strip()


def _amount(value):
    x = D(str(value))
    if not x.is_finite():
        raise ValueError("non-finite amount")
    return x


def _metrics(samples, cutoff):
    """Historical equal-dollar first buys; prices and fees are research proxies."""
    rows, events = [], set()
    for s in samples:
        key, ts = _event(s), s["ts_ms"]
        if key in events or type(ts) is not int or not max(0, cutoff - 90 * DAY) <= ts < cutoff:
            return None
        events.add(key)
        price, payout = _amount(s["price"]), _amount(s["payout"])
        if not 0 < price <= 1 or payout not in (0, 1):
            return None
        ask = min(D(1), price + SLIP)
        cost = ask + FEE * ask * (1 - ask)
        rows.append((ts, int(payout), payout / cost - 1))
    rows.sort()
    n = len(rows)
    split = n * 7 // 10
    while split and rows[split-1][0] == rows[split][0]:
        split -= 1
    if split < 21 or n - split < 9:
        return None
    returns = [r for _, _, r in rows]
    first, last = sum(returns[:split]) / split, sum(returns[split:]) / (n-split)
    trimmed = sum(sorted(returns, reverse=True)[3:]) / (n-3)
    if min(first, last, trimmed) <= 0:
        return None
    return dict(n=n, days=len({ts // DAY for ts, _, _ in rows}),
                win_rate=sum(win for _, win, _ in rows)/n, roi=float(sum(returns)/n),
                train_n=split, holdout_n=n-split, train_roi=float(first), holdout_roi=float(last),
                trimmed_roi=float(trimmed), fee_rate=str(FEE), slippage=str(SLIP))


def explore(report) -> dict:
    """Only include fully mapped, non-truncated histories with no hard vetoes.
    Retention is a proxy: absence of observed sales cannot establish ownership.
    A caller must freeze publication before the first forward source trade.
    """
    if (report.get("complete") is not True or report.get("coverage") != 1
            or report.get("reasons") != [] or type(report.get("observed_ms")) is not int):
        return {}
    eligible = {}
    for segment, data in report["segments"].items():
        p, samples = data["profile"], data["samples"]
        # The only exception to existing profile checks is the historical n=50 floor.
        n = len(samples)
        if (n < MIN_N or p["resolved_events"] != n or p["retained_events"] != n
                or n * 5 < p["events"] * 4 or p["events"] < n
                or set(p["reasons"]) - {"insufficient_resolved_events"}
                or any(p[k + "_events"] for k in ("invalid", "early_sell", "reverse", "overlap", "cross_market"))):
            continue
        try:
            metrics = _metrics(samples, report["observed_ms"])
        except (KeyError, TypeError, ArithmeticError, ValueError):
            continue
        if metrics:
            eligible[segment] = dict(samples=samples, metrics=metrics)
    return eligible


def _settled(row):
    """Keep actual paid fees in net and subtract one more for stress."""
    seen, fill, end = row["seen_ms"], row["fill_ms"], row["resolved_ms"]
    if not all(type(t) is int for t in (seen, fill, end)) or not 0 <= seen <= fill < end:
        raise ValueError("unordered timestamps")
    cost, net, fee = (_amount(row[k]) for k in ("cost_usd", "net_usd", "fee_usd"))
    if not 0 <= fee < cost or net < -cost:
        raise ValueError("invalid settled values")
    won = row["status"] == "won"
    if (row["status"] not in ("won", "lost") or (net > -cost) != won
            or row.get("pool", "candidate") != "candidate"):
        raise ValueError("not a candidate settlement")
    return seen, fill, end, cost, net, fee, won


def forward_review(rows) -> dict:
    """One wallet/segment, only settled candidate orders as of review time.
    Keep exact repeats once. Remove all copies of conflicting events, pause on
    invalid evidence, and never count pending paper exposure as realized income.
    """
    events, conflicts, sources = {}, set(), set()
    invalid = duplicates = 0
    for r in rows:
        try:
            key, values = _event(r), _settled(r)
            sources.add((r.get("wallet"), r.get("segment")))
        except (KeyError, TypeError, ArithmeticError, ValueError):
            invalid += 1
            continue
        if key in events:
            if events[key] == values:
                duplicates += 1
            else:
                conflicts.add(key)
        else:
            events[key] = values
    # Order by signal arrival (not settlement); keep all ties at the recent cutoff.
    ordered = sorted((r for k, r in events.items() if k not in conflicts), key=lambda r: r[0])
    n = len(ordered)
    days = len({r[0] // DAY for r in ordered})
    cost = sum((r[3] for r in ordered), D(0))
    net = sum((r[4] for r in ordered), D(0))
    stressed = [r[4] - r[5] for r in ordered]
    stress_net = sum(stressed, D(0))
    trimmed = sum(sorted(stressed, reverse=True)[3:], D(0)) if n > 3 else None
    recent = [r for r in ordered if r[0] >= ordered[-10][0]] if n >= 10 else []
    recent_cost = sum(r[3] + r[5] for r in recent)
    recent_roi = sum(r[4] - r[5] for r in recent) / recent_cost if recent else None
    reasons, stops = [], []
    if invalid or conflicts or len(sources) > 1:
        stops.append("invalid_evidence")
    if n >= 20 and stress_net <= 0:
        stops.append("negative_stress_trend")
    if recent_roi is not None and recent_roi <= D("-0.10"):
        stops.append("recent_drawdown")
    if n < MIN_N:
        reasons.append("insufficient_forward_events")
    if days < MIN_DAYS:
        reasons.append("insufficient_forward_days")
    if n and stress_net <= 0:
        reasons.append("nonpositive_stress_net")
    if trimmed is not None and trimmed <= 0:
        reasons.append("nonpositive_trimmed_stress")
    if recent_roi is not None and recent_roi <= 0:
        reasons.append("recent_decay")
    return dict(n=n, days=days, win_rate=sum(r[6] for r in ordered)/n if n else None,
                roi=float(net/cost) if n else None, net=str(net), stress_net=str(stress_net),
                trimmed_stress_net=str(trimmed) if trimmed is not None else None,
                recent_n=len(recent), recent_roi=float(recent_roi) if recent_roi is not None else None,
                invalid=invalid, conflicts=len(conflicts), duplicates=duplicates,
                reviewable=not (reasons or stops), paused=bool(stops), reasons=stops + reasons)
