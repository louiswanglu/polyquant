"""V8 T06: create targets and advance only inside their bounded decision windows.

Pure functions over already validated inputs. state is the T04 book state; if it
also carries a quotes mapping {target_id: terminal}, that terminal is locked and
returned unchanged. The caller stores the first terminal (T07 does this in the
quotes table), so a later cheaper book cannot replace it.
"""
import copy

import v8_book as bk
import v8_types as vt

D = 1_000_000_000
COPY_HORIZONS = (0, 5000, 15000, 30000, 60000)
MARKET_LEAD_MS = 1_800_000
BEFORE_START_MS = 60_000
CHECK_WINDOW_MS = 1_500
MAX_SOURCE_AGE_MS = 12_000
TERMINAL_KEYS = ("target", "status", "reason", "flags", "book_seq_ref",
                 "check_ms", "age_ms", "coverage_ok")


def _uint(value):
    return type(value) is int and value >= 0


def _text(value):
    return type(value) is str and value != ""


def _view(obj, kind):
    """Accept a standard envelope or a plain body/catalog view."""
    if type(obj) is not dict:
        raise ValueError("message")
    if "kind" in obj:
        if obj["kind"] != kind or type(obj.get("body")) is not dict:
            raise ValueError("message")
        body = dict(obj["body"])
        for name in ("run", "known_ms", "source", "seq", "src_ms", "recv_ms"):
            if name in obj and name not in body:
                body[name] = obj[name]
        return body
    return dict(obj)


def _market_view(market):
    view = _view(market, "market")
    for name in ("event", "condition", "segment", "rules"):
        if not _text(view.get(name)):
            raise ValueError("market")
    tokens = view.get("tokens")
    if (type(tokens) is not list or len(tokens) != 2 or
            not all(_text(token) for token in tokens) or
            tokens[0] == tokens[1]):
        raise ValueError("market_tokens")
    for name in ("start_ms", "confirmed_ms", "revision"):
        if not _uint(view.get(name)) or (name == "revision" and not view[name]):
            raise ValueError("market")
    for name in ("min_u", "rate_u"):
        if not _uint(view.get(name)):
            raise ValueError("market")
    if type(view.get("open")) is not bool:
        raise ValueError("market")
    if not _text(view.get("run")) or not _uint(view.get("known_ms")):
        raise ValueError("market_run_or_known")
    return view


def _ref(ref_u):
    if ref_u is None:
        return None
    if not _uint(ref_u) or not 0 < ref_u < D:
        raise ValueError("ref_u")
    return ref_u


def _target(run, lane, market, token, signal, horizon, trigger, ref_u):
    horizon_ms = horizon
    due = trigger + horizon_ms
    stop = min(due + CHECK_WINDOW_MS, market["start_ms"] - BEFORE_START_MS)
    target_id = vt.make_key([run, lane, market["event"], market["condition"],
                             token, signal, horizon_ms, trigger])
    return {"run": run, "target": target_id, "lane": lane,
            "event": market["event"], "condition": market["condition"],
            "token": token, "signal": signal, "trigger_ms": trigger,
            "due_ms": due, "stop_ms": stop, "horizon_ms": horizon_ms,
            "ref_u": ref_u, "segment": market["segment"]}


def plan(lane, market, signal, ref_u):
    """Return targets sorted by (due_ms, target), or [] for ineligible inputs."""
    if lane not in ("market", "copy"):
        raise ValueError("lane")
    market = _market_view(market)
    _ref(ref_u)
    run = market["run"]
    targets = []
    if lane == "market":
        trigger = market["start_ms"] - MARKET_LEAD_MS
        if trigger < 0:
            raise ValueError("start_ms")
        if not market["open"] or market["confirmed_ms"] > trigger:
            return []
        for token in market["tokens"]:
            targets.append(_target(run, lane, market, token, None, 0,
                                   trigger, ref_u))
    else:
        if signal is None:
            raise ValueError("signal")
        signal_view = _view(signal, "trade")
        for name in ("event", "condition", "token"):
            if not _text(signal_view.get(name)):
                raise ValueError("signal")
        if not _uint(signal_view.get("known_ms")) or not _uint(signal_view.get("src_ms")):
            raise ValueError("signal")
        if not _uint(signal_view.get("seq")):
            raise ValueError("signal_seq")
        if type(signal_view.get("verified")) is not bool:
            raise ValueError("signal")
        if type(signal_view.get("timing_only")) is not bool:
            raise ValueError("signal")
        price = signal_view.get("price_u")
        if not _uint(price) or not 0 < price < D:
            raise ValueError("signal_price")
        if signal_view.get("side") not in ("BUY", "SELL"):
            raise ValueError("signal_side")
        if (signal_view["event"] != market["event"]
                or signal_view["condition"] != market["condition"]
                or signal_view["token"] not in market["tokens"]):
            return []
        if (signal_view["verified"] is not True or signal_view["timing_only"]
                or signal_view["side"] != "BUY"):
            return []
        known, src = signal_view["known_ms"], signal_view["src_ms"]
        if known < src:
            raise ValueError("signal_clock")
        if known - src > MAX_SOURCE_AGE_MS:
            return []
        trigger = max(known, market["confirmed_ms"], market["known_ms"])
        if trigger - src > MAX_SOURCE_AGE_MS:
            return []
        if ref_u is None:
            ref_u = price
        elif ref_u != price:
            raise ValueError("copy_ref_u")
        for horizon in COPY_HORIZONS:
            targets.append(_target(run, lane, market, signal_view["token"],
                                   signal_view["seq"], horizon, trigger, ref_u))
    return sorted(targets, key=lambda item: (item["due_ms"], item["target"]))


