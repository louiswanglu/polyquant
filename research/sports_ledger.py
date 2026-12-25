"""Pre-match, first-observation-only paper ledger. No live orders or redemption."""

from decimal import Decimal as D


STAKE = D(5)
CAPITAL = D(300)
DELAY_MS = 1000
MAX_AGE_MS = 60_000
MAX_CHASE = D("0.02")


def _fill(asks, source, rate):
    """Sweep the first book only. No partial fills; floor shares to millionths."""
    levels = sorted((D(p), D(q)) for p, q in asks)
    if any(not p.is_finite() or not q.is_finite() or not 0 < p < 1 or q <= 0
           for p, q in levels):
        raise ValueError("invalid_book")
    shares = principal = fee = D(0)
    for price, size in levels:
        if price > source + MAX_CHASE:
            raise ValueError("price_chase")
        unit_fee = rate * price * (1 - price)
        unit = price + unit_fee
        remaining = STAKE - principal - fee
        full = size * unit >= remaining
        qty = (remaining * 1_000_000 // unit) / 1_000_000 if full else size
        shares += qty
        principal += qty * price
        fee += qty * unit_fee
        if full and shares > 0 and principal + fee <= STAKE:
            return shares, principal, fee
    raise ValueError("insufficient_depth")


def _entry(s, snapshots):
    start = s["start_ms"]
    if start is None:
        raise ValueError("unknown_start")
    if not 0 <= s["seen_ms"] - s["ts_ms"] <= MAX_AGE_MS:
        raise ValueError("stale_signal")
    due = s["seen_ms"] + DELAY_MS
    if due >= start:
        raise ValueError("not_prematch")
    if s["fee_rate"] is None:
        raise ValueError("unknown_fee")
    source, rate = D(s["price"]), D(s["fee_rate"])
    if not source.is_finite() or not 0 < source < 1:
        raise ValueError("invalid_price")
    if not rate.is_finite() or not 0 <= rate <= 1:
        raise ValueError("invalid_fee")
    book = min((b for b in snapshots if b["ts_ms"] >= due),
               key=lambda b: b["ts_ms"], default=None)
    if book is None:
        raise ValueError("no_book")
    at = book["ts_ms"]
    if not due <= book.get("request_ms", at) <= at:
        raise ValueError("premature_request")
    if not 0 <= at - book.get("exchange_ms", at) <= 5000:
        raise ValueError("stale_exchange_book")
    if at >= start:
        raise ValueError("not_prematch")
    if at - s["ts_ms"] > MAX_AGE_MS:
        raise ValueError("stale_book")
    return at, _fill(book["asks"], source, rate)


def simulate(signals, books, settlements):
    """Return rows in observation order. A rejected first signal also uses the event.

    Capital is allocated in fill order. Only resolved proceeds can be reused;
    exposure is capped at $300 even after wins. Times are milliseconds and
    monetary fields are decimal strings. Conflicting outcomes stay pending.
    """
    snapshots, outcomes = {}, {}
    for b in books:
        snapshots.setdefault((b["condition"], b["token"]), []).append(b)
    for r in settlements:
        key = r["event"], r["condition"], r["token"]
        outcomes.setdefault(key, set()).add((r["resolved_ms"], r["payout"]))

    seen, rows, candidates = set(), [], []
    for s in sorted(signals, key=lambda x: x["seen_ms"]):
        row = dict(s, status="rejected", net_usd=None)
        rows.append(row)
        key = s["event"], s["condition"], s["token"]
        if s["event"] in seen:
            row["reason"] = "duplicate_event"
            continue
        seen.add(s["event"])
        try:
            at, fill = _entry(s, snapshots.get(key[1:], ()))
        except ValueError as exc:
            row["reason"] = str(exc)
            continue
        except (ArithmeticError, TypeError):
            row["reason"] = "invalid_numeric_input"
            continue
        results = outcomes.get(key, set())
        if any(t <= at for t, _ in results):
            row["reason"] = "already_resolved"
            continue
        candidates.append((at, row, fill, results))

    cash, exposure = CAPITAL, D(0)
    releases = []
    for at, row, (shares, principal, fee), results in sorted(candidates, key=lambda x: x[0]):
        while releases and releases[-1][0] <= at:
            _, proceeds = releases.pop()
            cash += proceeds
            exposure -= STAKE
        if cash < STAKE or exposure + STAKE > CAPITAL:
            row["reason"] = "budget"
            continue
        cost = principal + fee
        cash -= cost
        exposure += STAKE
        row.update(status="pending", fill_ms=at, shares=str(shares),
                   price_vwap=str(principal / shares), fee_usd=str(fee), cost_usd=str(cost))
        if not results:
            continue
        resolved = min(t for t, _ in results)
        payouts = {p for _, p in results}
        if payouts not in ({"0"}, {"1"}):
            row["reason"] = "ambiguous_settlement"
            continue
        payout, = payouts
        proceeds = shares * D(payout)
        releases.append((resolved, proceeds))
        releases.sort(reverse=True)
        row.update(status="won" if payout == "1" else "lost", resolved_ms=resolved,
                   payout=payout, proceeds_usd=str(proceeds), net_usd=str(proceeds - cost))
    return rows
