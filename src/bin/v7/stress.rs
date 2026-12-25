//! Forward only: four independent capital levels × two counterfactual policies.
//! Observations share a snapshot, not cash, liquidity or evidence with each other.
use super::*;

const CAPITALS: [i64; 4] = [10_000, 100_000, 500_000, 1_000_000];
const DAY: i64 = 86_400_000;

pub fn init(db: &Connection) -> Result<()> {
    db.execute_batch(
        "CREATE TABLE IF NOT EXISTS stress_epoch(
        id INTEGER PRIMARY KEY, since_ms INTEGER NOT NULL, prior_row INTEGER NOT NULL);
        CREATE TABLE IF NOT EXISTS stress_queue(event TEXT PRIMARY KEY, asks TEXT NOT NULL, minimum INTEGER NOT NULL);
        CREATE TABLE IF NOT EXISTS stress_fills(
        event TEXT NOT NULL, capital INTEGER NOT NULL, strict INTEGER NOT NULL,
        budget INTEGER NOT NULL, cost INTEGER NOT NULL, shares INTEGER NOT NULL,
        fee INTEGER NOT NULL, reason TEXT NOT NULL, PRIMARY KEY(event,capital,strict));
        CREATE INDEX IF NOT EXISTS stress_open ON stress_fills(capital,strict,event) WHERE cost>0;",
    )?;
    db.execute(
        "INSERT OR IGNORE INTO stress_epoch SELECT 1,?,coalesce(max(rowid),0) FROM samples",
        [now_ms()],
    )?;
    Ok(())
}

// Only earlier, verified settlements can release capital. A matching timestamp
// stays pending for this decision. Prior rows in the same millisecond still debit risk.
fn budget(
    db: &Connection,
    capital: i64,
    strict: bool,
    wallet: &str,
    segment: &str,
    at: i64,
) -> Result<i64> {
    let mut stmt = db.prepare_cached(
        "SELECT f.cost,f.shares,s.wallet=?1,s.segment=?2,s.won,s.resolved,s.at
        FROM stress_fills f JOIN samples s ON s.event=f.event
        WHERE f.capital=?3 AND f.strict=?4 AND f.cost>0",
    )?;
    let mut rows = stmt.query(params![wallet, segment, capital, strict])?;
    let (mut open, mut w, mut seg, mut pnl, mut loss) = (0i128, 0i128, 0i128, 0i128, 0i128);
    while let Some(r) = rows.next()? {
        let cost = i128::from(r.get::<_, i64>(0)?);
        let entered = r.get::<_, i64>(6)?;
        if entered > at {
            return Ok(0);
        }
        match (r.get::<_, Option<i64>>(4)?, r.get::<_, Option<i64>>(5)?) {
            (Some(win @ 0..=1), Some(t)) if t > entered && t < at => {
                pnl += win as i128 * r.get::<_, i64>(1)? as i128 - cost;
                if win == 0 && t >= at - DAY {
                    loss += cost;
                }
            }
            _ => {
                open += cost;
                if r.get::<_, bool>(2)? {
                    w += cost;
                }
                if r.get::<_, bool>(3)? {
                    seg += cost;
                }
            }
        }
    }
    let c = i128::from(capital) * i128::from(D);
    if pnl <= -c / 10 {
        return Ok(0);
    }
    Ok([
        c / 200,
        c / 5 - open,
        c / 50 - w,
        c / 20 - seg,
        c / 50 - loss,
        c + pnl - open,
    ]
    .into_iter()
    .min()
    .unwrap()
    .max(0) as i64)
}