def _start_ms(state, target):
    markets = state.get("markets")
    if type(markets) is dict:
        entry = markets.get(target["condition"])
        if type(entry) is dict and _uint(entry.get("start_ms")):
            return entry["start_ms"]
    value = target.get("start_ms")
    if _uint(value):
        return value
    # targets has no start_ms column (01-contracts targets). A stop clipped
    # below due+1500 proves start == stop + 60000 exactly; for unclipped targets
    # start is only known to be >= stop + 60000, which never yields too_close
    # before stop anyway.
    if target["stop_ms"] < target["due_ms"] + CHECK_WINDOW_MS:
        return target["stop_ms"] + BEFORE_START_MS
    return None


def _ordered_flags(flags):
    order = {"subscription_unknown": -1}
    order.update({name: i for i, name in enumerate(bk.REASON_ORDER)})
    return sorted(set(flags), key=lambda name: order.get(name, len(order)))


def _terminal(target, quote, now_ms, coverage):
    return {"target": target["target"], "status": quote["status"],
            "reason": quote["reason"], "flags": list(quote["flags"]),
            "book_seq_ref": quote["book_seq_ref"], "check_ms": now_ms,
            "age_ms": quote["age_ms"], "coverage_ok": coverage}


def _check_target(target, state, now_ms):
    if type(target) is not dict or not _text(target.get("target")):
        raise ValueError("target")
    if target.get("lane") not in ("market", "copy"):
        raise ValueError("target_lane")
    for name in ("run", "event", "condition", "token", "segment"):
        if not _text(target.get(name)):
            raise ValueError("target")
    for name in ("trigger_ms", "due_ms", "stop_ms", "horizon_ms"):
        if not _uint(target.get(name)):
            raise ValueError("target_time")
    if target["due_ms"] != target["trigger_ms"] + target["horizon_ms"]:
        raise ValueError("target_due")
    if target["stop_ms"] > target["due_ms"] + CHECK_WINDOW_MS:
        raise ValueError("target_stop")
    if target.get("signal") is not None and not _uint(target["signal"]):
        raise ValueError("target_signal")
    if target.get("ref_u") is not None and not _uint(target["ref_u"]):
        raise ValueError("target_ref")
    if type(state) is not dict or not _uint(now_ms):
        raise ValueError("state_or_now")
    return _start_ms(state, target)


def advance(target, state, now_ms):
    """WAIT while the window is open elsewhere; otherwise the terminal quote."""
    start = _check_target(target, state, now_ms)
    quotes = state.get("quotes")
    if type(quotes) is dict:
        locked = quotes.get(target["target"])
        if locked is not None and locked != "WAIT":
            return copy.deepcopy(locked)
    # Expiry and the 60-second cutoff come before the not-yet-due wait: when
    # stop was clipped below due the window is empty and must terminalise at
    # stop instead of staying WAIT forever.
    if start is not None and now_ms + BEFORE_START_MS >= start:
        quote = {"status": "MISSING", "reason": "too_close",
                 "flags": ["too_close"], "book_seq_ref": None,
                 "age_ms": None}
        return _terminal(target, quote, now_ms, 0)
    if now_ms >= target["stop_ms"]:
        quote = bk.inspect_book(state, target, now_ms)
        flags = _ordered_flags(list(quote["flags"]) + ["late_check"])
        quote = dict(quote, status="MISSING", reason=flags[0], flags=flags,
                     book_seq_ref=None, age_ms=None)
        return _terminal(target, quote, now_ms, 0)
    if now_ms < target["due_ms"]:
        return "WAIT"
    quote = bk.inspect_book(state, target, now_ms)
    if quote["status"] not in ("OK", "ZERO"):
        return "WAIT"
    if target["lane"] == "copy":
        record = state.get("books", {}).get(target["condition"], {}).get(target["token"])
        exchange = record.get("exchange_ms") if type(record) is dict else None
        if not _uint(exchange) or exchange < target["trigger_ms"]:
            return "WAIT"
    return _terminal(target, quote, now_ms, 1)
