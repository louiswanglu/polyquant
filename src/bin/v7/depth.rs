//! Conservative paper execution. All inputs and outputs are scaled by D.
pub const D: i64 = 1_000_000_000;
const SCALE: i128 = D as i128;

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Fill {
    pub cost: i64, // Includes fees.
    pub shares: i64,
    pub fee: i64,
    pub worst: i64,
}

// Only called with nonnegative products of at most three scaled factors.
fn ceil(n: i128, d: i128) -> i128 {
    (n + d - 1) / d
}

/// A zero lower bound measures physical capacity only. Otherwise every
/// consumed level must clear 3% on all-in cost after a $0.005/share buffer.
pub fn fill(
    asks: &[(i64, i64)],
    source: i64,
    rate: i64,
    min_shares: i64,
    budget: i64,
    lower: i64,
) -> Result<Fill, &'static str> {
    if !(1..D).contains(&source)
        || !(0..=D).contains(&rate)
        || !(0..=D).contains(&lower)
        || min_shares <= 0
        || !(1..=1_000_000 * D).contains(&budget)
    {
        return Err("invalid_input");
    }
    // Validate the entire snapshot, including levels outside the price cap.
    let mut prev = 0;
    for &(p, q) in asks {
        if p <= prev || p >= D || q <= 0 {
            return Err("invalid_book");
        }
        prev = p;
    }
    if asks.is_empty() {
        return Err("invalid_book");
    }
    let cap = source + (D / 50).min(source * 3 / 100);
    let net = (lower - D / 200) as i128;
    let mut out = Fill {
        cost: 0,
        shares: 0,
        fee: 0,
        worst: 0,
    };
    for &(price, size) in asks {
        if price > cap {
            if out.shares == 0 {
                return Err("price_chase");
            }
            break;
        }
        let p = price as i128;
        let unit_fee = ceil(rate as i128 * p * (SCALE - p), SCALE * SCALE);
        if lower != 0 && net * 100 < (p + unit_fee) * 103 {
            if out.shares == 0 {
                return Err("insufficient_edge");
            }
            break;
        }
        let remaining = (budget - out.cost) as i128;
        // Separate upward rounding can exceed the naive affordable size.
        let quote = |qty: i128| {
            let fee = ceil(qty * unit_fee, SCALE);
            (ceil(qty * p, SCALE) + fee, fee)
        };
        let mut hi = (size as i128 / 4).min(remaining * SCALE / (p + unit_fee));
        let mut lo = 0;
        if quote(hi).0 <= remaining {
            lo = hi;
        }
        while lo < hi {
            let mid = (lo + hi + 1) / 2;
            if quote(mid).0 <= remaining {
                lo = mid;
            } else {
                hi = mid - 1;
            }
        }
        if lo == 0 {
            continue;
        }
        let (cost, fee) = quote(lo);
        if lower != 0 && net * lo * 100 < cost * SCALE * 103 {
            if out.shares == 0 {
                return Err("insufficient_edge");
            }
            break;
        }
        // lo <= size/4; 0 <= fee <= cost <= remaining <= $1M.
        out.shares = out.shares.checked_add(lo as i64).ok_or("overflow")?;
        out.cost += cost as i64;
        out.fee += fee as i64;
        out.worst = price;
        if out.cost == budget {
            break;
        }
    }
    if out.shares == 0 {
        return Err("insufficient_depth");
    }
    if out.shares < min_shares {
        return Err("min_shares");
    }
    Ok(out)
}

#[cfg(test)]
mod tests {
    use super::*;
    const P: i64 = D / 2;

    #[test]
    fn partial_depth_and_fee_inclusive_budget() {
        let asks = [(P, 8 * D), (P + D / 100, 4 * D), (P + D / 50, 100 * D)];
        let f = fill(&asks, P, 0, D, 100 * D, 0).unwrap();
        assert_eq!(
            (f.shares, f.cost, f.worst),
            (3 * D, 1_510_000_000, 510_000_000)
        );
        assert!(fill(&asks, P, 0, 3 * D + 1, 100 * D, 0).is_err());
        let f = fill(&asks, P, D / 25, D, 510_000_000, 0).unwrap();
        assert_eq!((f.shares, f.fee, f.cost), (D, 10_000_000, 510_000_000));
    }

    #[test]
    fn both_chase_caps_are_inclusive() {
        for (source, cap) in [(P, 515_000_000), (800_000_000, 820_000_000)] {
            assert!(fill(&[(cap, 4 * D)], source, 0, D, D, 0).is_ok());
            assert!(fill(&[(cap + 1, 4 * D)], source, 0, D, D, 0).is_err());
        }
    }

    #[test]
    fn edge_checks_each_level_and_rounded_debits() {
        let asks = [(P, 4 * D), (P + 1, 4 * D)];
        let f = fill(&asks, P, 0, D, 2 * D, 520_000_000).unwrap();
        assert_eq!(f.shares, D);
        assert!(fill(&asks, P, 1, D, D, 520_000_000).is_err());
        let tiny = [(P, 4)];
        assert!(fill(&tiny, P, 0, 1, D, 520_000_000).is_err());
        assert_eq!(fill(&tiny, P, 1, 1, 2, 0).unwrap().fee, 1);
        assert!(fill(&tiny, P, 1, 1, 1, 0).is_err());
    }

    #[test]
    fn validates_even_unused_tail_and_extreme_inputs() {
        for bad in [(P, D), (P - 1, D), (D, D), (P + 1, 0)] {
            assert_eq!(fill(&[(P, 8 * D), bad], P, 0, D, D, 0), Err("invalid_book"));
        }
        let asks = [
            (1, i64::MAX),
            (2, i64::MAX),
            (3, i64::MAX),
            (4, i64::MAX),
            (5, i64::MAX),
        ];
        assert_eq!(fill(&asks, P, 0, D, 1_000_000 * D, 0), Err("overflow"));
        assert!(fill(&asks, P, 0, D, 1_000_000 * D + 1, 0).is_err());
        assert!(fill(&asks, P, i64::MAX, D, D, 0).is_err());
        assert!(fill(&asks, P, 0, 0, D, 0).is_err());
        assert!(fill(&asks, P, 0, D, D, -1).is_err());
    }
}
