"""V8 T01: exact decimal units, strict envelope parsing and composite keys.

Pure functions only. No network, clock, environment, database or mutable global state.
"""
import json

D = 1_000_000_000
INT64_MIN = -(2 ** 63)
INT64_MAX = 2 ** 63 - 1
KINDS = ("market", "trade", "book", "odds", "resolve", "health")
ENVELOPE = ("v", "run", "kind", "source", "key", "src_ms", "recv_ms", "known_ms", "body")

BODY_FIELDS = {
    "market": ("event", "condition", "tokens", "segment", "start_ms",
               "confirmed_ms", "open", "rules", "min_u", "rate_u", "revision"),
    "trade": ("event", "condition", "token", "wallet", "cluster", "side",
              "price_u", "qty_u", "chain", "block_hash", "height", "tx",
              "log_index", "verified", "timing_only"),
    "book": ("condition", "token", "epoch", "book_seq", "exchange_ms",
             "asks", "bids", "complete"),
    "odds": ("event", "condition", "rules", "group", "decimal_u", "tokens"),
    "resolve": ("event", "condition", "rules", "tokens", "payout_u",
                "closed", "verified"),
    "health": ("stream", "state", "since_ms", "reason"),
}

# Types are exact: bool subclasses int in Python and is never a quantity or time.
ID = "id"
TYPE_NAMES = {
    "market": {"event": ID, "condition": ID, "tokens": "tokens",
               "segment": ID, "start_ms": "ms", "confirmed_ms": "ms",
               "open": "bool", "rules": ID, "min_u": "amount",
               "rate_u": "amount", "revision": "revision"},
    "trade": {"event": ID, "condition": ID, "token": ID, "wallet": ID,
              "cluster": "nullable_id", "side": "side", "price_u": "amount",
              "qty_u": "amount", "chain": ID, "block_hash": ID,
              "height": "count", "tx": ID, "log_index": "index",
              "verified": "bool", "timing_only": "bool"},
    "book": {"condition": ID, "token": ID, "epoch": ID, "book_seq": "count",
             "exchange_ms": "ms", "asks": "levels", "bids": "levels",
             "complete": "bool"},
    "odds": {"event": ID, "condition": ID, "rules": ID, "group": ID,
             "decimal_u": "decimal_pair", "tokens": "tokens"},
    "resolve": {"event": ID, "condition": ID, "rules": ID, "tokens": "tokens",
                "payout_u": "payout_pair", "closed": "bool", "verified": "bool"},
    "health": {"stream": ID, "state": "health_state", "since_ms": "ms",
               "reason": ID},
}


def _is_int(value):
    return type(value) is int and INT64_MIN <= value <= INT64_MAX


def units(text):
    """Parse a nonnegative decimal string with at most 9 places into D-scaled units.

    Booleans, numbers, signs, exponents, padding and tenths of a unit are rejected.
    A single value outside signed 64-bit range is rejected; multiply in wide ints.
    """
    if type(text) is not str or not text or text.strip() != text:
        raise ValueError("units")
    parts = text.split(".")
    if len(parts) > 2:
        raise ValueError("units")
    whole = parts[0]
    fraction = parts[1] if len(parts) == 2 else ""
    if not whole.isascii() or not whole.isdigit():
        raise ValueError("units")
    if len(parts) == 2 and (not fraction.isascii() or not fraction.isdigit()
                            or len(fraction) > 9):
        raise ValueError("units")
    if len(whole) > 1 and whole[0] == "0":
        raise ValueError("units")
    value = int(whole) * D + int(fraction.ljust(9, "0") or "0")
    if value > INT64_MAX:
        raise ValueError("units")
    return value


def make_key(parts):
    """Compact ordered JSON array text; never join with a delimiter."""
    if isinstance(parts, (str, bytes)) or not isinstance(parts, (list, tuple)):
        raise ValueError("key_parts")
    if not parts:
        raise ValueError("key_parts")
    for part in parts:
        if part is None:
            continue
        if type(part) is str:
            if not part:
                raise ValueError("key_part")
            continue
        if type(part) is int and INT64_MIN <= part <= INT64_MAX:
            continue
        raise ValueError("key_part")
    return json.dumps(list(parts), ensure_ascii=False, separators=(",", ":"),
                      allow_nan=False)


def _object_no_duplicate_keys(pairs):
    out = {}
    for key, value in pairs:
        if key in out:
            raise ValueError("duplicate_key")
        out[key] = value
    return out


