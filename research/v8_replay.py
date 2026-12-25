"""T07: deterministic offline replay of one synthetic input cut through T02–T06."""
import heapq

import v8_book as bk
import v8_depth as vd
import v8_identity as ident
import v8_store as st
import v8_targets as tg
import v8_types as vt

STREAM = "replay"
BUDGETS_USD = (100, 200, 500, 1000, 2500, 5000)


def _inputs(messages, manifest):
    if type(manifest) is not dict or manifest.get("lane") not in ("market", "copy"):
        raise ValueError("lane")
    if (manifest.get("phase") not in ("demo", "synthetic")
            or manifest.get("mode", "synthetic") not in ("demo", "synthetic")):
        raise ValueError("synthetic_only")
    asof = manifest.get("asof_ms")
    if type(asof) is not int or not 0 <= asof < vt.INT64_MAX:
        raise ValueError("asof_ms")
    if type(messages) not in (list, tuple):
        raise ValueError("messages")
    visible = []
    for msg in messages:
        verdict = vt.validate(msg)
        if not verdict["ok"]:
            raise ValueError(verdict["reason"])
        if msg["run"] != manifest.get("run"):
            raise ValueError("run_mismatch")
        if msg["known_ms"] <= asof:
            visible.append(msg)
    return visible


def _notices(subscriptions):
    if type(subscriptions) is not list:
        raise ValueError("subscriptions")
    by_time = {}
    seen = set()
    for sub in subscriptions:
        if type(sub) is not dict or set(sub) != {
                "condition", "token", "planned_ms", "requested_ms", "ack_ms"}:
            raise ValueError("subscription")
        asset = sub["condition"], sub["token"]
        if not all(type(x) is str and x for x in asset) or asset in seen:
            raise ValueError("subscription_asset")
        seen.add(asset)
        previous = 0
        for stage in bk.STAGES:
            at = sub[stage + "_ms"]
            if at is not None:
                if type(at) is not int or previous is None or not previous <= at <= vt.INT64_MAX:
                    raise ValueError("notice_order")
                by_time.setdefault(at, []).append(dict(condition=asset[0], token=asset[1],
                                                       stage=stage, at_ms=at))
            previous = at
    return by_time


def _fills(target, terminal, market, asks):
    status = terminal["status"]
    if status == "OK" and target["lane"] == "market":
        target["ref_u"] = asks[0][0]
    for usd in BUDGETS_USD:
        budget = usd * vt.D
        if status == "OK":
            result = vd.fill(asks, target["ref_u"], market["rate_u"], market["min_u"], budget)
        else:
            amount = 0 if status == "ZERO" else None
            result = dict(state=status, reason=terminal["reason"], cost_u=amount,
                          fee_u=amount, shares_u=amount, worst_u=None)
        yield dict(result, target=target["target"], budget_u=budget, policy=f"fixed-{usd}")


def _order(target):
    return target["due_ms"], target["target"]


