"""V8 T05: exact fixed-point depth via integer binary search."""

D = 1_000_000_000
INT64_MAX = 2 ** 63 - 1
FULL_TOLERANCE_U = D // 100


def _is_int(value):
    return type(value) is int and -(2 ** 63) <= value <= 2 ** 63 - 1


def _blank(state, reason, cost=None, fee=None, shares=None, worst=None):
    return {"state": state, "reason": reason, "cost_u": cost, "fee_u": fee,
            "shares_u": shares, "worst_u": worst}


def _ceil(a, b):
    return (a + b - 1) // b


def _valid_scalars(ref_u, rate_u, min_u, budget_u, lower_u):
    if not (_is_int(ref_u) and 0 < ref_u < D):
        return False
    if not (_is_int(rate_u) and 0 <= rate_u <= D):
        return False
    if not (_is_int(min_u) and min_u > 0):
        return False
    if not (_is_int(budget_u) and budget_u > 0):
        return False
    if lower_u is not None and not (_is_int(lower_u) and 0 <= lower_u <= D):
        return False
    return True


def _asks_error(asks):
    "Return invalid_input for a malformed argument, invalid_book for bad levels."
    if type(asks) not in (list, tuple):
        return "invalid_input"
    previous = 0
    for row in asks:
        if type(row) not in (list, tuple) or len(row) != 2:
            return "invalid_input"
        price, size = row
        if type(price) is not int or type(size) is not int:
            return "invalid_input"
        if (not (-(2 ** 63) <= price <= 2 ** 63 - 1)
                or not (-(2 ** 63) <= size <= 2 ** 63 - 1)
                or not (previous < price < D) or size <= 0):
            return "invalid_book"
        previous = price
    return None


def _unit_fee(rate_u, price):
    return _ceil(rate_u * price * (D - price), D * D)


def _cost(q, price, fee):
    return _ceil(q * price, D) + _ceil(q * fee, D)


def _buy_level(price, fee, maximum, remaining):
    "Largest integer q in [0,maximum] with ceil(q*p/D)+ceil(q*f/D)<=remaining."
    lo, hi = 0, maximum
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if _cost(mid, price, fee) <= remaining:
            lo = mid
        else:
            hi = mid - 1
    return lo


def fill(asks, ref_u, rate_u, min_u, budget_u, lower_u=None):
    """Sweep each usable ask level once; all money and shares remain ints.

    A bad input or a share total beyond signed 64 bits is MISSING with every
    money field null. A valid but unusable book is ZERO with zero money and
    worst_u null. Success carries the actual cost, fee and shares; FULL means
    the budget is spent up to the 0.01-dollar comparison tolerance, PARTIAL
    means the book was consumed earlier.
    """
    if not _valid_scalars(ref_u, rate_u, min_u, budget_u, lower_u):
        return _blank("MISSING", "invalid_input")
    asks_error = _asks_error(asks)
    if asks_error is not None:
        return _blank("MISSING", asks_error)
    if len(asks) == 0:
        return _blank("ZERO", "empty_asks", 0, 0, 0, None)
    cap = ref_u + min(D // 50, ref_u * 3 // 100)
    net = None if lower_u is None else lower_u - D // 200
    shares = cost = fee = 0
    worst = None
    stop_reason = None
    for price, size in asks:
        if price > cap:
            stop_reason = "price_chase"
            break
        unit_fee = _unit_fee(rate_u, price)
        if net is not None and net * 100 < (price + unit_fee) * 103:
            stop_reason = "insufficient_edge"
            break
        take = size // 4
        if take <= 0:
            continue
        q = _buy_level(price, unit_fee, take, budget_u - cost)
        if q == 0:
            continue
        this_cost = _cost(q, price, unit_fee)
        if net is not None and net * q * 100 < this_cost * D * 103:
            stop_reason = "insufficient_edge"
            break
        if shares + q > INT64_MAX:
            # A stored share count must fit signed 64 bits: refuse, never truncate.
            return _blank("MISSING", "overflow")
        shares += q
        cost += this_cost
        fee += _ceil(q * unit_fee, D)
        worst = price
        if cost == budget_u:
            break
    if shares == 0:
        return _blank("ZERO", stop_reason or "insufficient_depth", 0, 0, 0, None)
    if shares < min_u:
        return _blank("ZERO", "min_shares", 0, 0, 0, None)
    state = ("FULL" if budget_u - cost <= FULL_TOLERANCE_U else "PARTIAL")
    return _blank(state, "ok", cost, fee, shares, worst)
