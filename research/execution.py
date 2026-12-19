"""Offline-only, integer BUY simulator. No transport or signing interface."""

from dataclasses import asdict, dataclass
from decimal import Decimal
from hashlib import sha256
import json
from pathlib import Path
import sqlite3


class Denied(ValueError):
    pass


def require(condition, reason):
    if not condition:
        raise Denied(reason)


def positive(value):
    return type(value) is int and 0 < value <= 10**15


def name(value):
    return isinstance(value, str) and 0 < len(value) <= 256 and value == value.strip()


@dataclass(frozen=True)
class Limits:
    strategy: str
    report_sha256: str
    cash: int
    max_order: int
    max_market: int
    max_total: int
    max_open: int
    max_age_ms: int
    fee_per_share: int
    valid_from_ms: int
    expires_ms: int
    strategy_version: str
    max_report_age_ms: int

    def __post_init__(self):
        require(name(self.strategy) and name(self.strategy_version), 'strategy')
        require(positive(self.max_report_age_ms), 'report age limit')
        require(isinstance(self.report_sha256, str) and len(self.report_sha256) == 64
                and all(c in '0123456789abcdef' for c in self.report_sha256), 'report digest')
        require(all(map(positive, (self.cash, self.max_order, self.max_market, self.max_total,
                                   self.max_open, self.max_age_ms, self.fee_per_share))), 'limits')
        require(positive(self.valid_from_ms) and positive(self.expires_ms)
                and self.valid_from_ms < self.expires_ms, 'approval period')


def check_report(path, limits, now):
    require(limits.valid_from_ms <= now < limits.expires_ms, 'approval expired or not active')
    try:
        raw = Path(path).read_bytes()
        require(sha256(raw).hexdigest() == limits.report_sha256, 'report digest mismatch')
        report = json.loads(raw)
        require(report['schema_version'] == 'polyquant.replay.v1' and report['passed'] is True
                and report['oos_passed'] is True and report['stress_passed'] is True
                and report['reasons'] == [], 'OOS rejected')
        require(report['strategy'] == limits.strategy and report['strategy_version']
                == limits.strategy_version, 'wrong strategy or version')
        cutoff = report['as_of_ms']
        require(positive(cutoff) and cutoff <= limits.valid_from_ms
                and now - cutoff <= limits.max_report_age_ms, 'invalid or stale report time')
        stats = report['summary']
        require(all(positive(stats[k]) for k in ('signals', 'filled', 'events', 'windows'))
                 and type(stats['rejected']) is int and stats['rejected'] == 0
                and stats['signals'] == stats['filled'] + stats['rejected']
                and stats['filled'] >= stats['events'] >= 30 and stats['windows'] >= 3,
                'insufficient OOS sample')
        for key in ('net_usd', 'stress_net_usd', 'event_mean_usd'):
            amount = Decimal(stats[key])
            require(isinstance(stats[key], str) and amount.is_finite() and amount > 0, key)
    except Denied:
        raise
    except (OSError, TypeError, ValueError, KeyError, ArithmeticError) as exc:
        raise Denied('missing or invalid replay evidence') from exc