class _Replay:
    def __init__(self, manifest, notices, stored, conflicts):
        self.run_name = manifest["run"]
        self.lane = manifest["lane"]
        self.asof = manifest["asof_ms"]
        self.notices = notices
        self.by_time = {}
        # T02 returns seq order. Preserve that order inside each known-ms bucket.
        for msg in stored:
            self.by_time.setdefault(msg["known_ms"], []).append((msg["seq"], 0, msg))
        # T02 does not allocate seqs for disputes. Insert each immediately
        # after the last original envelope preceding it in this batch.
        for at, records in conflicts.items():
            bucket = self.by_time.setdefault(at, [])
            bucket.extend(records)
            bucket.sort(key=lambda item: item[:2])
        self.clock = set()
        self.heap = []
        for stamp in set(self.by_time) | set(notices):
            self._schedule(stamp)
        self.state = {}
        self.markets = []
        self.catalog = {"by_condition": {}, "rejected": {}}
        self.refresh = set()
        self.leads = {}
        self.selected = set()
        self.blocked = set()
        self.disputed = set()
        self.signals = {}
        self.claimed = set()
        self.verified = {}
        self.faults = []
        self.pending = {}
        self.targets = []
        self.quotes = []
        self.fills = []
        self.gap = False

    def _schedule(self, stamp):
        if stamp <= self.asof and stamp not in self.clock:
            self.clock.add(stamp)
            heapq.heappush(self.heap, stamp)

    def _plan(self, entry, signal, now):
        market = dict(entry, run=self.run_name)
        for target in tg.plan(self.lane, market, signal, None):
            if target["trigger_ms"] != now:
                continue
            self.targets.append(target)
            self.pending[target["target"]] = target
            self._schedule(target["due_ms"])
            self._schedule(max(now, target["stop_ms"]))

    def _market_due(self, now):
        # T03 emits conditions in lexical order. Only the demo main rule is known.
        candidates = {
            c: msg for c, msg in self.leads.get(now, {}).items()
            if self.state["markets"][c]["start_ms"] - tg.MARKET_LEAD_MS == now
        }
        for condition in sorted(candidates):
            entry = self.catalog["by_condition"].get(condition)
            if (entry is None or entry["rules"] != "two-outcome"
                    or entry["start_ms"] - tg.MARKET_LEAD_MS != now
                    or entry["event"] in self.selected):
                continue
            self.selected.add(entry["event"])
            self._plan(entry, None, now)
        for condition, msg in sorted(candidates.items()):
            event = msg["body"]["event"]
            if event not in self.selected:
                reason = self.catalog["rejected"].get(condition, "no_main_market")
                self.faults.append(_fault(msg, reason, "market_at_lead"))
                self.selected.add(event)

    def _copy_due(self, now):
        for key, signal in list(self.signals.items()):
            if now - signal["src_ms"] > tg.MAX_SOURCE_AGE_MS:
                del self.signals[key]
                continue
            condition = signal["body"]["condition"]
            market = self.catalog["by_condition"].get(condition)
            if (not market or market["start_ms"] <= now or condition in self.disputed
                    or market["event"] in self.blocked):
                continue
            # Market updates and confirmation timers refresh the index. Scope the
            # as-of view to the signal without rescanning the entire history.
            view = {"by_condition": {condition: dict(market, at_ms=now)}, "rejected": {}}
            if not ident.resolve_trade(signal, view)["ok"]:
                continue
            self._plan(market, signal, now)
            self.claimed.add(key)
            del self.signals[key]

    def _consume(self, msg, now):
        body = msg["body"]
        kind = msg["kind"]
        if kind == "market":
            self.markets.append(msg)
            lead = body["start_ms"] - tg.MARKET_LEAD_MS
            if self.lane == "market" and lead >= now:
                self.leads.setdefault(lead, {})[body["condition"]] = msg
                self._schedule(lead)
            if body["confirmed_ms"] > now:
                self.refresh.add(body["confirmed_ms"])
                self._schedule(body["confirmed_ms"])
            self.catalog = ident.catalog(self.markets, now)
        elif kind == "trade" and self.lane == "copy" and body["verified"]:
            key = msg["key"]
            first = self.verified.setdefault(key, msg)
            # Sources can disagree before a market even exists.
            if first is not msg and ident._trade_signature(first) != ident._trade_signature(msg):
                self.blocked.update((first["body"]["event"], body["event"]))
                self.faults.append(_fault(msg, "conflict", "cross_source_trade"))
                self.signals.pop(key, None)
                return
            if key not in self.claimed and not body["timing_only"] and body["side"] == "BUY":
                self.signals.setdefault(key, msg)
        elif kind == "health" and body["state"] != "up":
            # No resubscription protocol in the demo manifest: fail closed.
            self.gap = True
        if kind in ("market", "book"):
            self.state = bk.step(self.state, msg)

    def _advance(self, target, now):
        condition = target["condition"]
        market = self.catalog["by_condition"].get(condition)
        terminal = tg.advance(target, self.state, now)
        reason = None
        if (not market or market["event"] != target["event"]
                or market["event"] in self.blocked or condition in self.disputed
                or market["start_ms"] <= now):
            reason = "identity_unknown"
        elif self.gap:
            reason = "gap"
        if reason:
            if now < target["stop_ms"]:
                return
            terminal = dict(target=target["target"], status="MISSING", reason=reason,
                            check_ms=now, coverage_ok=0, book_seq_ref=None, age_ms=None)
        if terminal == "WAIT":
            return
        # Removing the target locks the exact seq; never recompute against the final book.
        del self.pending[target["target"]]
        self.quotes.append({k: terminal[k] for k in st.TABLE_FIELDS["quotes"]})
        asks = None
        if terminal["status"] == "OK":
            asks = self.state["books"][condition][target["token"]]["asks"]
        self.fills.extend(_fills(target, terminal, market, asks))

    def _check(self, now, phase):
        for target in sorted(self.pending.values(), key=_order):
            if phase == "stop" and target["stop_ms"] > now:
                continue
            if phase == "waiting" and target["due_ms"] >= now:
                continue
            if phase == "due" and target["due_ms"] != now and target["stop_ms"] > now:
                continue
            self._advance(target, now)

    def run(self):
        while self.heap:
            now = heapq.heappop(self.heap)
            self._check(now, "stop")
            if now in self.refresh:
                self.catalog = ident.catalog(self.markets, now)
            for notice in self.notices.get(now, ()):
                self.state = bk.step(self.state, notice)
            for _, dispute, msg in self.by_time.get(now, ()):
                if dispute:
                    for body in msg:
                        self.disputed.add(body.get("condition"))
                        self.blocked.add(body.get("event"))
                else:
                    self._consume(msg, now)
                if self.disputed and (dispute or msg["kind"] == "market"):
                    self.blocked.update(m["body"]["event"] for m in self.markets
                                        if m["body"]["condition"] in self.disputed)
                self._check(now, "waiting")
            if self.lane == "market":
                self._market_due(now)
            elif self.signals:
                self._copy_due(now)
            self._check(now, "due")
        return dict(targets=sorted(self.targets, key=_order), quotes=self.quotes,
                    fills=self.fills)


