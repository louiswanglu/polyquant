use super::*;
pub const TIERS: [i64; 10] = [5, 10, 20, 50, 100, 200, 500, 1000, 2500, 5000];
const DAY: i64 = 86_400_000;
pub fn init(db: &Connection, capital: i64) -> Result<()> {
    if !(1000 * D..=1_000_000 * D).contains(&capital) {
        return Err("paper capital must be $1k..$1M".into());
    }
    db.execute_batch("PRAGMA journal_mode=WAL; CREATE TABLE IF NOT EXISTS account(capital INTEGER NOT NULL, enrolled INTEGER NOT NULL);
 CREATE TABLE IF NOT EXISTS samples(event TEXT PRIMARY KEY, market TEXT NOT NULL, token TEXT NOT NULL,wallet TEXT NOT NULL,segment TEXT NOT NULL,band INTEGER NOT NULL,at INTEGER NOT NULL,start INTEGER NOT NULL,checked INTEGER DEFAULT 0,won INTEGER,resolved INTEGER,reason TEXT NOT NULL,cost INTEGER NOT NULL,shares INTEGER NOT NULL,audit TEXT NOT NULL);
 CREATE INDEX IF NOT EXISTS evidence ON samples(wallet,segment,band,resolved);
 CREATE INDEX IF NOT EXISTS calibration_band ON samples(band,resolved);
 CREATE INDEX IF NOT EXISTS sample_time ON samples(at);
 CREATE INDEX IF NOT EXISTS open_samples ON samples(won,checked);
 CREATE INDEX IF NOT EXISTS settled ON samples(resolved);
 CREATE INDEX IF NOT EXISTS positions ON samples(won,resolved,cost,shares) WHERE cost>0;
 CREATE TABLE IF NOT EXISTS skips(reason TEXT PRIMARY KEY,n INTEGER NOT NULL);")?;
    db.execute(
        "INSERT INTO account SELECT ?,? WHERE NOT EXISTS(SELECT 1 FROM account)",
        params![capital, now_ms()],
    )?;
    if db.query_row("SELECT capital FROM account", [], |r| r.get::<_, i64>(0))? != capital {
        return Err("capital changed: use a new ledger".into());
    }
    shadow::init(db)?;
    scorecard::init(db)?;
    intent::init(db)?;
    marks::init(db)?;
    stress::init(db)?;
    pair_probe::init(db)?;
    inplay::init(db)?;
    Ok(())
}
// A conservative cohort statistic, not an individual forecast or a guaranteed hit rate.
pub(crate) fn lower(n: i64, w: i64) -> i64 {
    if n < 100 || !(0..=n).contains(&w) {
        return 0;
    }
    let p = w as f64 / n as f64;
    let n = n as f64;
    let z = 2.576;
    (((p + z * z / (2. * n) - z * ((p * (1. - p) + z * z / (4. * n)) / n).sqrt())
        / (1. + z * z / n))
        * D as f64)
        .floor() as i64
}
fn risk(db: &Connection, wallet: &str, seg: &str, t: i64) -> Result<i64> {
    let capital: i64 = db.query_row("SELECT capital FROM account", [], |r| r.get(0))?;
    let (open,w,s):(i64,i64,i64)=db.query_row("SELECT coalesce(sum(cost),0),coalesce(sum(cost) FILTER(WHERE wallet=?),0),coalesce(sum(cost) FILTER(WHERE segment=?),0) FROM samples WHERE won IS NULL AND cost>0",params![wallet,seg],|r|Ok((r.get(0)?,r.get(1)?,r.get(2)?)))?;
    let (pnl,loss):(i64,i64)=db.query_row("SELECT coalesce(sum(won*shares-cost),0),coalesce(sum(cost) FILTER(WHERE won=0 AND resolved>=?),0) FROM samples WHERE won IS NOT NULL AND cost>0",[t-DAY],|r|Ok((r.get(0)?,r.get(1)?)))?;
    if pnl <= -capital / 10 {
        return Ok(0);
    }
    Ok([
        capital / 200,
        capital / 5 - open,
        capital / 50 - w,
        capital / 20 - s,
        capital / 50 - loss,
        capital + pnl - open,
    ]
    .into_iter()
    .min()
    .unwrap()
    .max(0))
}
fn details(f: depth::Fill) -> Value {
    json!({"cost_u":f.cost,"fee_u":f.fee,"shares_u":f.shares,"worst_u":f.worst})
}
#[cfg(test)]
pub fn record(db: &Connection, o: &FeedObs, m: &MarketInfo, q: &Quote) -> Result<&'static str> {
    record_with_odds(db, o, m, q, &Value::Null)
}
pub fn record_with_odds(
    db: &Connection,
    o: &FeedObs,
    m: &MarketInfo,
    q: &Quote,
    external: &Value,
) -> Result<&'static str> {
    let tick = Instant::now();
    let t = now_ms();
    if !fresh(o, t)
        || m.start_ms <= t + 60_000
        || q.exchange_ms < o.ts_ms
        || q.exchange_ms > q.received_ms
        || q.received_ms > t
        || t - q.exchange_ms > 1500
    {
        return Ok("expired");
    }
    let Some(source) = parse_units(&o.price).filter(|p| (1..D).contains(p)) else {
        return Ok("source");
    };
    let Some(min) = m
        .min_order_size
        .or_else(|| units_from(&q.book["min_order_size"]))
    else {
        return Ok("min_missing");
    };
    let Some(levels) = q.book["asks"].as_array() else {
        return Ok("invalid_book");
    };
    let mut asks = Vec::with_capacity(levels.len());
    for l in levels {
        let (Some(p), Some(s)) = (units_from(&l["price"]), units_from(&l["size"])) else {
            return Ok("invalid_book");
        };
        asks.push((p, s));
    }
    asks.sort_unstable();
    let quote = |b, l| depth::fill(&asks, source, m.fee, min, b, l);
    if let Err(reason) = quote(5000 * D, 0) {
        return Ok(reason);
    }
    let best = asks[0].0;
    let band = best / (D / 20);
    let event = m
        .event_slug
        .strip_suffix("-more-markets")
        .unwrap_or(&m.event_slug);
    if event.is_empty() {
        return Ok("event_missing");
    }
    if db.query_row(
        "SELECT EXISTS(SELECT 1 FROM samples WHERE event=?)",
        [event],
        |r| r.get::<_, bool>(0),
    )? {
        return Ok("duplicate_event");
    }
    let (n,w):(i64,i64)=db.query_row("SELECT count(*),coalesce(sum(won),0) FROM samples WHERE wallet=? AND segment=? AND band=? AND resolved<? AND at>=?",params![o.wallet,m.segment,band,o.seen_ms,t-180*DAY],|r|Ok((r.get(0)?,r.get(1)?)))?;
    let l = lower(n, w);
    let forecast = calibration::forecast(db, &o.wallet, &m.segment, best, o.seen_ms)?;
    // Keep settlement from racing the portfolio limits and order commit.
    let tx = rusqlite::Transaction::new_unchecked(db, rusqlite::TransactionBehavior::Immediate)?;
    let budget = risk(&tx, &o.wallet, &m.segment, t)?;
    let order = if n < 100 {
        Err("cold_start")
    } else if l < 3 * D / 4 {
        Err("confidence")
    } else if budget == 0 {
        Err("risk")
    } else {
        quote(budget, l)
    };
    let mut tiers = json!({});
    for b in TIERS {
        if let Ok(f) = quote(b * D, 0) {
            tiers[b.to_string()] = details(f)
        }
    }
    let reason = order.err().unwrap_or("paper");
    let (cost, shares) = order.map_or((0, 0), |f| (f.cost, f.shares));
    stress::enqueue(&tx, event, &asks, source, min)?;
    let probability = odds::evaluate(
        external,
        &o.condition,
        &o.token,
        &m.event_id,
        m.start_ms,
        o.seen_ms,
        best,
    );
    let at = now_ms();
    if !fresh(o, at) || at - q.exchange_ms > 1500 || at + 60_000 >= m.start_ms {
        return Ok("expired");
    }
    let eligible = if l >= 3 * D / 4 {
        quote(5000 * D, l).ok().map(details)
    } else {
        None
    };
    let audit = json!({
        "forecast":forecast,"revision":"7.5",
        "external":probability,
        "event_id":m.event_id, "slug":m.event_slug, "source":o.source, "tx":o.tx,
        "price_u":source,"best_u":best,"rate_u":m.fee,"n":n,"wins":w,"lower_u":l,
        "budget_u":budget,"fill":order.ok().map(details),"tiers":tiers,"eligible":eligible,
        "book":q.source,"book_age_ms":at-q.exchange_ms,"source_ms":at-o.ts_ms,
        "seen_ms":at-o.seen_ms,"compute_us":tick.elapsed().as_micros() as u64
    });
    tx.execute("INSERT INTO samples(event,market,token,wallet,segment,band,at,start,reason,cost,shares,audit) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",params![event,o.condition,o.token,o.wallet,m.segment,band,at,m.start_ms,reason,cost,shares,audit.to_string()])?;
    let finished = now_ms();
    if !fresh(o, finished) || finished - q.exchange_ms > 1500 || finished + 60000 >= m.start_ms {
        return Ok("expired");
    }
    tx.commit()?;
    Ok("recorded")
}
pub fn outcome(m: &Value, c: &str, token: &str, id: &str) -> Option<i64> {
    let info = parse_market(m, c, token, now_ms(), true).ok()?;
    if info.event_id != id {
        return None;
    }
    let mut resolved = false;
    for k in ["resolutionStatus", "umaResolutionStatus"] {
        if let Some(s) = m[k].as_str().filter(|s| !s.is_empty()) {
            if !s.eq_ignore_ascii_case("resolved") {
                return None;
            }
            resolved = true
        }
    }
    let a = arr(&m["outcomePrices"])?;
    if !resolved || !(a == [json!("0"), json!("1")] || a == [json!("1"), json!("0")]) {
        return None;
    }
    Some((a[info.token_idx] == "1") as i64)
}
