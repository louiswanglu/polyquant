"""V8 T03: event identity, known-at market catalogue and trade resolution.

Pure functions over already validated standard messages. No clock, network,
SQLite or mutable module state is read.
"""
import copy
import json

import v8_types as vt


def _check_time(at_ms):
    if type(at_ms) is not int or at_ms < 0:
        raise ValueError("at_ms")


def _clean(msg):
    """Accept only a validated envelope; store seq is provenance, not body."""
    if type(msg) is not dict:
        raise ValueError("message")
    if "seq" in msg:
        seq = msg["seq"]
        if type(seq) is not int or seq < 0:
            raise ValueError("seq")
        msg = {key: value for key, value in msg.items() if key != "seq"}
    verdict = vt.validate(msg)
    if not verdict["ok"]:
        raise ValueError(verdict["reason"])
    return msg


def _body_text(body):
    return json.dumps(body, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"), allow_nan=False)


def _entry(msg):
    body = copy.deepcopy(msg["body"])
    body["source"] = msg["source"]
    body["known_ms"] = msg["known_ms"]
    body["src_ms"] = msg["src_ms"]
    body["recv_ms"] = msg["recv_ms"]
    return body


def _trade_signature(msg):
    body = msg["body"]
    return (body["block_hash"], body["height"], body["wallet"],
            body["condition"], body["token"], body["side"],
            body["price_u"], body["qty_u"], body["event"], msg["src_ms"])


def _condition_valid(body, at_ms):
    if body["open"] is not True:
        return "not_open"
    if body["confirmed_ms"] > at_ms:
        return "not_confirmed"
    if body["start_ms"] <= at_ms:
        return "started"
    return None


def _identity_unknown(body):
    return (body["tokens"][0] == body["tokens"][1]
            or not body["rules"].strip() or not body["event"].strip())


def _choose(group):
    return min(group, key=lambda m: (m["source"], m["known_ms"],
                                     m.get("seq", -1)))


def catalog(messages, at_ms):
    """Return {by_condition,rejected} from messages known by at_ms.

    Deterministic inputs are already parsed messages. Returned dictionary
    entries are copies of the latest market body plus source provenance and
    the snapshot's at_ms; they are not valid T01 message bodies. The latest
    visible revision wins only when unique and consistent with prior
    revisions. Any identity doubt suspends its complete claimed event. Unknown
    or unconfirmed candidates are counted in rejected, never silently dropped
    from the caller's denominator. Callers must pass the catalogue that was
    known at the trade's own decision time; resolve_trade also refuses a trade
    whose known_ms is later than the catalogue snapshot.
    """
    _check_time(at_ms)
    if type(messages) not in (list, tuple):
        raise ValueError("messages")
    visible_markets = []
    visible_trades = []
    for raw in messages:
        msg = _clean(raw)
        if msg["known_ms"] > at_ms:
            continue
        if msg["kind"] == "market":
            visible_markets.append(msg)
        elif msg["kind"] == "trade":
            visible_trades.append(msg)

    by_condition = {}
    rejected = {}
    versions = {}
    for msg in visible_markets:
        condition = msg["body"]["condition"]
        revision = msg["body"]["revision"]
        variants = versions.setdefault(condition, {}).setdefault(revision, {})
        # Same-key, same-source messages with another source time disagree:
        # T01/T02 keep the first row and its fault, so the identity layer must
        # see that the key is disputed rather than trusting either version.
        key = (_body_text(msg["body"]), msg["src_ms"])
        variants.setdefault(key, []).append(msg)

    events_for = {}
    for msg in visible_markets:
        events_for.setdefault(msg["body"]["condition"], set()).add(
            msg["body"]["event"])

    latest = {}
    conflicted = set()
    for condition in sorted(versions):
        blocks = versions[condition]
        conflict = any(len(variants) > 1 for variants in blocks.values())
        if not conflict:
            chosen = [_choose(next(iter(blocks[revision].values())))
                      for revision in sorted(blocks)]
            if (len({m["body"]["event"] for m in chosen}) != 1
                    or len({tuple(m["body"]["tokens"]) for m in chosen}) != 1
                    or len({m["body"]["rules"] for m in chosen}) != 1):
                conflict = True
        if conflict:
            conflicted.add(condition)
        else:
            latest[condition] = _choose(
                next(iter(blocks[max(blocks)].values())))

    # Any identity doubt suspends the complete claimed event, not just one leg.
    if conflicted:
        blocked_events = set()
        for condition in conflicted:
            blocked_events.update(events_for.get(condition, ()))
        for condition in list(latest):
            if events_for.get(condition, set()) & blocked_events:
                conflicted.add(condition)
                del latest[condition]

    for condition in conflicted:
        rejected[condition] = "identity_unknown"

    for condition in list(latest):
        if _identity_unknown(latest[condition]["body"]):
            conflicted.update(c for c, msg in latest.items()
                              if msg["body"]["event"]
                              == latest[condition]["body"]["event"])
    for condition in conflicted & set(latest):
        rejected[condition] = "identity_unknown"
        del latest[condition]

    by_event = {}
    for condition, msg in latest.items():
        by_event.setdefault(msg["body"]["event"], []).append(condition)
    for event, conditions in by_event.items():
        starts = {latest[c]["body"]["start_ms"] for c in conditions}
        seen_tokens = set()
        overlap = False
        for c in conditions:
            tokens = latest[c]["body"]["tokens"]
            if seen_tokens.intersection(tokens):
                overlap = True
            seen_tokens.update(tokens)
        if len(starts) > 1 or overlap:
            conflicted.update(conditions)
            for c in conditions:
                rejected[c] = "identity_unknown"
                del latest[c]

    # A token is one outcome asset. Reuse by two claimed events makes the
    # identity of both events unique-existence doubtful, so pause both events.
    token_events = {}
    for condition, msg in latest.items():
        for token in msg["body"]["tokens"]:
            token_events.setdefault(token, set()).add(msg["body"]["event"])
    shared = {token for token, events in token_events.items() if len(events) > 1}
    if shared:
        blocked = {event for token in shared for event in token_events[token]}
        for condition in list(latest):
            if latest[condition]["body"]["event"] in blocked:
                conflicted.add(condition)
                rejected[condition] = "identity_unknown"
                del latest[condition]

    trade_groups = {}
    for msg in visible_trades:
        body = msg["body"]
        if body["verified"] is not True:
            continue
        key = (body["chain"], body["tx"], body["log_index"])
        trade_groups.setdefault(key, []).append(msg)
    blocked_events = set()
    conflicted_trade_conditions = set()
    for key, group in trade_groups.items():
        signatures = {_trade_signature(m) for m in group}
        if len(signatures) <= 1:
            continue
        for msg in group:
            blocked_events.add(msg["body"]["event"])
            conflicted_trade_conditions.add(msg["body"]["condition"])
    if blocked_events or conflicted_trade_conditions:
        for condition in list(latest):
            if (condition in conflicted_trade_conditions
                    or events_for.get(condition, set()) & blocked_events):
                rejected[condition] = "identity_unknown"
                del latest[condition]
        for condition in list(rejected):
            if (condition in conflicted_trade_conditions
                    or events_for.get(condition, set()) & blocked_events):
                rejected[condition] = "identity_unknown"

    candidates = {}
    for condition in sorted(latest):
        msg = latest[condition]
        reason = _condition_valid(msg["body"], at_ms)
        if reason is not None:
            rejected[condition] = reason
        else:
            candidates[condition] = msg

    for condition in sorted(candidates):
        entry = _entry(candidates[condition])
        entry["at_ms"] = at_ms
        by_condition[condition] = entry
    return {"by_condition": by_condition, "rejected": dict(sorted(rejected.items()))}


def resolve_trade(msg, catalog):
    """Return {ok,event,reason}; checks token/event against the visible catalogue."""
    try:
        msg = _clean(msg)
    except (ValueError, TypeError):
        return {"ok": False, "event": None, "reason": "invalid_message"}
    if msg["kind"] != "trade":
        return {"ok": False, "event": None, "reason": "invalid_message"}
    if type(catalog) is not dict:
        return {"ok": False, "event": None, "reason": "invalid_catalog"}
    by_condition = catalog.get("by_condition")
    rejected = catalog.get("rejected")
    if type(by_condition) is not dict or type(rejected) is not dict:
        return {"ok": False, "event": None, "reason": "invalid_catalog"}
    body = msg["body"]
    condition = body["condition"]
    if condition in rejected:
        return {"ok": False, "event": None, "reason": rejected[condition]}
    entry = by_condition.get(condition)
    if type(entry) is not dict:
        return {"ok": False, "event": None, "reason": "unknown_condition"}
    if body["event"] != entry.get("event"):
        return {"ok": False, "event": None, "reason": "event_mismatch"}
    tokens = entry.get("tokens")
    if type(tokens) is not list or body["token"] not in tokens:
        return {"ok": False, "event": None, "reason": "token_mismatch"}
    snapshot_ms = entry.get("at_ms")
    if type(snapshot_ms) is int and msg["known_ms"] > snapshot_ms:
        return {"ok": False, "event": None, "reason": "not_yet_known"}
    return {"ok": True, "event": entry["event"], "reason": None}