def _conflicts(stored, messages, faults):
    # Conflicting envelopes are quarantined by T02, not returned by load_after.
    originals = {_identity(m): m for m in stored}
    conflicts = {}
    disputed = {f["seq"] for f in faults if f["reason"] == "conflict"}
    unresolved = disputed.copy()
    prefix = 0
    for index, msg in enumerate(messages, 1):
        first = originals.get(_identity(msg))
        if first is None:
            continue
        prefix = max(prefix, first["seq"])
        if first["seq"] not in disputed:
            continue
        if first["src_ms"] != msg["src_ms"] or first["body"] != msg["body"]:
            at = max(first["known_ms"], msg["known_ms"])
            conflicts.setdefault(at, []).append((prefix, index, (first["body"], msg["body"])))
            unresolved.discard(first["seq"])
    # One T02 fault can represent multiple notices, including out-of-order ones.
    # Do not infer their arrival times from the original message.
    return conflicts, unresolved


def _identity(msg):
    return msg["source"], msg["kind"], msg["key"]


def _fault(msg, reason, detail):
    return dict(run=msg["run"], seq=msg["seq"], event=msg["body"].get("event"),
                reason=reason, detail_code=detail)


def _input_cut(db, asof):
    # Private recovery range only: run processes timers and inputs at asof,
    # whereas T02 message windows exclude their upper bound. Never publish
    # this input-only cut as a report or advance the consumer to its end.
    end = asof + 1
    try:
        return st.read_window(db, 0, end, end, "t07-input")
    except st.StoreError as exc:
        if str(exc) != "cut_not_found":
            raise
    st.seal_cut(db, "t07-input", end)
    return st.read_window(db, 0, end, end, "t07-input")


def _results_cut(db, end, prefix="t07-results"):
    # A new dispute can change faults without changing last_seq.
    # Reuse the same cut on retries; never edit a previously sealed cut.
    generation = 0
    while True:
        name = f"{prefix}-{generation}"
        try:
            st.seal_cut(db, name, end)
        except st.StoreError as exc:
            if str(exc) != "cut_exists":
                raise
            generation += 1
            continue
        return st.read_window(db, 0, end, end, name)


def run(messages, manifest, db):
    """Replay one immutable synthetic batch. Later arrivals cannot change its decisions."""
    visible = _inputs(messages, manifest)
    notices = _notices(manifest.get("subscriptions"))
    asof = manifest["asof_ms"]
    st.init(db, manifest)
    st.append_batch(db, "input", visible)
    snapshot = _input_cut(db, asof)
    stored = snapshot["messages"]
    last = stored[-1]["seq"] if stored else 0
    faults = snapshot["faults"]
    conflicts, unresolved = _conflicts(stored, visible, faults)
    end = asof + 1
    prior = None
    if faults:
        # A result cut proves completion, including a legitimate empty run.
        # If interrupted between commit and seal, recover committed rows from
        # a separate snapshot. Never turn a pre-commit read into a success marker.
        try:
            prior = st.read_window(db, 0, end, end, "t07-results-0")
        except st.StoreError as exc:
            if str(exc) != "cut_not_found":
                raise
            recovery = _results_cut(db, end, "t07-recovery")
            if recovery["targets"]:
                prior = recovery
            elif unresolved:
                raise ValueError("conflict_batch_required") from None
    replay = _Replay(manifest, notices, stored, conflicts)
    rows = replay.run()
    if prior is not None:
        rows = {table: prior[table] for table in rows}
        rows["targets"].sort(key=_order)
    st.commit_results(db, STREAM, last, asof, rows)
    faults = _results_cut(db, end)["faults"]
    # T02 only persists same-source conflicts. Other diagnostics are derived
    # from immutable input seqs, not written into the result-table whitelist.
    late = st.load_after(db, last, vt.INT64_MAX)
    rows["faults"] = faults + replay.faults + [
        _fault(m, "late", "after_replay_cut") for m in late]
    return rows