/// Freeze only validated price levels within the chase limit; no re-quote on restart.
pub fn enqueue(
    db: &Connection,
    event: &str,
    asks: &[(i64, i64)],
    source: i64,
    minimum: i64,
) -> Result<()> {
    let cap = source + (D / 50).min(source * 3 / 100);
    let end = asks.partition_point(|&(p, _)| p <= cap);
    db.execute(
        "INSERT INTO stress_queue(event,asks,minimum) VALUES(?,?,?)",
        params![event, serde_json::to_string(&asks[..end])?, minimum],
    )?;
    Ok(())
}
pub fn drain_one(db: &mut Connection) -> Result<bool> {
    let tx = db.transaction()?;
    let next=tx.query_row("SELECT q.event,q.asks,q.minimum,s.wallet,s.segment,s.at,s.audit FROM stress_queue q JOIN samples s USING(event) ORDER BY q.rowid LIMIT 1",[],|r|Ok((r.get::<_,String>(0)?,r.get::<_,String>(1)?,r.get::<_,i64>(2)?,r.get::<_,String>(3)?,r.get::<_,String>(4)?,r.get::<_,i64>(5)?,r.get::<_,String>(6)?))).optional()?;
    let Some((event, raw, min, w, seg, at, audit)) = next else {
        return Ok(false);
    };
    let a: Value = serde_json::from_str(&audit)?;
    let asks: Vec<(i64, i64)> = serde_json::from_str(&raw)?;
    let field = |k: &str| a[k].as_i64().ok_or("missing frozen input");
    observe(
        &tx,
        &event,
        &w,
        &seg,
        at,
        field("lower_u")?,
        &asks,
        field("price_u")?,
        field("rate_u")?,
        min,
    )?;
    let n: i64 = tx.query_row(
        "SELECT count(*) FROM stress_fills WHERE event=?",
        [&event],
        |r| r.get(0),
    )?;
    if n != 8 {
        return Err("incomplete stress batch".into());
    }
    tx.execute("DELETE FROM stress_queue WHERE event=?", [event])?;
    tx.commit()?;
    Ok(true)
}
pub fn run(mut db: Connection) {
    loop {
        match drain_one(&mut db) {
            Ok(true) => continue,
            Ok(false) => thread::sleep(Duration::from_millis(250)),
            Err(e) => {
                eprintln!("stress retry: {e}");
                thread::sleep(Duration::from_secs(3))
            }
        }
    }
}
/// Only earlier known outcomes enter the risk calculation, even during queue recovery.
#[allow(clippy::too_many_arguments)]
pub fn observe(
    db: &Connection,
    event: &str,
    wallet: &str,
    segment: &str,
    at: i64,
    lower: i64,
    asks: &[(i64, i64)],
    source: i64,
    rate: i64,
    min_shares: i64,
) -> Result<()> {
    let eligible: bool = db.query_row(
        "SELECT EXISTS(SELECT 1 FROM samples s,stress_epoch e
        WHERE e.id=1 AND s.rowid>e.prior_row AND s.at>=e.since_ms AND s.event=?1
        AND s.wallet=?2 AND s.segment=?3 AND s.at=?4
        AND NOT EXISTS(SELECT 1 FROM stress_fills WHERE event=?1))",
        params![event, wallet, segment, at],
        |r| r.get(0),
    )?;
    if !eligible {
        return Ok(());
    }
    let mut insert = db.prepare_cached(
        "INSERT INTO stress_fills(event,capital,strict,budget,cost,shares,fee,reason)
        VALUES(?,?,?,?,?,?,?,?)",
    )?;
    for capital in CAPITALS {
        for strict in [false, true] {
            let weak = strict && !(3 * D / 4..=D).contains(&lower);
            let limit = if weak {
                0
            } else {
                budget(db, capital, strict, wallet, segment, at)?
            };
            let fill = if weak {
                Err("confidence")
            } else if limit == 0 {
                Err("risk")
            } else {
                depth::fill(
                    asks,
                    source,
                    rate,
                    min_shares,
                    limit,
                    if strict { lower } else { 0 },
                )
            };
            let (cost, shares, fee) = fill.map_or((0, 0, 0), |f| (f.cost, f.shares, f.fee));
            let reason = fill.err().unwrap_or("filled");
            insert.execute(params![
                event, capital, strict, limit, cost, shares, fee, reason
            ])?;
        }
    }
    Ok(())
}

pub fn summary(db: &Connection) -> Result<Value> {
    let since: i64 = db.query_row("SELECT since_ms FROM stress_epoch WHERE id=1", [], |r| {
        r.get(0)
    })?;
    let now = now_ms();
    let mut result = vec![];
    let mut stmt = db.prepare(
        "SELECT f.reason,f.cost,f.shares,f.fee,f.budget,s.at,s.resolved,s.won
        FROM stress_fills f JOIN samples s ON s.event=f.event WHERE f.capital=? AND f.strict=?
        ORDER BY s.resolved,s.rowid",
    )?;
    for capital in CAPITALS {
        for strict in [false, true] {
            let (mut orders, mut partial, mut risk, mut edge, mut depth) = (0i64, 0, 0, 0, 0);
            let (mut turnover, mut fees, mut closed, mut pnl) = (0i128, 0i128, 0i128, 0i128);
            let (mut settled, mut wins) = (0i64, 0i64);
            let principal = i128::from(capital) * i128::from(D);
            let (mut peak, mut dd) = (principal, 0.0f64);
            let mut rows = stmt.query(params![capital, strict])?;
            while let Some(r) = rows.next()? {
                match r.get::<_, String>(0)?.as_str() {
                    "risk" => {
                        risk += 1;
                        continue;
                    }
                    "confidence" | "insufficient_edge" => {
                        edge += 1;
                        continue;
                    }
                    "filled" => orders += 1,
                    _ => {
                        depth += 1;
                        continue;
                    }
                }
                let cost = r.get::<_, i64>(1)?;
                if cost < r.get::<_, i64>(4)? - D / 100 {
                    partial += 1;
                }
                turnover += i128::from(cost);
                fees += r.get::<_, i64>(3)? as i128;
                let (Some(t), Some(win @ 0..=1)) =
                    (r.get::<_, Option<i64>>(6)?, r.get::<_, Option<i64>>(7)?)
                else {
                    continue;
                };
                if t <= r.get::<_, i64>(5)? || t > now {
                    continue;
                }
                settled += 1;
                wins += win;
                closed += i128::from(cost);
                pnl += win as i128 * r.get::<_, i64>(2)? as i128 - i128::from(cost);
                peak = peak.max(principal + pnl);
                dd = dd.max((peak - principal - pnl) as f64 / peak as f64);
            }
            let usd = |n: i128| n as f64 / D as f64;
            let open = turnover - closed;
            result.push(json!({"capital_usd":capital,"mode":if strict{"strict"}else{"capacity"},
                "observed":orders+risk+edge+depth,"orders":orders,"partial":partial,"risk_skips":risk,
                "edge_skips":edge,"depth_skips":depth,"pending":orders-settled,"pending_usd":usd(open),
                "cash_usd":usd(principal+pnl-open),"turnover_usd":usd(turnover),"fees_usd":usd(fees),
                "settled":settled,"settled_cost_usd":usd(closed),"wins":wins,"realized_usd":usd(pnl),
                "roi":(closed>0).then(||pnl as f64/closed as f64),
                "win_rate":(settled>0).then(||wins as f64/settled as f64),"drawdown":(settled>0).then_some(dd)}));
        }
    }
    let queued: i64 = db.query_row("SELECT count(*) FROM stress_queue", [], |r| r.get(0))?;
    Ok(json!({"since_ms":since,"rows":result,"queued":queued}))
}

