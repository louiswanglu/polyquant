//! Non-trading in-play lab. No inserts into samples, stress, marks or scorecards.
use super::*;
pub type Job = (Value, Value, i64);
pub fn init(db: &Connection) -> Result<()> {
    db.execute_batch("CREATE TABLE IF NOT EXISTS live_counts(reason TEXT PRIMARY KEY,n INTEGER NOT NULL);
 CREATE TABLE IF NOT EXISTS live_seen(game TEXT PRIMARY KEY,segment TEXT,slug TEXT,at INTEGER,score TEXT,period TEXT,clock TEXT,strict INTEGER);
 CREATE TABLE IF NOT EXISTS live_quotes(game TEXT PRIMARY KEY,segment TEXT,slug TEXT,event_id TEXT,market TEXT,token TEXT,at INTEGER,cost INTEGER,shares INTEGER,fee INTEGER,checked INTEGER DEFAULT 0,won INTEGER,resolved INTEGER,audit TEXT NOT NULL);
 CREATE INDEX IF NOT EXISTS live_pending ON live_quotes(won,checked);")?;
    Ok(())
}
pub fn count(db: &Connection, reason: &str) -> Result<()> {
    db.execute(
        "INSERT INTO live_counts VALUES(?,1) ON CONFLICT(reason) DO UPDATE SET n=n+1",
        [reason],
    )?;
    Ok(())
}
fn validate(v: &Value, m: &Value) -> Option<(String, String, String, i64)> {
    let c = v["condition"].as_str()?;
    let token = v["token"].as_str()?;
    let ts = v["ts_ms"].as_i64()?;
    if v["side"] != "BUY"
        || m["conditionId"].as_str()?.to_lowercase() != c.to_lowercase()
        || m["active"] != true
        || m["closed"] != false
        || m["acceptingOrders"] != true
        || m["ended"] == true
    {
        return None;
    }
    let events = m["events"].as_array()?;
    if events.len() != 1 {
        return None;
    }
    let ev = &events[0];
    if ev["live"] != true || ev["ended"] != false || m["live"] == false {
        return None;
    }
    let id = ev["id"]
        .as_str()
        .map(str::to_string)
        .or_else(|| ev["id"].as_i64().map(|i| i.to_string()))?;
    let slug = ev["slug"].as_str()?;
    let start = feed::parse_iso_ms(m["gameStartTime"].as_str()?)?;
    if slug.is_empty() || id.is_empty() || start > ts || ts - start > 8 * 3600000 {
        return None;
    }
    let tokens = arr(&m["clobTokenIds"])?;
    let outcomes = arr(&m["outcomes"])?;
    if tokens.len() != 2
        || tokens[0] == tokens[1]
        || !tokens.iter().any(|t| t.as_str() == Some(token))
        || outcomes.len() != 2
        || outcomes[0] == outcomes[1]
        || outcomes
            .iter()
            .any(|o| o.as_str().is_none_or(|x| x.is_empty()))
    {
        return None;
    }
    let seg = shadow::category(m);
    let (sport, kind) = seg.split_once(':')?;
    if !matches!(sport, "nba" | "wnba" | "nfl" | "nhl" | "soccer")
        || !matches!(kind, "totals" | "moneyline" | "spreads" | "spread")
    {
        return None;
    }
    let key = match ev["gameId"].as_i64().filter(|i| *i > 0) {
        Some(game) if sport != "soccer" => format!("{sport}:{game}"),
        _ => slug.trim_end_matches("-more-markets").to_string(),
    };
    let delay = m["secondsDelay"].as_i64().filter(|n| (0..=3).contains(n))?;
    Some((key, id, seg, delay * 1000))
}
fn check_clock(s: &live_score::State, ev: &Value) -> bool {
    s.game
        .zip(ev["gameId"].as_i64())
        .is_none_or(|(a, b)| a == b)
        && ev["score"].as_str() == Some(s.score.as_str())
        && ev["period"].as_str() == Some(s.period.as_str())
}
fn attempt(
    db: &Connection,
    client: &Client,
    board: &live_score::Shared,
    (v, m, received): Job,
) -> Result<&'static str> {
    let Some((game, id, seg, delay)) = validate(&v, &m) else {
        return Ok("market");
    };
    let ev = &m["events"][0];
    let slug = ev["slug"].as_str().unwrap();
    let ts = v["ts_ms"].as_i64().unwrap();
    let seen = v["seen_ms"].as_i64().unwrap_or_default();
    let now = now_ms();
    if ts > seen || seen > received || received > now || now - received > 500 || now - ts > 8000 {
        return Ok("late");
    }
    let Some(s) = board.lock().unwrap().state(&game, now) else {
        return Ok("no_clock");
    };
    if !check_clock(&s, ev) {
        return Ok("score_mismatch");
    }
    db.execute(
        "INSERT OR IGNORE INTO live_seen VALUES(?,?,?,?,?,?,?,?)",
        params![
            game,
            seg,
            slug,
            now,
            s.score,
            s.period,
            s.clock,
            s.updated > 0
        ],
    )?;
    if s.updated == 0 {
        return Ok("no_timestamp");
    }
    if db.query_row(
        "SELECT EXISTS(SELECT 1 FROM live_quotes WHERE game=? OR event_id=?)",
        params![game, id],
        |r| r.get::<_, bool>(0),
    )? {
        return Ok("duplicate");
    }
    let Some(rate) = feed::fee_rate(&m) else {
        return Ok("fee");
    };
    let Some(source) = units_from(&v["price"]) else {
        return Ok("source");
    };
    let token = v["token"].as_str().unwrap();
    let c = v["condition"].as_str().unwrap();
    let due = now + delay + 250;
    thread::sleep(Duration::from_millis((delay + 250) as u64));
    let Ok(q) = feed::get_book_rest(client, token, c) else {
        return Ok("book");
    };
    let at = now_ms();
    if q.request_ms < due
        || q.exchange_ms < due
        || q.received_ms > at
        || at - q.exchange_ms > 1000
        || at - ts > 10000
        || at - seen > 5000
        || at - s.updated > 5000
    {
        return Ok("expired");
    }
    let Some(after) = board.lock().unwrap().state(&game, at) else {
        return Ok("clock_lost");
    };
    if after.generation != s.generation || after.updated == 0 || !check_clock(&after, ev) {
        return Ok("changed");
    }
    let Some(min) =
        units_from(&m["orderMinSize"]).or_else(|| units_from(&q.book["min_order_size"]))
    else {
        return Ok("min_missing");
    };
    let Some(levels) = q.book["asks"].as_array() else {
        return Ok("book");
    };
    let mut asks = vec![];
    for item in levels {
        let (Some(p), Some(sz)) = (units_from(&item["price"]), units_from(&item["size"])) else {
            return Ok("book");
        };
        asks.push((p, sz));
    }
    asks.sort_unstable();
    let f = match depth::fill(&asks, source, rate, min, 100 * D, 0) {
        Ok(f) => f,
        Err(reason) => return Ok(reason),
    };
    let audit = json!({"score":s.score,"period":s.period,"clock":s.clock,"updated":s.updated,"clock_received":s.at,"after_clock":after.clock,"source":ts,"seen":seen,"delay_ms":delay,"book_ms":q.exchange_ms,"best_u":asks[0].0,"source_u":source,"rate_u":rate});
    db.execute("INSERT INTO live_quotes(game,segment,slug,event_id,market,token,at,cost,shares,fee,audit) VALUES(?,?,?,?,?,?,?,?,?,?,?)",params![game,seg,slug,id,c,token,at,f.cost,f.shares,f.fee,audit.to_string()])?;
    Ok("quoted")
}
fn settle(db: &Connection, client: &Client) -> Result<()> {
    let t = now_ms();
    let pending=db.query_row("SELECT game,event_id,market,token,slug FROM live_quotes WHERE won IS NULL AND checked<? ORDER BY checked LIMIT 1",[t-300000],|r|Ok((r.get::<_,String>(0)?,r.get::<_,String>(1)?,r.get::<_,String>(2)?,r.get::<_,String>(3)?,r.get::<_,String>(4)?))).optional()?;
    if let Some((game, id, c, token, slug)) = pending {
        let won = feed::get_market(client, &c, true)
            .ok()
            .filter(|m| m["events"][0]["slug"].as_str() == Some(slug.as_str()))
            .and_then(|m| strategy::outcome(&m, &c, &token, &id));
        let at = now_ms();
        db.execute(
            "UPDATE live_quotes SET checked=?,won=?,resolved=? WHERE game=? AND won IS NULL",
            params![at, won, won.map(|_| at), game],
        )?;
    }
    Ok(())
}
pub fn run(db: Connection, client: Client, board: live_score::Shared, rx: mpsc::Receiver<Job>) {
    let mut next = 0;
    loop {
        if now_ms() >= next {
            if let Err(e) = settle(&db, &client) {
                eprintln!("live result: {e}")
            }
            next = now_ms() + 15000;
        }
        match rx.recv_timeout(Duration::from_secs(2)) {
            Ok(job) => {
                if let Err(e) = attempt(&db, &client, &board, job).and_then(|r| count(&db, r)) {
                    eprintln!("live observation: {e}")
                }
            }
            Err(mpsc::RecvTimeoutError::Disconnected) => break,
            _ => {}
        }
    }
}
pub fn summary(db: &Connection) -> Result<Value> {
    if !db.query_row(
        "SELECT EXISTS(SELECT 1 FROM sqlite_master WHERE name='live_quotes')",
        [],
        |r| r.get::<_, bool>(0),
    )? {
        return Ok(Value::Null);
    }
    let mut counts = json!({});
    let mut stmt = db.prepare("SELECT reason,n FROM live_counts ORDER BY n DESC")?;
    let mut rows = stmt.query([])?;
    while let Some(r) = rows.next()? {
        counts[r.get::<_, String>(0)?] = json!(r.get::<_, i64>(1)?)
    }
    let mut recent = vec![];
    let mut view = db.prepare(
        "SELECT slug,segment,at,score,period,clock,strict FROM live_seen ORDER BY at DESC LIMIT 10",
    )?;
    let mut items = view.query([])?;
    while let Some(r) = items.next()? {
        recent.push(json!({"event":r.get::<_,String>(0)?,"segment":r.get::<_,String>(1)?,"at":r.get::<_,i64>(2)?,"score":r.get::<_,String>(3)?,"period":r.get::<_,String>(4)?,"clock":r.get::<_,String>(5)?,"strict":r.get::<_,bool>(6)?}));
    }
    Ok(db.query_row("SELECT count(*),count(won),sum(won),sum(cost),sum(won*shares-cost),sum(cost) FILTER(WHERE won IS NOT NULL),(SELECT count(*) FROM live_seen) FROM live_quotes",[],|r|{let usd=|i:usize|r.get::<_,Option<i64>>(i).map(|v|v.map(|n|n as f64/D as f64));let n=r.get::<_,i64>(1)?;Ok(json!({"games":r.get::<_,i64>(6)?,"quotes":r.get::<_,i64>(0)?,"settled":n,"wins":r.get::<_,Option<i64>>(2)?,"cost":usd(3)?,"net":usd(4)?,"settled_cost":usd(5)?,"reasons":counts,"recent":recent}))})?)
}
#[cfg(test)]
mod tests {
    use super::*;
    fn fixture() -> (Value, Value) {
        let ts = feed::parse_iso_ms("2026-12-24T03:30:00Z").unwrap();
        let v = json!({"condition":"c","token":"x","ts_ms":ts,"side":"BUY"});
        let m = json!({"slug":"nba-game-total","conditionId":"c","sportsMarketType":"totals","gameStartTime":"2026-12-24 03:00:00+00","events":[{"id":"1","gameId":42,"slug":"nba-game","live":true,"ended":false,"score":"30-31","period":"Q2"}],"active":true,"closed":false,"acceptingOrders":true,"feesEnabled":false,"secondsDelay":1,"clobTokenIds":["x","y"],"outcomes":["Over","Under"]});
        (v, m)
    }
    #[test]
    fn only_live_research() {
        let (v, m) = fixture();
        assert_eq!(validate(&v, &m).unwrap().0, "nba:42");
        assert!(parse_market(&m, "c", "x", v["ts_ms"].as_i64().unwrap(), false).is_err());
        for (k, a) in [
            ("active", json!(false)),
            ("closed", json!(true)),
            ("secondsDelay", json!(4)),
            ("secondsDelay", Value::Null),
            ("conditionId", json!("bad")),
        ] {
            let mut x = m.clone();
            x[k] = a;
            assert!(validate(&v, &x).is_none());
        }
        let mut x = m.clone();
        x["events"][0]["ended"] = json!(true);
        assert!(validate(&v, &x).is_none())
    }
    #[test]
    fn no_simulated_profit_in_account() -> Result<()> {
        let db = Connection::open_in_memory()?;
        strategy::init(&db, 100000 * D)?;
        db.execute("INSERT INTO live_quotes(game,segment,slug,event_id,market,token,at,cost,shares,fee,won,audit) VALUES('g','nba:totals','g','1','c','x',1,?,?,0,1,'{}')",params![100*D,150*D])?;
        let s = report::snapshot(&db)?;
        assert_eq!(s["inplay"]["net"], 50.0);
        assert_eq!(s["all_net"], 0.0);
        assert_eq!(s["targets"][0]["settled"], 0);
        assert_eq!(s["last_30d_or_less"]["events"], 0);
        assert_eq!(s["stress"]["rows"][0]["orders"], 0);
        Ok(())
    }
    #[test]
    fn wrong_score_or_game_rejected() {
        let (_, m) = fixture();
        let e = &m["events"][0];
        let mut s = live_score::State {
            at: 1,
            updated: 1,
            score: "30-31".into(),
            period: "Q2".into(),
            clock: "01:01".into(),
            game: Some(42),
            generation: 1,
        };
        assert!(check_clock(&s, e));
        s.game = Some(43);
        assert!(!check_clock(&s, e));
        s.game = Some(42);
        s.score = "30-32".into();
        assert!(!check_clock(&s, e))
    }
}
