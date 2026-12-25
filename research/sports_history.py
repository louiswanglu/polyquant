"""Bounded CLOSED-position evidence for follow-up, never a sports signal source."""

import argparse
from collections import Counter
import json
from pathlib import Path
import time

from positions import snapshot
from scores import score


def shortlist(profiles, limit):
    # No profit ranking; favour repeated independent events over raw fill counts.
    best = {}
    for p in profiles:
        if (p["events"] < 2 or p["invalid_events"] or p["overlap_events"]
                or p["reverse_events"] or p["early_sell_events"] or p["cross_market_events"]
                or p["peak_daily_decisions"] >= 100):
            continue
        wallet = p["wallet"]
        if len(wallet) != 42 or not wallet.startswith("0x") or any(
                x not in "0123456789abcdef" for x in wallet[2:]):
            raise ValueError("invalid wallet")
        best[wallet] = max(best.get(wallet, 0), p["events"])
    return sorted(best, key=lambda w: (-best[w], w))[:limit]


def collect(wallet, pages, request=snapshot) -> dict:
    rows, complete = request(wallet, pages)
    observed = time.time_ns() // 1_000_000
    groups = list(score(wallet, observed, True, rows)) if complete else []
    return dict(wallet=wallet, observed_ms=observed, complete=complete, positions=rows,
                coarse_scores=groups, history_verified=False)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--frozen", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--limit", type=int, default=5)
    parser.add_argument("--pages", type=int, default=5)
    args = parser.parse_args()
    if not 1 <= args.limit <= 20 or not 1 <= args.pages <= 20:
        parser.error("limit and pages must be 1..20")
    wallets = shortlist(json.loads(args.frozen.read_text())["profiles"], args.limit)
    counts = Counter(requested=len(wallets))
    with args.output.open("x") as out:
        for i, wallet in enumerate(wallets):
            if i:
                time.sleep(0.5)
            try:
                record = collect(wallet, args.pages)
            except (OSError, ValueError, TypeError, KeyError, ArithmeticError) as exc:
                record = dict(wallet=wallet, error=type(exc).__name__)
                counts["errors"] += 1
            else:
                counts["complete" if record["complete"] else "truncated"] += 1
                counts["positions"] += len(record["positions"])
            print(json.dumps(record, allow_nan=False), file=out, flush=True)
    print(json.dumps(counts))
    if counts["errors"]:
        raise SystemExit("some snapshots failed; see isolated evidence")


if __name__ == "__main__":
    main()
