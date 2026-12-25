"""V8 T04: subscription gate and latest-complete book cache.

Pure per-asset state machine. No clock, network, database or module state is
read. The caller passes store message seq (if present) only to report
book_seq_ref; missing seq leaves it null rather than inventing one.
"""
import copy

import v8_types as vt


D = 1_000_000_000
STAGES = ("planned", "requested", "ack")
NOTICE_FIELDS = {"condition", "token", "stage", "at_ms"}
REASON_ORDER = ("identity_unknown", "clock", "gap", "too_close",
                "not_requested", "pending_ack", "absent", "invalid_book",
                "before_confirmation", "stale", "late_check", "empty_asks")


def _fresh():
    return {"v": 1, "subs": {}, "markets": {}, "books": {}}


def _copy_state(state):
    if type(state) is not dict:
        raise ValueError("state")
    if not state:
        return _fresh()
    if (state.get("v") != 1 or type(state.get("subs")) is not dict
            or type(state.get("markets")) is not dict
            or type(state.get("books")) is not dict):
        raise ValueError("state")
    return copy.deepcopy(state)


def _text(value):
    return type(value) is str and value != ""


def _uint(value):
    return type(value) is int and value >= 0


def _clean_message(msg):
    """Validate an envelope, accepting the storage row seq as provenance."""
    if type(msg) is not dict:
        raise ValueError("message")
    if "seq" in msg:
        seq = msg["seq"]
        if not _uint(seq):
            raise ValueError("seq")
        msg = {key: value for key, value in msg.items() if key != "seq"}
    else:
        seq = None
    verdict = vt.validate(msg)
    if not verdict["ok"]:
        raise ValueError(verdict["reason"])
    if seq is not None:
        msg = dict(msg, seq=seq)
    return msg


def _notice(msg):
    if set(msg) != NOTICE_FIELDS:
        raise ValueError("notice")
    if (not _text(msg["condition"]) or not _text(msg["token"])
            or msg["stage"] not in STAGES or not _uint(msg["at_ms"])):
        raise ValueError("notice")
    return msg


def _add_notice(state, notice):
    condition, token = notice["condition"], notice["token"]
    by_token = state["subs"].setdefault(condition, {})
    sub = by_token.setdefault(token, {"planned_ms": None,
                                      "requested_ms": None, "ack_ms": None})
    field = notice["stage"] + "_ms"
    stamp = notice["at_ms"]
    previous = sub[field]
    if previous is not None:
        if previous == stamp:
            return
        raise ValueError("notice_conflict")
    sub[field] = stamp
    p, r, a = sub["planned_ms"], sub["requested_ms"], sub["ack_ms"]
    if ((p is not None and r is not None and p > r)
            or (r is not None and a is not None and r > a)
            or (p is not None and a is not None and p > a)):
        raise ValueError("notice_order")


def _levels_ok(levels, ascending):
    "Prices and sizes are exact positive integers with no repeated level."
    previous = None
    for row in levels:
        price, size = row
        if not (0 < price < D) or size <= 0:
            return False
        if previous is not None:
            if ascending and price <= previous:
                return False
            if not ascending and price >= previous:
                return False
        previous = price
    return True


def _book_ok(body):
    if body["complete"] is not True:
        return False
    if not _levels_ok(body["asks"], True):
        return False
    if not _levels_ok(body["bids"], False):
        return False
    if body["asks"] and body["bids"]:
        if body["bids"][0][0] >= body["asks"][0][0]:
            return False
    return True


def _make_record(msg, valid, reason, facts=()):
    body = msg["body"]
    record = {"state": "valid" if valid else "invalid",
              "reason": None if valid else reason,
              "epoch": body["epoch"], "book_seq": body["book_seq"],
              "exchange_ms": body["exchange_ms"], "recv_ms": msg["recv_ms"],
              "known_ms": msg["known_ms"], "seq_ref": msg.get("seq"),
              "epochs_seen": [], "facts": list(facts)}
    if valid:
        record["asks"] = copy.deepcopy(body["asks"])
        record["bids"] = copy.deepcopy(body["bids"])
        record["complete"] = body["complete"]
    return record


def _same_snapshot(record, msg):
    body = msg["body"]
    return (record["state"] == "valid" and record.get("epoch") == body["epoch"]
            and record.get("book_seq") == body["book_seq"]
            and record.get("exchange_ms") == body["exchange_ms"]
            and record.get("complete") == body["complete"]
            and record.get("asks") == body["asks"]
            and record.get("bids") == body["bids"])