#[cfg(test)]
mod tests {
    use super::*;
    fn db() -> Result<Connection> {
        let d = Connection::open_in_memory()?;
        d.execute_batch("CREATE TABLE samples(event TEXT PRIMARY KEY,wallet TEXT,segment TEXT,at INTEGER,won INTEGER,resolved INTEGER);")?;
        d.execute("INSERT INTO samples VALUES('old','w','s',1,NULL,NULL)", [])?;
        init(&d)?;
        d.execute("UPDATE stress_epoch SET since_ms=1", [])?;
        Ok(d)
    }
    fn add(d: &Connection, e: &str, t: i64, l: i64, size: i64) -> Result<()> {
        d.execute(
            "INSERT OR IGNORE INTO samples VALUES(?,'w','s',?,NULL,NULL)",
            params![e, t],
        )?;
        observe(d, e, "w", "s", t, l, &[(D / 2, size * D)], D / 2, 0, D)
    }
    #[test]
    fn forward_only_capped_depth_and_confidence() -> Result<()> {
        let d = db()?;
        add(&d, "old", 1, D, 800)?;
        add(&d, "first", 10, 0, 800)?;
        add(&d, "first", 10, D, 800)?;
        init(&d)?;
        let s = summary(&d)?;
        let rows = s["rows"].as_array().unwrap();
        assert_eq!(rows.len(), 8);
        for r in rows {
            assert_eq!(r["observed"], 1);
            assert!(r["win_rate"].is_null() && r["roi"].is_null() && r["drawdown"].is_null());
            if r["mode"] == "strict" {
                assert_eq!(r["edge_skips"], 1);
                assert_eq!(r["orders"], 0)
            } else {
                let cap = r["capital_usd"].as_f64().unwrap();
                let amount = (cap / 200.).min(100.);
                assert_eq!(r["turnover_usd"].as_f64(), Some(amount));
                assert_eq!(r["cash_usd"].as_f64(), Some(cap - amount));
            }
        }
        Ok(())
    }
    #[test]
    fn no_early_release_and_rolling_loss_stop() -> Result<()> {
        let d = db()?;
        for i in 0..4 {
            add(&d, &format!("e{i}"), 10 + i, D, 50000)?;
        }
        d.execute(
            "UPDATE samples SET won=0,resolved=100 WHERE event LIKE 'e%'",
            [],
        )?;
        add(&d, "same_time", 100, D, 50000)?;
        add(&d, "stopped", 101, D, 50000)?;
        add(&d, "restart", DAY + 101, D, 50000)?;
        let s = summary(&d)?;
        for r in s["rows"].as_array().unwrap() {
            assert_eq!(r["risk_skips"], 2);
            assert_eq!(r["settled"], 4);
            assert_eq!(r["pending"], 1);
            assert_eq!(r["roi"].as_f64(), Some(-1.));
            assert_eq!(r["drawdown"].as_f64(), Some(0.02));
        }
        Ok(())
    }
    #[test]
    fn fee_and_edge_gate_differ_from_capacity() -> Result<()> {
        let d = db()?;
        d.execute("INSERT INTO samples VALUES('a','w','s',20, NULL,NULL)", [])?;
        observe(
            &d,
            "a",
            "w",
            "s",
            20,
            3 * D / 4,
            &[(3 * D / 4, 100 * D)],
            3 * D / 4,
            D / 20,
            D,
        )?;
        d.execute("UPDATE samples SET won=1,resolved=21 WHERE event='a'", [])?;
        let s = summary(&d)?;
        assert_eq!(s["rows"][1]["edge_skips"], 1);
        assert_eq!(s["rows"][0]["wins"], 1);
        assert!(s["rows"][0]["fees_usd"].as_f64().unwrap() > 0.);
        assert!(s["rows"][0]["cash_usd"].as_f64().unwrap() > 10000.);
        Ok(())
    }
}
