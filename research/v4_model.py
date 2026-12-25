"""V4 paper experiment: shrink local excess wins towards the entry price.

Caller must freeze reports before source trades, reject known training events,
and check quote age/liquidity. Holdout results are selection filters, not new
forward evidence. The quality score is a ranking, not a confidence level.
"""

from decimal import Decimal as D
from statistics import median


WINDOW_MS = 90 * 86_400_000
BANDWIDTH = D("0.15")
PRIOR = D(20)
MAX_PRICE = D("0.90")
MIN_SUPPORT = D(10)
MIN_EDGE = D("0.02")
MIN_PROBABILITY = D("0.60")
VERSION = "v4-local-residual-1"


def _decimal(value):
    if not isinstance(value, str) or not 0 < len(value) <= 80:
        raise ValueError("expected decimal string")
    x = D(value)
    if not x.is_finite() or not -80 <= x.adjusted() <= 80:
        raise ValueError("invalid decimal")
    return x


def _cost(price, rate):
    ask = min(D(1), price + D("0.02"))
    return ask + 2 * rate * ask * (1 - ask)


def _history(samples, cutoff):
    if not isinstance(samples, list) or len(samples) < 30 or type(cutoff) is not int or cutoff <= 0:
        raise ValueError("insufficient history")
    unique = {}
    for s in samples:
        event, ts = s["event"], s["ts_ms"]
        if type(event) not in (str, int) or not str(event).strip():
            raise ValueError("missing event")
        key = str(event).strip()
        if key in unique or type(ts) is not int or not max(0, cutoff - WINDOW_MS) <= ts < cutoff:
            raise ValueError("duplicate or out-of-window event")
        for field in ("resolved_ms", "seen_ms"):
            if field in s and not (type(s[field]) is int and ts <= s[field] <= cutoff):
                raise ValueError("unavailable evidence")
        p = _decimal(s["price"])
        if not 0 < p <= 1 or s["payout"] not in ("0", "1"):
            raise ValueError("invalid first fill")
        row = dict(event=key, ts_ms=ts, price=str(p), payout=s["payout"])
        if "source_usd" in s:
            amount = _decimal(s["source_usd"])
            if amount <= 0:
                raise ValueError("invalid first stake")
            row["source_usd"] = str(amount)
        unique[key] = row
    return sorted(unique.values(), key=lambda r: (r["ts_ms"], r["event"]))


def _metrics(rows):
    n = len(rows)
    split = n * 7 // 10
    while split and rows[split-1]["ts_ms"] == rows[split]["ts_ms"]:
        split -= 1
    if split < 21 or n - split < 9:
        raise ValueError("insufficient time split")
    wins = [int(s["payout"]) for s in rows]
    returns = [w / _cost(D(s["price"]), D("0.05")) - 1 for w, s in zip(wins, rows)]
    train = sum(returns[:split]) / split
    hold = sum(returns[split:]) / (n-split)
    trimmed = sum(sorted(returns, reverse=True)[3:]) / (n-3)
    if min(train, hold, trimmed) <= 0:
        raise ValueError("stress test failed")
    return dict(n=n, train_n=split, holdout_n=n-split, train_roi=float(train),
                holdout_roi=float(hold), trimmed_roi=float(trimmed), win_rate=sum(wins)/n,
                holdout_win_rate=sum(wins[split:])/(n-split))


def train(report) -> dict:
    """Return independent per-segment models; never impute missing market labels."""
    if (not isinstance(report, dict) or report.get("complete") is not True
            or report.get("reasons") != [] or report.get("anomaly_count", 0) != 0
            or type(report.get("coverage")) not in (int, float) or not 0.90 <= report["coverage"] <= 1
            or not isinstance(report.get("segments"), dict)):
        return {}
    models = {}
    for segment, data in report["segments"].items():
        try:
            if not isinstance(segment, str) or not segment.strip():
                continue
            p, cutoff = data["profile"], report["observed_ms"]
            rows = _history(data["samples"], cutoff)
            n = len(rows)
            if (set(p["reasons"]) - {"insufficient_resolved_events"} or p["invalid_events"]
                    or not n <= p["events"] <= n * 1.25 or p["resolved_events"] != n
                    or not n * 9 <= p["retained_events"] * 10 <= n * 10
                    or any(p[k + "_events"] * 10 > p["events"] for k in
                           ("early_sell", "reverse", "overlap", "cross_market"))):
                continue
            models[segment] = dict(version=VERSION, observed_ms=cutoff, samples=rows, **_metrics(rows))
        except (KeyError, TypeError, ValueError, ArithmeticError):
            continue
    return models


def score(model, price, fee_rate, source_usd) -> dict:
    """Evaluate a point-in-time price. Recheck after slippage using the executable price."""
    reasons = []
    result: dict = dict(eligible=False, reasons=reasons, score=0, probability=None, edge=None,
                  source_multiple=None)
    try:
        x, fee, amount = map(_decimal, (price, fee_rate, source_usd))
    except (ValueError, ArithmeticError):
        reasons.append("invalid_input")
        return result
    if not 0 < x < MAX_PRICE:
        reasons.append("price_out_of_range")
    if not 0 <= fee <= 1:
        reasons.append("invalid_fee")
    if amount < 5:
        reasons.append("tiny_source")
    if reasons:
        return result
    try:
        rows = _history(model["samples"], model["observed_ms"])
        metrics = _metrics(rows)
        if model["version"] != VERSION or any(model[k] != v for k, v in metrics.items()):
            raise ValueError("model mismatch")
    except (KeyError, ValueError, ArithmeticError, TypeError):
        reasons.append("invalid_model")
        return result

    # Estimate E[outcome - historical price | price near x]. Shrinking residuals
    # avoids attributing a higher intrinsic price of nearby favorites to skill.
    weight = residual = D(0)
    amounts = []
    for row in rows:
        p = D(row["price"])
        w = max(D(0), 1 - abs(p - x) / BANDWIDTH)
        weight += w
        residual += w * (D(row["payout"]) - p)
        if "source_usd" in row:
            amounts.append(D(row["source_usd"]))
    if len(amounts) >= 10:
        result["source_multiple"] = float(amount / median(amounts))
    probability = max(D(0), min(D(1), x + residual / (weight + PRIOR)))
    cost = _cost(x, fee)
    edge = probability - cost
    if weight < MIN_SUPPORT:
        reasons.append("insufficient_local_support")
    if probability < MIN_PROBABILITY:
        reasons.append("low_probability")
    if edge < MIN_EDGE:
        reasons.append("insufficient_edge")
    # Stake size is observational only. Do not reward large bets without evidence.
    parts = dict(edge=50 * min(1., max(0., float(edge) / 0.10)),
                 support=25 * min(1., float(weight) / 30),
                 holdout_roi=15 * min(1., metrics["holdout_roi"] / 0.20),
                 holdout_hit=10 * metrics["holdout_win_rate"])
    result.update(eligible=not reasons, score=round(sum(parts.values()), 2), components=parts,
                  probability=float(probability), edge=float(edge), stress_cost=float(cost),
                  support=float(weight), prior_weight=int(PRIOR), bandwidth=float(BANDWIDTH))
    return result
