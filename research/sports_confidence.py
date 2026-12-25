"""Conservative paper-only screen for a single wallet and pre-match segment.

The caller must freeze *confirmed* first buys before entry (ts_ms is the buy,
not settlement availability). trials counts ALL planned wallet/segment/bin/
parameter comparisons, not just winners. Neither the Wilson approximation
nor a chronological holdout corrects missing data or correlated events.
"""

from decimal import Decimal as D, InvalidOperation
from math import sqrt
from statistics import NormalDist


BUCKET_PROBES = tuple(f"0.{i:02d}" for i in range(4, 90, 5))
MIN_EVENTS = 50
MIN_WIN = 0.70
MAX_PRICE = D("0.90")
SLIPPAGE = D("0.02")


def _number(value):
    if isinstance(value, str):
        try:
            x = D(value)
            if x.is_finite():
                return x
        except InvalidOperation:
            pass
    return None


def bucket_key(price):
    """Fixed half-open five-cent buckets; last tradable bucket [0.85, 0.90)."""
    p = _number(price)
    if p is None or not 0 < p < MAX_PRICE:
        return None
    return f"0.{int(p // D('0.05')) * 5:02d}"


def _wilson(wins, n, z):
    if not n:
        return None
    p = wins / n
    return max(0.0, (p + z*z/(2*n) - z*sqrt((p*(1-p) + z*z/(4*n))/n)) / (1 + z*z/n))


def _stress(p, rate):
    q = min(D(1), p + SLIPPAGE)
    return q + 2 * rate * q * (1 - q)


def evaluate(samples, price, rate, trials=1) -> dict:
    """Reprice equal stakes using the current rate, not historical realized PnL.

    The first 70% must qualify independently, before checking the final 30%.
    Timestamps tied at the boundary stay together in the later partition.
    edge is a stressed lower-bound margin per share, not predicted ROI.
    """
    bucket = bucket_key(price)
    p, fee = _number(price), _number(rate)
    reasons = []
    result: dict = dict(eligible=False, reasons=reasons, n=0, win_rate=None, lower=None,
                  edge=None, bucket=bucket, trials=trials if type(trials) is int else None)
    if p is None or bucket is None:
        reasons.append("price_out_of_range")
    if fee is None or not 0 <= fee <= 1:
        reasons.append("invalid_fee")
    if type(trials) is not int or not 1 <= trials <= 10**12:
        reasons.append("invalid_trials")
    if reasons or p is None or fee is None:
        return result

    unique, conflicts = {}, set()
    invalid = duplicates = 0
    for row in samples:
        if not isinstance(row, dict):
            invalid += 1
            continue
        event, ts = row.get("event"), row.get("ts_ms")
        buy, payout = _number(row.get("price")), _number(row.get("payout"))
        if (type(event) not in (str, int) or not str(event).strip() or type(ts) is not int
                or ts < 0 or buy is None or not 0 < buy <= 1 or payout not in (0, 1)):
            invalid += 1
            continue
        key = str(event).strip()
        record = (ts, buy, int(payout))
        if key in unique:
            if unique[key] == record:
                duplicates += 1
            else:
                conflicts.add(key)
        else:
            unique[key] = record
    # Conflict detection precedes price filtering: never choose the profitable side.
    rows = sorted(r for k, r in unique.items() if k not in conflicts and bucket_key(str(r[1])) == bucket)
    n = len(rows)
    result.update(n=n, conflicts=len(conflicts), duplicates=duplicates, invalid=invalid)
    if invalid:
        reasons.append("invalid_sample")
    if n < MIN_EVENTS:
        reasons.append("insufficient_events")
    if not n:
        return result

    split = n * 7 // 10
    while split and rows[split-1][0] == rows[split][0]:
        split -= 1
    z = -NormalDist().inv_cdf(0.05 / trials)
    cost = float(_stress(p, fee))
    wins = sum(w for _, _, w in rows)
    lower = _wilson(wins, n, z)
    assert lower is not None
    edge = lower - cost
    result.update(wins=wins, win_rate=wins/n, lower=lower, stress_cost=cost, edge=edge,
                  train_n=split, holdout_n=n-split, holdout_start_ms=rows[split][0])
    if split < 35 or n-split < 15:
        reasons.append("insufficient_time_split")
    if edge <= 0:
        reasons.append("nonpositive_edge")
    for name, part in (("train", rows[:split]), ("holdout", rows[split:])):
        if not part:
            continue
        successes = sum(w for _, _, w in part)
        hit = successes / len(part)
        result[name+"_win_rate"] = hit
        if hit < MIN_WIN:
            reasons.append(name+"_low_win_rate")
        if name == "train":
            bound = _wilson(successes, len(part), z)
            result["train_lower"] = bound
            if bound is None or bound <= cost:
                reasons.append("train_low_confidence")
        elif hit <= cost:
            reasons.append("holdout_below_cost")
        returns = sorted((D(w)/_stress(buy, fee) - 1 for _, buy, w in part), reverse=True)
        result[name+"_stress_roi"] = float(sum(returns)/len(part))
        trimmed = returns[3:]
        result[name+"_trimmed_roi"] = float(sum(trimmed)/len(trimmed)) if trimmed else None
        if not trimmed or sum(trimmed) <= 0:
            reasons.append(name+"_trimmed_loss")
    result["eligible"] = not reasons
    return result
