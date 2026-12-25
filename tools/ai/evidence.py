"""指定服务器已授权的 V7 账本 → 脱敏纸仓证据。路径授权由调用方负责。"""
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import sys
import time

# research 是独立脚本目录，优先使用本仓库的复算器。
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "research"))
try:
    import v7_acceptance as acceptance  # pyright: ignore[reportMissingImports]
finally:
    sys.path.pop(0)


_FIELDS = (
    "goal", "settled", "minimum", "missing_samples", "earliest_utc", "completed",
    "periods", "coverage", "passed_periods", "robust_periods", "rate", "lower",
    "roi", "drawdown", "p95", "slow_profit", "realized_usd", "failed", "qualified",
)
_GATES = {
    "time": "完整观察期不足",
    "heartbeat": "心跳覆盖不足或缺测",
    "sample": "已结算正式纸仓样本不足",
    "hit": "胜率不足或缺测",
    "lower": "保守胜率下界不足或缺测",
    "roi": "净 ROI 不足或缺测",
    "risk": "回撤未达标或缺测",
    "speed": "决策延迟记录不全或 P95 未达标",
    "profit": "尚未在全部要求的周期达到净利目标",
    "stress": "剔除慢速或缺测订单的正收益后，尚未逐期达标",
}


# 仅输出源码中确认过的分类；未知键可能包含外部文本。
_SKIPS = frozenset("late_source decision_ttl seen_ttl non_buy off_roster pre_enrollment "
                   "same_tx in_flight busy queue_expired segment_not_target not_prematch "
                   "metadata_unavailable book_unavailable expired duplicate_event "
                   "price_chase insufficient_depth min_shares mapping_expired mapping_sent "
                   "mapping_duplicate mapping_busy mapping_clock shadow_busy unknown_start "
                   "market_closed market_inactive not_accepting_orders unknown_fee invalid_book "
                   "market_mismatch clock invalid_size missing_tx".split())


def _counts(items, allowed):
    if items is None:
        return None
    counts = {}
    for key, n in items.items():
        if type(n) is not int or n < 0:
            raise ValueError
        key = key if key in allowed else "other"
        counts[key] = counts.get(key, 0) + n
    return counts


def _cohort(snapshot):
    # 报告期末的全局最大组，不代表某次决策时可用的历史。
    largest = snapshot.get("largest_settled_cohort")
    minimum = snapshot.get("min_cohort")
    if largest is None or minimum is None:
        return None
    if type(largest) is not int or type(minimum) is not int or largest < 0 or minimum <= 0:
        raise ValueError
    return dict(largest_settled=largest, minimum=minimum)


def _outside(db, start, cutoff):
    # 旁路只统计原始非目标赛事；补映射、窗口外和截止后结算不混入。
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='lab_quotes'").fetchone():
        return None
    quotes, settled = db.execute("""
        SELECT count(*), count(CASE WHEN resolved>at AND resolved<? AND won IN (0,1) THEN 1 END)
        FROM lab_quotes WHERE origin='outside' AND at>=? AND at<?
    """, (cutoff, start, cutoff)).fetchone()
    return dict(quotes=quotes, settled=settled)


def _target(db, stage, epoch, cutoff, required_rate):
    result = {key: stage[key] for key in _FIELDS}
    days = stage["periods"] * 30
    start = max(epoch, cutoff - days * acceptance.DAY)
    # samples 是入库观察，不含入库前跳过的信号；不读无时间戳的累计 skips。
    observations = paper = 0
    reasons = {}
    rows = db.execute("""
        SELECT reason, count(*), count(CASE WHEN cost>0 THEN 1 END),
               count(CASE WHEN cost=0 THEN 1 END)
        FROM samples WHERE at>=? AND at<? GROUP BY reason
    """, (start, cutoff))
    for reason, n, positive, zero in rows:
        observations += n
        if not isinstance(reason, str) or (positive if reason == "paper" else zero) != n:
            raise ValueError
        if reason == "paper":
            paper = n
        else:
            reasons[reason] = n
    if not 0 <= stage["settled"] <= paper <= observations:
        raise ValueError
    result.update(days=days, required_rate=required_rate,
                  no_entry=_counts(reasons, {"cold_start", "confidence", "risk", "price_chase",
                                             "insufficient_depth", "insufficient_edge", "min_shares"}),
                  outside_shadow=_outside(db, start, cutoff),
                  explanations=[_GATES[key] for key in stage["failed"]],
                  funnel=dict(start_ms=start, observations=observations, paper=paper,
                              settled=stage["settled"]))
    return result


