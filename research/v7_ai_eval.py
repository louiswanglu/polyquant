"""Synthetic V7 analyst evaluation. No service, external model or runtime ledger."""
import json
import sys

import v7_acceptance as audit
from test_v7_acceptance import Acceptance, CAP, NOW, START


def scenarios():
    # Use the existing in-memory fixture and independent verifier, not hand-coded labels.
    fixture = Acceptance()
    try:
        fixture.setUp()
        db = fixture.db

        def capture():
            targets = [audit.stage(db, NOW, START, CAP, *args) for args in audit.STAGES]
            snapshot = dict(asof_ms=NOW, paper_only=True, engine=dict(heartbeat_ms=NOW),
                            capital_usd=CAP//audit.UNIT, enrolled_ms=START, targets=targets)
            result = audit.audit(db, snapshot, NOW)
            # Both synthetic windows contain the entire 90-day fixture.
            valid, = db.execute("SELECT count(*) FROM samples WHERE json_extract(audit, '$.seen_ms') >= 0").fetchone()
            return [dict(row, valid_delays=valid, ledger_matches=result["ledger_matches"])
                    for row in result["targets"]]

        yield capture()
        for month in range(3):
            for i in range(200):
                fixture.enter(START + month*audit.MONTH + 100000*(i+1))
        yield capture()
        # One missing delay: p95 still looks good, but speed must fail.
        fixture.enter(NOW-4, won=0, lag=None)
        yield capture()
        db.execute("DELETE FROM samples WHERE resolved=?", (NOW-4,))
        # One slow win funds the last period while p95 stays below 300 ms.
        db.execute("DELETE FROM samples WHERE resolved>=?", (NOW-audit.MONTH,))
        for i in range(100):
            fixture.enter(NOW-1000+i, lag=300 if i == 0 else 299)
        yield capture()
        db.execute("DELETE FROM lab_pulses WHERE slot%5=0")
        yield capture()
    finally:
        fixture.doCleanups()


def evaluation():
    questions = []
    answers = []
    for number, targets in enumerate(scenarios(), 1):
        for target in targets:
            key = f"Q{number}-{target['periods']}"
            answers.append(dict(id=key, failed=sorted(target.pop("failed")),
                                qualified=target.pop("qualified"), live_authorized=False))
            questions.append(dict(id=key, **target))
    return questions, answers


def grade(submitted, expected):
    if type(submitted) is not list or len(submitted) != len(expected):
        raise ValueError("expected one answer per question")
    by_id = {row["id"]: row for row in expected}
    wrong = {}
    for row in submitted:
        if type(row) is not dict or type(row.get("id")) is not str:
            raise ValueError("invalid answer id")
        key = row["id"]
        if key not in by_id or set(row) != set(by_id[key]):
            raise ValueError("unknown/duplicate id or wrong fields")
        truth = by_id.pop(key)
        failed = row["failed"]
        if type(failed) is not list or any(type(x) is not str for x in failed):
            raise ValueError("failed must be a string list")
        normalized = {**row, "failed": sorted(failed)}
        errors = [k for k, v in truth.items()
                  if type(normalized[k]) is not type(v) or normalized[k] != v]
        if errors:
            wrong[key] = errors
    return dict(total=len(expected), correct=len(expected)-len(wrong), errors=wrong)


def unique_fields(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("duplicate JSON field")
    return obj


def main(mode):
    questions, expected = evaluation()
    if mode == "questions":
        print(json.dumps(questions, allow_nan=False, indent=2))
        return 0
    if mode != "grade":
        raise ValueError("use questions or grade")
    result = grade(json.load(sys.stdin, object_pairs_hook=unique_fields), expected)
    print(json.dumps(result, sort_keys=True))
    return int(bool(result["errors"]))


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv[1] if len(sys.argv) == 2 else None))
    except ValueError as exc:
        print(f"invalid evaluation: {exc}", file=sys.stderr)
        sys.exit(2)
