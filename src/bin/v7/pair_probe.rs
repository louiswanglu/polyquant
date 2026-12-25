//! Compare real quotes observed on two routes, never used as entry or execution evidence.
use super::*;
const HOUR: i64 = 3_600_000;
pub fn init(db: &Connection) -> Result<()> {
    db.execute_batch("CREATE TABLE IF NOT EXISTS pair_probes(route TEXT,tx TEXT,idx INTEGER,ts INTEGER,seen INTEGER,identity TEXT,reason TEXT,quote_at INTEGER,cost INTEGER,shares INTEGER,PRIMARY KEY(route,tx,idx));
 CREATE INDEX IF NOT EXISTS probe_ts ON pair_probes(ts);")?;
    Ok(())
}
fn identity(v: &Value, cache: bool) -> Option<String> {
    let ts = v["ts_ms"].as_i64()?;
    let seen = v["seen_ms"].as_i64()?;
    if ts <= 0 || seen < ts || v["side"] != "BUY" || v["idx"].as_i64()? < 0 {
        return None;
    }
    if cache && !(ts - 86400000..ts).contains(&v["timing_resolved_ms"].as_i64()?) {
        return None;
    }
    let mut fields = vec![];
    for (k, n) in [
        ("tx", 66),
        ("wallet", 42),
        ("condition", 66),
        ("block_hash", 66),
    ] {
        let s = v[k].as_str()?.to_lowercase();
        if s.len() != n || !s.starts_with("0x") || !s[2..].bytes().all(|b| b.is_ascii_hexdigit()) {
            return None;
        }
        fields.push(s);
    }
    let token = v["token"].as_str()?;
    let p = units_from(&v["price"])?;
    let size = units_from(&v["size"])?;
    let h = v["height"].as_i64()?;
    if token.is_empty()
        || token.len() > 78
        || !token.bytes().all(|b| b.is_ascii_digit())
        || !(1..D).contains(&p)
        || size <= 0
        || h <= 0
    {
        return None;
    }
    Some(json!([fields, token, p, size, h, ts]).to_string())
}
fn measure(
    client: &Client,
    v: &Value,
    out: &Connection,
    live: &mpsc::SyncSender<inplay::Job>,
) -> std::result::Result<(i64, depth::Fill), &'static str> {
    let now = now_ms();
    let seen = v["seen_ms"].as_i64().ok_or("time")?;
    let ts = v["ts_ms"].as_i64().ok_or("time")?;
    if !(0..=500).contains(&(now - seen)) || now - ts > 12000 {
        return Err("delayed");
    }
    let c = v["condition"].as_str().ok_or("identity")?;
    let token = v["token"].as_str().ok_or("identity")?;
    let raw = feed::get_market(client, c, false).map_err(|_| "metadata")?;
    let seg = shadow::category(&raw);
    if raw["events"][0]["live"] == true && raw["events"][0]["ended"] == false {
        if live.try_send((v.clone(), raw.clone(), now_ms())).is_err() {
            let _ = inplay::count(out, "busy");
        }
    }
    if seg.ends_with(":unknown") {
        return Err("market_type");
    }
    let m = feed::parse_with_segment(&raw, c, token, now_ms(), false, Some(seg))?;
    if m.start_ms <= now_ms() + 60000 || raw["ended"] == true || raw["events"][0]["ended"] == true {
        return Err("not_prematch");
    }
    let quote = feed::get_book_rest(client, token, c).map_err(|_| "book")?;
    let at = now_ms();
    if at - ts > 12000
        || at - seen > 4000
        || quote.request_ms < seen
        || quote.exchange_ms < seen
        || at - quote.exchange_ms > 1500
        || at + 60000 >= m.start_ms
    {
        return Err("stale");
    }
    let min = m
        .min_order_size
        .or_else(|| units_from(&quote.book["min_order_size"]))
        .ok_or("min_missing")?;
    let mut asks = vec![];
    for l in quote.book["asks"].as_array().ok_or("book")? {
        asks.push((
            units_from(&l["price"]).ok_or("book")?,
            units_from(&l["size"]).ok_or("book")?,
        ));
    }
    asks.sort_unstable();
    Ok((
        at,
        depth::fill(
            &asks,
            units_from(&v["price"]).ok_or("source")?,
            m.fee,
            min,
            500 * D,
            0,
        )?,
    ))
}
pub fn run(
    input: Connection,
    out: Connection,
    client: Client,
    start: i64,
    cache: bool,
    live: &mpsc::SyncSender<inplay::Job>,
) -> Result<()> {
    let (route, sql) = if cache {
        (
            "cache",
            "SELECT rowid,stamp,body FROM timing_only WHERE rowid>? AND stamp>=? ORDER BY rowid LIMIT 100",
        )
    } else {
        (
            "chain",
            "SELECT id,stamp,body FROM observations WHERE id>? AND stamp>=? AND source='chain' AND channel='rows' ORDER BY id LIMIT 100",
        )
    };
    // Never replay earlier fills or repeatedly scan the source archive on an idle feed.
    let watermark = if cache {
        "SELECT coalesce(max(rowid),0) FROM timing_only"
    } else {
        "SELECT coalesce(max(id),0) FROM observations"
    };
    let mut after: i64 = input.query_row(watermark, [], |r| r.get(0))?;
    let mut cooldown = HashMap::new();
    let mut next = 0i64;
    let mut prune_at = 0;
    loop {
        if cache && now_ms() >= prune_at {
            out.execute(
                "DELETE FROM pair_probes WHERE ts<?",
                [now_ms() - 7 * 24 * HOUR],
            )?;
            prune_at = now_ms() + HOUR;
        }
        let rows = input
            .prepare_cached(sql)?
            .query_map(params![after, start], |r| {
                Ok((
                    r.get::<_, i64>(0)?,
                    r.get::<_, i64>(1)?,
                    r.get::<_, String>(2)?,
                ))
            })?
            .collect::<rusqlite::Result<Vec<_>>>()?;
        for (id, stamp, body) in rows {
            after = id;
            let v: Value = serde_json::from_str(&body)?;
            let Some(key) = identity(&v, cache) else {
                continue;
            };
            let ts = v["ts_ms"].as_i64().unwrap();
            if ts < start || v["seen_ms"].as_i64() != Some(stamp) {
                continue;
            }
            let now = now_ms();
            cooldown.retain(|_, until| *until > now);
            let token = v["token"].as_str().unwrap();
            let result = if now < next || cooldown.contains_key(token) {
                Err("limited")
            } else {
                next = now + 1000;
                cooldown.insert(token.to_string(), now + 60000);
                measure(&client, &v, &out, live)
            };
            let (reason, at, cost, shares) = match result {
                Ok((t, f)) => ("quoted", t, f.cost, f.shares),
                Err(e) => (e, 0, 0, 0),
            };
            out.execute(
                "INSERT OR IGNORE INTO pair_probes VALUES(?,?,?,?,?,?,?,?,?,?)",
                params![
                    route,
                    v["tx"].as_str().unwrap().to_lowercase(),
                    v["idx"].as_i64(),
                    ts,
                    stamp,
                    key,
                    reason,
                    at,
                    cost,
                    shares
                ],
            )?;
        }
        thread::sleep(Duration::from_millis(100));
    }
}
pub fn summary(db: &Connection, now: i64) -> Result<Value> {
    if !db.query_row(
        "SELECT EXISTS(SELECT 1 FROM sqlite_master WHERE name='pair_probes')",
        [],
        |r| r.get::<_, bool>(0),
    )? {
        return Ok(Value::Null);
    }
    let from = now - 24 * HOUR;
    let end = now - 60000;
    let mut outcomes = json!({});
    let mut counts=db.prepare("SELECT route,reason,count(*) FROM pair_probes WHERE ts BETWEEN ? AND ? GROUP BY route,reason")?;
    let mut counts = counts.query(params![from, end])?;
    while let Some(r) = counts.next()? {
        outcomes[r.get::<_, String>(0)?][r.get::<_, String>(1)?] = json!(r.get::<_, i64>(2)?)
    }
    let mut s=db.prepare("SELECT count(*),sum(a.cost>0 AND b.cost=0),sum(b.cost>0 AND a.cost=0),sum(a.cost>0 AND b.cost>0),
 sum(a.cost>=?1 AND b.cost>=?1),avg(100.0*b.cost/b.shares-100.0*a.cost/a.shares) FILTER(WHERE a.cost>=?1 AND b.cost>=?1),
 avg(b.quote_at-a.quote_at) FILTER(WHERE a.cost>0 AND b.cost>0),sum(a.cost>=?1 AND b.cost>=?1 AND 1.0*a.cost/a.shares<1.0*b.cost/b.shares)
 FROM pair_probes a JOIN pair_probes b ON a.tx=b.tx AND a.idx=b.idx AND a.identity=b.identity WHERE a.route='cache' AND b.route='chain' AND a.ts BETWEEN ?2 AND ?3")?;
    let value=s.query_row(params![500*D-D/100,from,end],|r|{let n=|k:usize|r.get::<_,Option<i64>>(k).map(Option::unwrap_or_default);Ok(json!({"matched":n(0)?,"cache_only":n(1)?,"chain_only":n(2)?,"both":n(3)?,"full":n(4)?,"saved_cents":r.get::<_,Option<f64>>(5)?,"faster_ms":r.get::<_,Option<f64>>(6)?,"better":n(7)?,"reasons":outcomes}))})?;
    Ok(value)
}
#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn no_cross_pair_or_partial_price() -> Result<()> {
        let db = Connection::open_in_memory()?;
        init(&db)?;
        let now = now_ms();
        for (id, match_key, cost) in [(1, "same", 500), (2, "different", 500), (3, "same", 30)] {
            for (route, shares) in [("cache", 1000), ("chain", 800)] {
                db.execute(
                    "INSERT INTO pair_probes VALUES(?,?,?,?,?,?,?,?,?,?)",
                    params![
                        route,
                        "t",
                        id,
                        now - 61000,
                        now - 60000,
                        if route == "cache" { "same" } else { match_key },
                        "quoted",
                        now - 59000,
                        cost * D,
                        shares * D
                    ],
                )?;
            }
        }
        let s = summary(&db, now)?;
        assert_eq!(s["matched"], 2);
        assert_eq!(s["both"], 2);
        assert_eq!(s["full"], 1);
        assert_eq!(s["saved_cents"], json!(12.5));
        assert_eq!(s["better"], 1);
        assert_eq!(summary(&db, now - 5000)?["matched"], 0);
        Ok(())
    }
    #[test]
    fn identity_rejects_missing_block_or_future() {
        let h = format!("0x{}", "a".repeat(64));
        let mut v = json!({"tx":h,"condition":h,"token":"42","price":"0.5","size":"5","height":1,"side":"BUY","wallet":format!("0x{}","a".repeat(40)),"idx":3,"ts_ms":200,"seen_ms":230,"timing_resolved_ms":199});
        assert!(identity(&v, true).is_none());
        v["block_hash"] = json!(h);
        assert!(identity(&v, true).is_some());
        v["timing_resolved_ms"] = json!(200);
        assert!(identity(&v, true).is_none());
    }
}
