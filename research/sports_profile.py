"""Observed sports behaviour only; a candidate is not a verified position history."""

from decimal import Decimal as D


DAY = 86_400_000
SPLIT_MS = 5_000


def _event(rows, daily) -> dict:
    """Merge consecutive fills within five seconds of the first, not a rolling chain."""
    lots = []
    outcomes = set()
    first = rows[0]
    key = first["condition"], first["token"]
    for row in rows:
        asset = row["condition"], row["token"]
        side, ts = row["side"], row["ts_ms"]
        price, size = D(row["price"]), D(row["size"])
        if side not in ("BUY", "SELL") or not (0 < price <= 1 and 0 < size < D("Infinity")):
            raise ValueError("invalid trade")
        if asset == key and row["payout"] is not None and row["resolved_ms"] is not None:
            outcomes.add((row["payout"], row["resolved_ms"]))
        if not lots or lots[-1][:2] != [asset, side] or ts - lots[-1][2] > SPLIT_MS:
            lots.append([asset, side, ts, D(0), D(0)])
            daily[ts // DAY] = daily.get(ts // DAY, 0) + 1
        lots[-1][3] += size
        lots[-1][4] += size * price

    _, direction, start, initial, cost = lots[0]
    invalid = direction != "BUY" or len(outcomes) > 1
    balances, last_buy = {}, {}
    sold = D(0)
    early = reverse = overlap = cross = False
    for asset, side, ts, size, _ in lots:
        cross |= asset[0] != key[0]
        balance = balances.get(asset, D(0))
        if side == "BUY":
            reverse |= any(a[0] == asset[0] and a != asset for a in balances)
            overlap |= any(a[0] == asset[0] and a != asset and b > 0 for a, b in balances.items())
            balances[asset] = balance + size
            last_buy[asset] = ts
        else:
            invalid |= size > balance
            balances[asset] = balance - size
            early |= asset in last_buy and ts - last_buy[asset] <= 300_000
            if asset == key:
                sold += size  # FIFO: later top-ups cannot restore the first lot.

    roi = None
    if outcomes:
        payout, resolved = next(iter(outcomes))
        invalid |= payout not in ("0", "1") or resolved < start or any(
            r["ts_ms"] > resolved for r in rows if (r["condition"], r["token"]) == key)
        if not invalid:
            roi = D(payout) * initial / cost - 1
    return dict(invalid=invalid, early_sell=early, reverse=reverse, overlap=overlap,
                cross_market=cross, retained=sold * 5 <= initial, roi=roi)


def profile(rows, cutoff_ms) -> dict:
    """One wallet and segment. resolved_ms must mean first known payout time.

    No evidence of sales is only a retention proxy. Transfers, splits and
    missing fills cannot be ruled out. ROI uses source VWAP, not copy fills.
    """
    groups, daily = {}, {}
    wallets = set()
    for row in rows:
        if row["seen_ms"] > cutoff_ms or row["ts_ms"] > cutoff_ms:
            continue
        wallets.add(row["wallet"])
        if row["resolved_ms"] is not None and row["resolved_ms"] > cutoff_ms:
            row = dict(row, payout=None, resolved_ms=None)
        groups.setdefault(row["event"], []).append(row)
    if len(wallets) > 1:
        raise ValueError("expected one wallet")
    # Do not treat a top-up of a known older position as a new entry.
    data = [_event(group, daily) for group in groups.values()
            if group[0]["ts_ms"] >= cutoff_ms - 90 * DAY]
    settled = [e for e in data if e["roi"] is not None]
    n, total = len(settled), len(data)
    returns = sorted((e["roi"] for e in settled), reverse=True)
    trimmed = returns[3:]
    held = sum(e["retained"] for e in settled)
    counts = {k + "_events": sum(e[k] for e in data)
              for k in ("invalid", "early_sell", "reverse", "overlap", "cross_market")}
    peak = max(daily.values(), default=0)
    reasons = []
    if n < 50:
        reasons.append("insufficient_resolved_events")
    if counts["invalid_events"]:
        reasons.append("inconsistent_path")
    if n * 5 < total * 4:
        reasons.append("low_resolution_coverage")
    if held * 5 < n * 4:
        reasons.append("low_retention")
    for feature in ("early_sell", "overlap", "reverse", "cross_market"):
        if counts[feature + "_events"] * 10 > total:
            reasons.append("high_" + feature)
    if peak >= 100:  # Exploratory UTC-day density veto, not a bot diagnosis.
        reasons.append("high_density")
    if not trimmed or sum(trimmed) <= 0:
        reasons.append("nonpositive_trimmed_roi")
    return dict(candidate=not reasons, reasons=reasons, events=total, resolved_events=n,
                history_verified=False, retained_events=held, decisions=sum(daily.values()),
                peak_daily_decisions=peak, unresolved_or_invalid_events=total - n,
                resolution_coverage=n / total if total else None,
                retention_ratio=held / n if n else None,
                gross_roi=str(sum(returns) / n) if n else None,
                trimmed_gross_roi=str(sum(trimmed) / len(trimmed)) if trimmed else None,
                **counts)