def _unique(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError
    return obj


def _snapshot(path):
    data = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=_unique)
    for stamp in (data["asof_ms"], data["enrolled_ms"], data["engine"]["heartbeat_ms"]):
        if type(stamp) is not int:
            raise ValueError
    if type(data["capital_usd"]) not in (int, float):
        raise ValueError
    for target in data["targets"]:
        if type(target["qualified"]) is not bool:
            raise ValueError
        # False == 0 和 True == 1 不代表快照类型正确。
        if any(type(target.get(key)) is bool for key in _FIELDS if key != "qualified"):
            raise ValueError
    return data


def diagnose(path: str, *, supply=False) -> dict:
    """ok 只表示复算成功，不表示达标。失败不发布局部结论、路径或异常。"""
    try:
        ledger = Path(path).resolve(strict=True)
        snapshot = _snapshot(ledger.with_suffix(".status.json"))
        with closing(sqlite3.connect(ledger.as_uri() + "?mode=ro", uri=True, timeout=1)) as db:
            db.execute("PRAGMA query_only=ON")
            db.execute("BEGIN")
            audit = acceptance.audit(db, snapshot, int(time.time() * 1000))
            if audit["ledger_matches"] is not True:
                raise ValueError
            now, epoch = audit["asof_ms"], audit["epoch_ms"]
            if supply:
                from supply import summarize
                stats = summarize(db, snapshot, epoch, now, acceptance.DAY)
            targets = [_target(db, stage, epoch, now, required)
                       for stage, (_, _, _, required) in zip(
                           audit["targets"], acceptance.STAGES, strict=True)]
        result = dict(ok=True, paper_only=True, live_authorized=False, ledger_matches=True,
                      asof_ms=now, epoch_ms=epoch, age_hours=audit["age_hours"], targets=targets,
                      snapshot_skips_all=_counts(snapshot.get("skips_all"), _SKIPS),
                      snapshot_cohort_180d=_cohort(snapshot),
                      note="仅验收比较字段经核对。累计跳过不是窗口分母；影子报价不是仓位；窗口不相加；无实盘许可。")
        if supply:
            result["supply"] = stats
        json.dumps(result, allow_nan=False)
        return result
    except (OSError, sqlite3.Error, ValueError, TypeError, LookupError, AttributeError,
            ArithmeticError, RuntimeError):
        return dict(ok=False, live_authorized=False, error="evidence_unavailable")


def brief(report):
    """同一次复算的短投影；不重新读取可能已更新的快照。"""
    if not report["ok"]:
        return report
    fields = ("days", "funnel", "no_entry", "outside_shadow", "coverage",
              "missing_samples", "failed", "qualified")
    return {**report, "targets": [{key: row[key] for key in fields} for row in report["targets"]]}


if __name__ == "__main__":
    if len(sys.argv) < 2 or sys.argv[2:] not in ([], ["--brief"], ["--supply"]):
        sys.exit("usage: evidence.py LEDGER [--brief|--supply]")
    report = diagnose(sys.argv[1], supply=sys.argv[2:] == ["--supply"])
    if sys.argv[2:]:
        report = brief(report)
    print(json.dumps(report, ensure_ascii=False, allow_nan=False, separators=(",", ":")))
    sys.exit(0 if report["ok"] else 1)