def _apply_book(state, msg):
    body = msg["body"]
    condition, token = body["condition"], body["token"]
    sub = state["subs"].get(condition, {}).get(token)
    # A book that arrived before the subscription was acknowledged is not a
    # later recovery candidate: the next snapshot must follow that ack too.
    if (sub is None or sub.get("ack_ms") is None
            or msg["known_ms"] < sub["ack_ms"]):
        return
    by_token = state["books"].setdefault(condition, {})
    current = by_token.get(token)
    epochs = [] if current is None else list(current.get("epochs_seen", []))
    epoch = body["epoch"]
    if epoch not in epochs:
        epochs.append(epoch)
    problems = []
    if body["exchange_ms"] > msg["recv_ms"]:
        problems.append("clock")
    if not _book_ok(body):
        problems.append("invalid_book")

    def put(valid, facts):
        record = _make_record(msg, valid, None if valid else facts[0], facts)
        record["epochs_seen"] = epochs
        by_token[token] = record

    if current is None:
        put(not problems, problems)
        return

    cur_epoch = current.get("epoch")
    cur_seq = current.get("book_seq")
    if epoch == cur_epoch:
        if current["state"] == "valid":
            if body["book_seq"] == cur_seq:
                if _same_snapshot(current, msg):
                    return
                put(False, ["gap"] + problems)
                return
            if body["book_seq"] != cur_seq + 1:
                put(False, ["gap"] + problems)
                return
            # expected next sequence
            if problems:
                put(False, problems)
                return
            put(True, [])
            return
        # Once an epoch is invalid, sequence continuity is lost. Same-epoch
        # frames, including a repeated invalid frame, are ignored and cannot
        # change the cache. Only a new epoch complete valid book resynchronises.
        return

    # Another epoch. A previously seen old epoch is a late frame and must not
    # replace the current cache. A new epoch needs a complete valid snapshot.
    if epoch in current.get("epochs_seen", []):
        return
    put(not problems, problems)


def _apply_market(state, msg):
    body = msg["body"]
    condition = body["condition"]
    old = state["markets"].get(condition)
    # T03 owns identity selection; this cache only keeps the highest revision
    # context needed for the exchange/confirmation clock.
    if old is not None and (body["revision"], msg["known_ms"]) < (
            old["revision"], old["known_ms"]):
        return
    state["markets"][condition] = {
        "event": body["event"], "tokens": list(body["tokens"]),
        "start_ms": body["start_ms"], "confirmed_ms": body["confirmed_ms"],
        "revision": body["revision"], "known_ms": msg["known_ms"],
        "seq": msg.get("seq")}


def step(state, msg):
    "Apply one standard message or subscription notice; return a new state."
    nxt = _copy_state(state)
    if type(msg) is not dict:
        raise ValueError("message")
    if "stage" in msg:
        _add_notice(nxt, _notice(msg))
        return nxt
    clean = _clean_message(msg)
    if clean["kind"] == "book":
        _apply_book(nxt, clean)
    elif clean["kind"] == "market":
        _apply_market(nxt, clean)
    return nxt


def _check_target(target):
    if type(target) is not dict:
        raise ValueError("target")
    if not _text(target.get("condition")) or not _text(target.get("token")):
        raise ValueError("target")
    for field in ("confirmed_ms", "start_ms"):
        if field in target and not _uint(target[field]):
            raise ValueError("target")


def _result(status, reason, flags, ref, age):
    return {"status": status, "reason": reason, "flags": list(flags),
            "book_seq_ref": ref, "age_ms": age}


def inspect_book(state, target, now_ms):
    """Return the single current quote decision for one target at now_ms.

    status is OK / MISSING / ZERO. A missing book never falls back to a
    previously valid snapshot. flags contains every applicable fact ordered
    by the contract rejection priority; reason is the first one. age_ms is
    now_ms minus the exchange timestamp while a snapshot supplies both clocks.
    """
    if type(state) is not dict:
        raise ValueError("state")
    _check_target(target)
    if not _uint(now_ms):
        raise ValueError("now_ms")
    condition, token = target["condition"], target["token"]
    sub = state.get("subs", {}).get(condition, {}).get(token)
    if sub is None:
        return _result("MISSING", "subscription_unknown",
                       ["subscription_unknown"], None, None)
    requested, acked = sub.get("requested_ms"), sub.get("ack_ms")
    if requested is None or now_ms < requested:
        return _result("MISSING", "not_requested", ["not_requested"], None, None)
    if acked is None or now_ms < acked:
        return _result("MISSING", "pending_ack", ["pending_ack"], None, None)
    record = state.get("books", {}).get(condition, {}).get(token)
    if record is None:
        return _result("MISSING", "absent", ["absent"], None, None)
    exchange, recv, known = (record["exchange_ms"], record["recv_ms"],
                             record["known_ms"])
    valid = record.get("state") == "valid"
    flags = set() if valid else set(
        record.get("facts") or [record.get("reason") or "invalid_book"])
    clock_bad = (exchange > recv or recv > known or now_ms < known
                 or now_ms < exchange)
    if clock_bad:
        flags.add("clock")
    age = now_ms - exchange
    market = state.get("markets", {}).get(condition)
    if market is not None and "confirmed_ms" in market:
        confirmed = market["confirmed_ms"]
    else:
        confirmed = target.get("confirmed_ms")
    if confirmed is None or exchange < confirmed:
        flags.add("before_confirmation")
    if age > 1500:
        flags.add("stale")
    if valid and not record.get("asks"):
        flags.add("empty_asks")
    if flags:
        ordered = [name for name in REASON_ORDER if name in flags]
        primary = ordered[0]
        status = "ZERO" if primary == "empty_asks" else "MISSING"
        ref = record.get("seq_ref") if valid else None
        reported_age = None if clock_bad or not valid else age
        return _result(status, primary, ordered, ref, reported_age)
    return _result("OK", "ok", [], record.get("seq_ref"), age)