class OfflineBroker:
    """Caller supplies simulation timestamps in nondecreasing order, in Unix ms."""

    def __init__(self, path, limits, report=None):
        self.limits = limits
        self.report = report
        self.db = sqlite3.connect(path, isolation_level='IMMEDIATE')
        self.db.row_factory = sqlite3.Row
        try:
            self.db.executescript('''
                CREATE TABLE IF NOT EXISTS risk(id INTEGER PRIMARY KEY CHECK(id=1),
                    policy TEXT NOT NULL, halt TEXT, clock INTEGER NOT NULL);
                CREATE TABLE IF NOT EXISTS simulated_orders(
                    id TEXT PRIMARY KEY, market TEXT, token TEXT, qty INTEGER, price INTEGER,
                    signal_ms INTEGER, created_ms INTEGER, status TEXT, filled INTEGER, spent INTEGER);
                CREATE TABLE IF NOT EXISTS simulated_fills(
                    id TEXT PRIMARY KEY, oid TEXT, qty INTEGER, price INTEGER, ts INTEGER);
            ''')
            policy = json.dumps(asdict(limits), sort_keys=True)
            with self.db:
                result = self.db.execute('INSERT OR IGNORE INTO risk VALUES(1,?,NULL,0)', (policy,))
                self.ready = bool(result.rowcount)
                require(self._risk()['policy'] == policy, 'policy changed')
        except Exception:
            self.close()
            raise

    def close(self):
        self.db.close()

    def _risk(self):
        return self.db.execute('SELECT * FROM risk WHERE id=1').fetchone()

    def _order(self, oid):
        row = self.db.execute('SELECT * FROM simulated_orders WHERE id=?', (oid,)).fetchone()
        return dict(row) if row else None

    def _account(self):
        spent = reserved = 0
        positions, markets, pending = {}, {}, {}
        for row in self.db.execute('SELECT * FROM simulated_orders ORDER BY id'):
            price = row['price'] + self.limits.fee_per_share
            held = 0
            if row['status'] in ('OPEN', 'PARTIAL'):
                remaining = row['qty'] - row['filled']
                held = remaining * price
                pending[row['id']] = remaining
            spent += row['spent']
            reserved += held
            market = row['market']
            markets[market] = markets.get(market, 0) + row['spent'] + held
            if row['filled']:
                token = row['token']
                positions[token] = positions.get(token, 0) + row['filled']
        return dict(spent=spent, reserved=reserved, available=self.limits.cash-spent-reserved,
                    positions=positions, markets=markets, pending=pending)

    def snapshot(self):
        with self.db:
            self.db.execute('BEGIN')
            return dict(**self._account(), halt=self._risk()['halt'], ready=self.ready)

    def halt(self, reason):
        require(name(reason), 'halt reason')
        with self.db:
            self.db.execute('UPDATE risk SET halt=coalesce(halt,?)', (reason,))

    def reconcile(self, *, spent, reserved, positions, pending):
        """Compare an independent simulated statement. Never import balances from it."""
        with self.db:
            self.db.execute('BEGIN IMMEDIATE')
            account = self._account()
            expected = dict(spent=spent, reserved=reserved, positions=positions, pending=pending)
            match = all(json.dumps(account[k], sort_keys=True) == json.dumps(v, sort_keys=True)
                        for k, v in expected.items())
            if not match:
                self.db.execute("UPDATE risk SET halt=coalesce(halt,'statement mismatch')")
            self.ready = match and self._risk()['halt'] is None
        require(self.ready, 'halted or statement mismatch')

    def _gate(self, now, signal_ms):
        require(self.ready and self._risk()['halt'] is None, 'halted or not reconciled')
        require(positive(now) and now >= self._risk()['clock'], 'invalid simulation clock')
        require(positive(signal_ms) and signal_ms >= self.limits.valid_from_ms
                and 0 <= now-signal_ms <= self.limits.max_age_ms, 'stale signal')
        check_report(self.report, self.limits, now)
        self.db.execute('UPDATE risk SET clock=?', (now,))

    def submit(self, oid, market, token, qty, price, signal_ms, now):
        require(all(map(name, (oid, market, token))) and positive(qty) and positive(price)
                and price < 1_000_000 and positive(signal_ms), 'invalid BUY')
        with self.db:
            self.db.execute('BEGIN IMMEDIATE')
            existing = self._order(oid)
            if existing:
                require(all(existing[k] == v for k, v in dict(market=market, token=token,
                        qty=qty, price=price, signal_ms=signal_ms).items()), 'order id conflict')
                return existing
            self._gate(now, signal_ms)
            require(not self.db.execute('SELECT 1 FROM simulated_orders WHERE token=? AND market<>?',
                                        (token, market)).fetchone(), 'token market conflict')
            account = self._account()
            risk = self.limits
            cost = qty * (price + risk.fee_per_share)
            require(cost <= risk.max_order, 'order cap')
            require(cost <= account['available'], 'cash')
            require(cost + account['spent'] + account['reserved'] <= risk.max_total, 'total cap')
            require(cost + account['markets'].get(market, 0) <= risk.max_market, 'market cap')
            require(len(account['pending']) < risk.max_open, 'open cap')
            self.db.execute("INSERT INTO simulated_orders VALUES(?,?,?,?,?,?,?,'OPEN',0,0)",
                            (oid, market, token, qty, price, signal_ms, now))
            return self._order(oid)

    def fill(self, oid, fill_id, qty, price, now):
        require(name(oid) and name(fill_id) and positive(qty) and positive(price), 'invalid fill')
        with self.db:
            self.db.execute('BEGIN IMMEDIATE')
            order = self._order(oid)
            require(order, 'unknown order')
            event = self.db.execute('SELECT oid,qty,price FROM simulated_fills WHERE id=?',
                                    (fill_id,)).fetchone()
            if event:
                require(tuple(event) == (oid, qty, price), 'fill id conflict')
                return order
            self._gate(now, order['signal_ms'])
            filled = order['filled'] + qty
            require(order['status'] in ('OPEN', 'PARTIAL') and filled <= order['qty']
                    and price <= order['price'], 'invalid fill transition')
            status = 'FILLED' if filled == order['qty'] else 'PARTIAL'
            self.db.execute('INSERT INTO simulated_fills VALUES(?,?,?,?,?)',
                            (fill_id, oid, qty, price, now))
            self.db.execute('UPDATE simulated_orders SET status=?,filled=?,spent=spent+? WHERE id=?',
                            (status, filled, qty*(price+self.limits.fee_per_share), oid))
            return self._order(oid)

    def cancel(self, oid):
        require(name(oid), 'order id')
        with self.db:
            self.db.execute('BEGIN IMMEDIATE')
            order = self._order(oid)
            require(order and order['status'] != 'FILLED', 'cannot cancel')
            self.db.execute("UPDATE simulated_orders SET status='CANCELLED' WHERE id=?", (oid,))
            return self._order(oid)
