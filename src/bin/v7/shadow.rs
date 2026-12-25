//! Out-of-universe diagnostics. This module never calls the portfolio writer.
use super::*;
pub type Job = (FeedObs, Option<Value>, i64);
pub fn init(db: &Connection) -> Result<()> {
    db.execute_batch("CREATE TABLE IF NOT EXISTS lab_counts(reason TEXT PRIMARY KEY,n INTEGER NOT NULL);
 CREATE TABLE IF NOT EXISTS lab_quotes(event TEXT PRIMARY KEY,market TEXT NOT NULL,token TEXT NOT NULL,identity TEXT NOT NULL,segment TEXT NOT NULL,origin TEXT NOT NULL,at INTEGER NOT NULL,start INTEGER NOT NULL,cost INTEGER NOT NULL,shares INTEGER NOT NULL,checked INTEGER DEFAULT 0,won INTEGER,resolved INTEGER);
 CREATE INDEX IF NOT EXISTS lab_due ON lab_quotes(won,checked);
 CREATE TABLE IF NOT EXISTS lab_epoch(id INTEGER PRIMARY KEY,at INTEGER NOT NULL);")?;
    db.execute("INSERT OR IGNORE INTO lab_epoch VALUES(1,?)", [now_ms()])?;
    Ok(())
}
pub fn count(db: &Connection, reason: &str) -> Result<()> {
    db.execute(
        "INSERT INTO lab_counts VALUES(?,1) ON CONFLICT(reason) DO UPDATE SET n=n+1",
        [reason],
    )?;
    Ok(())
}
pub fn category(m: &Value) -> String {
    let slug = m["slug"].as_str().unwrap_or("").to_ascii_lowercase();
    let tags = m["tags"].as_array();
    let sport = [
        "nba",
        "wnba",
        "nfl",
        "nhl",
        "mlb",
        "tennis",
        "atp",
        "wta",
        "lol",
        "valorant",
        "cs2",
        "dota2",
        "soccer",
        "basketball",
        "esports",
    ]
    .into_iter()
    .find(|k| {
        slug.split('-').next() == Some(*k)
            || tags.is_some_and(|a| a.iter().any(|tag| tag["slug"].as_str() == Some(k)))
    })
    .unwrap_or("other");
    let kind = match m["sportsMarketType"].as_str() {
        Some(
            x @ ("moneyline"
            | "totals"
            | "spreads"
            | "spread"
            | "child_moneyline"
            | "first_half_totals"
            | "first_half_moneyline"
            | "first_half_spreads"),
        ) => x,
        Some(s) if !s.is_empty() => "other",
        _ => "unknown",
    };
    format!("{sport}:{kind}")
}
fn evaluate(
    db: &Connection,
    ws: &Connection,
    client: &Client,
    (o, raw, confirmed): Job,
) -> Result<String> {
    let origin = if raw.is_some() { "outside" } else { "remapped" };
    if !fresh(&o, now_ms()) {
        return Ok("queue_expired".into());
    }
    let v = match raw {
        Some(v) => v,
        None => match feed::get_market(client, &o.condition, false) {
            Ok(v) => v,
            Err(_) => return Ok("metadata_unavailable".into()),
        },
    };
    let segment = category(&v);
    count(db, &format!("market/{segment}"))?;
    if segment.ends_with(":unknown") {
        return Ok("no_sports_type".into());
    }
    let m = match feed::parse_with_segment(
        &v,
        &o.condition,
        &o.token,
        now_ms(),
        false,
        Some(segment.clone()),
    ) {
        Ok(m) => m,
        Err(e) => return Ok(e.into()),
    };
    let event = m
        .event_slug
        .strip_suffix("-more-markets")
        .unwrap_or(&m.event_slug);
    if event.is_empty() || m.event_id.is_empty() || m.start_ms <= now_ms() + 60000 {
        return Ok("not_prematch".into());
    }
    if db.query_row(
        "SELECT EXISTS(SELECT 1 FROM lab_quotes WHERE event=?)",
        [event],
        |r| r.get::<_, bool>(0),
    )? {
        return Ok("duplicate_event".into());
    }
    let min_time = confirmed.max(o.ts_ms);
    let q = feed::quote_from_ws(ws, &o.token, &o.condition, now_ms(), min_time, 1500)
        .ok()
        .filter(|q| q.exchange_ms >= min_time && now_ms() - q.exchange_ms <= 1500);
    let q = match q {
        Some(q) => q,
        None => match feed::get_book_rest(client, &o.token, &o.condition) {
            Ok(q) => q,
            Err(_) => return Ok("book_unavailable".into()),
        },
    };
    let Some(source) = parse_units(&o.price) else {
        return Ok("source".into());
    };
    let Some(min) = m
        .min_order_size
        .or_else(|| units_from(&q.book["min_order_size"]))
    else {
        return Ok("min_missing".into());
    };
    let Some(levels) = q.book["asks"].as_array() else {
        return Ok("invalid_book".into());
    };
    let mut asks = vec![];
    for row in levels {
        let (Some(p), Some(size)) = (units_from(&row["price"]), units_from(&row["size"])) else {
            return Ok("invalid_book".into());
        };
        asks.push((p, size))
    }
    asks.sort_unstable();
    let f = match depth::fill(&asks, source, m.fee, min, 500 * D, 0) {
        Ok(f) => f,
        Err(e) => return Ok(e.into()),
    };
    let t = now_ms();
    if !fresh(&o, t)
        || m.start_ms <= t + 60000
        || q.exchange_ms < min_time
        || q.received_ms > t
        || t - q.exchange_ms > 1500
    {
        return Ok("expired".into());
    }
    db.execute("INSERT INTO lab_quotes(event,market,token,identity,segment,origin,at,start,cost,shares) VALUES(?,?,?,?,?,?,?,?,?,?)",params![event,o.condition,o.token,m.event_id,segment,origin,t,m.start_ms,f.cost,f.shares])?;
    Ok("quoted".into())
}
pub fn run(db: Connection, ws: Connection, client: Client, rx: mpsc::Receiver<Job>) {
    for job in rx {
        if let Err(e) = evaluate(&db, &ws, &client, job).and_then(|reason| count(&db, &reason)) {
            eprintln!("shadow quote: {e}")
        }
    }
}
pub fn resolve(db: &Connection, client: &Client) -> Result<()> {
    let t = now_ms();
    let row=db.query_row("SELECT event,market,token,identity FROM lab_quotes WHERE won IS NULL AND start<? AND checked<? ORDER BY checked LIMIT 1",params![t,t-300000],|r|Ok((r.get::<_,String>(0)?,r.get::<_,String>(1)?,r.get::<_,String>(2)?,r.get::<_,String>(3)?))).optional()?;
    if let Some((event, c, token, id)) = row {
        let won = feed::get_market(client, &c, true)
            .ok()
            .and_then(|v| strategy::outcome(&v, &c, &token, &id));
        let t = now_ms();
        db.execute(
            "UPDATE lab_quotes SET won=?,resolved=?,checked=? WHERE event=? AND won IS NULL",
            params![won, won.map(|_| t), t, event],
        )?;
    }
    Ok(())
}
pub fn summary(db: &Connection) -> Result<Value> {
    let mut counts = json!({});
    let mut markets = json!({});
    let mut s = db.prepare("SELECT reason,n FROM lab_counts")?;
    let mut rows = s.query([])?;
    while let Some(r) = rows.next()? {
        let k = r.get::<_, String>(0)?;
        let n = r.get::<_, i64>(1)?;
        if let Some(key) = k.strip_prefix("market/") {
            markets[key] = json!(n)
        } else {
            counts[k] = json!(n)
        }
    }
    let mut quotes = vec![];
    let mut stmt=db.prepare("SELECT segment,origin,count(*),count(won),sum(cost),sum(won*shares-cost),sum(cost) FILTER(WHERE won IS NOT NULL) FROM lab_quotes GROUP BY segment,origin ORDER BY count(*) DESC")?;
    let mut rows = stmt.query([])?;
    while let Some(r) = rows.next()? {
        let money = |i: usize| {
            r.get::<_, Option<i64>>(i)
                .map(|x| x.map(|y| y as f64 / D as f64))
        };
        quotes.push(json!({"segment":r.get::<_,String>(0)?,"origin":r.get::<_,String>(1)?,"n":r.get::<_,i64>(2)?,"settled":r.get::<_,i64>(3)?,"cost":money(4)?,"net":money(5)?,"settled_cost":money(6)?}))
    }
    let since = db.query_row("SELECT at FROM lab_epoch WHERE id=1", [], |r| {
        r.get::<_, i64>(0)
    })?;
    Ok(json!({"since":since,"counts":counts,"markets":markets,"quotes":quotes}))
}
#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn isolated_basketball() {
        let v = json!({"conditionId":"c","active":true,"closed":false,"acceptingOrders":true,"events":[{"id":"1","slug":"nba-event"}],"slug":"nba-event-totals","sportsMarketType":"totals","gameStartTime":"2030-01-02T01:00:00Z","feesEnabled":false,"clobTokenIds":["a","b"],"outcomes":["o","u"]});
        assert_eq!(category(&v), "nba:totals");
        assert!(parse_market(&v, "c", "a", 1, false).is_err());
        assert!(feed::parse_with_segment(&v, "c", "a", 1, false, Some(category(&v))).is_ok());
        assert!(feed::parse_with_segment(&v, "c", "x", 1, false, Some(category(&v))).is_err());
    }
}