def parse(raw_text):
    """Parse one envelope from raw text, rejecting duplicate keys at every depth."""
    if type(raw_text) is not str:
        raise ValueError("raw_text")
    try:
        obj = json.loads(raw_text, object_pairs_hook=_object_no_duplicate_keys,
                         parse_constant=_reject_constant)
    except ValueError:
        raise
    except (TypeError, RecursionError) as exc:
        raise ValueError("invalid_json") from exc
    if type(obj) is not dict:
        raise ValueError("not_object")
    verdict = validate(obj)
    if not verdict["ok"]:
        raise ValueError("invalid_message")
    return obj


def _reject_constant(value):
    raise ValueError("non_finite_number")


def _reason(reason):
    return {"ok": False, "reason": reason}


def _is_text(value):
    return type(value) is str and value != ""


def _is_pair_of(value, check):
    return (type(value) is list and len(value) == 2
            and all(check(item) for item in value))


def _valid_value(kind, field, value):
    """Boolean-ish here means type, not business eligibility."""
    spec = TYPE_NAMES[kind][field]
    if spec == ID:
        return _is_text(value)
    if spec == "nullable_id":
        return value is None or _is_text(value)
    if spec == "bool":
        return type(value) is bool
    if spec == "ms":
        return _is_int(value) and value >= 0
    if spec == "amount":
        return _is_int(value) and value >= 0
    if spec == "revision":
        return _is_int(value) and value > 0
    if spec == "count":
        return _is_int(value) and value > 0
    if spec == "index":
        return _is_int(value) and value >= 0
    if spec == "tokens":
        return (type(value) is list and len(value) == 2
                and all(_is_text(token) for token in value))
    if spec == "decimal_pair":
        return _is_pair_of(value, lambda v: _is_int(v) and v >= 0)
    if spec == "payout_pair":
        return _is_pair_of(value, lambda v: _is_int(v) and v >= 0)
    if spec == "levels":
        if type(value) is not list:
            return False
        for row in value:
            if not _is_pair_of(row, lambda v: _is_int(v) and v >= 0):
                return False
        return True
    if spec == "side":
        return value in ("BUY", "SELL")
    if spec == "health_state":
        return value in ("up", "gap", "down")
    raise AssertionError(spec)


def _expected_key(msg):
    body = msg["body"]
    kind = msg["kind"]
    if kind == "market":
        return [body["condition"], body["revision"]]
    if kind == "trade":
        return [body["chain"], body["tx"], body["log_index"]]
    if kind == "book":
        return [body["condition"], body["token"], body["epoch"], body["book_seq"]]
    if kind == "odds":
        return [body["group"], body["condition"], msg["src_ms"]]
    if kind == "resolve":
        return [body["condition"], msg["src_ms"]]
    return [body["stream"], body["since_ms"], body["state"]]


def validate(msg):
    """Return {ok:true,reason:null} or a stable first failure reason; never raises."""
    try:
        return _validate(msg)
    except Exception:
        return _reason("invalid_message")


def _validate(msg):
    if type(msg) is not dict:
        return _reason("not_object")
    for field in ENVELOPE:
        if field not in msg:
            return _reason("missing_field")
    if any(field not in ENVELOPE for field in msg):
        return _reason("unknown_field")
    if type(msg["v"]) is not int or msg["v"] != 1:
        return _reason("bad_version")
    for field in ("run", "source", "key"):
        if not _is_text(msg[field]):
            return _reason("bad_identifier")
    if msg["kind"] not in KINDS or type(msg["kind"]) is not str:
        return _reason("unknown_kind")
    for field in ("src_ms", "recv_ms", "known_ms"):
        if not _is_int(msg[field]) or msg[field] < 0:
            return _reason("bad_time")
    if not (msg["src_ms"] <= msg["recv_ms"] <= msg["known_ms"]):
        return _reason("clock_order")
    if type(msg["body"]) is not dict:
        return _reason("bad_body")
    body = msg["body"]
    fields = BODY_FIELDS[msg["kind"]]
    for field in fields:
        if field not in body:
            return _reason("missing_field")
    if any(field not in fields for field in body):
        return _reason("unknown_field")
    for field in fields:
        if not _valid_value(msg["kind"], field, body[field]):
            return _reason("bad_field_type")
    try:
        expected = make_key(_expected_key(msg))
    except ValueError:
        return _reason("bad_key")
    if msg["key"] != expected:
        return _reason("key_mismatch")
    return {"ok": True, "reason": None}
