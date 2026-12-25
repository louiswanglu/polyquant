//! Late identity confirmations never change the source timestamp or enter orders.
use super::*;
pub fn run(
    input: Connection,
    db: Connection,
    start: i64,
    mut cursor: i64,
    tx: mpsc::SyncSender<shadow::Job>,
) -> Result<()> {
    let mut pending = Vec::<(i64, Value)>::new();
    let mut recent = HashMap::new();
    loop {
        let mut stmt=input.prepare_cached("SELECT id,stamp,body FROM observations WHERE id>? AND source='chain' AND channel='unmapped' ORDER BY id LIMIT 500")?;
        let mut rows = stmt.query([cursor])?;
        while let Some(r) = rows.next()? {
            cursor = r.get(0)?;
            let at: i64 = r.get(1)?;
            if at >= start {
                pending.push((at, serde_json::from_str(&r.get::<_, String>(2)?)?));
            }
        }
        drop(rows);
        let now = now_ms();
        recent.retain(|_, stamp| now - *stamp < 60000);
        let mut wait = vec![];
        for (at, b) in pending.drain(..) {
            let token = b["token"].as_str().unwrap_or_default();
            let ts = b["ts_ms"].as_i64().unwrap_or_default();
            if b["side"] != "BUY" || ts < start || ts > at || token.is_empty() {
                continue;
            }
            if now - at > 4000 || now - ts > 12000 {
                shadow::count(&db, "mapping_expired")?;
                continue;
            }
            let pair=input.query_row("SELECT condition,resolved FROM unresolved WHERE token=? AND resolved IS NOT NULL AND condition IS NOT NULL",[token],|r|Ok((r.get::<_,String>(0)?,r.get::<_,i64>(1)?))).optional()?;
            let Some((condition, resolved)) = pair else {
                wait.push((at, b));
                continue;
            };
            if resolved < at || resolved > now || condition.is_empty() {
                shadow::count(&db, "mapping_clock")?;
                continue;
            }
            if recent.insert(token.to_string(), now).is_some() {
                shadow::count(&db, "mapping_duplicate")?;
                continue;
            }
            let s = |k: &str| b[k].as_str().unwrap_or_default().to_string();
            let o = FeedObs {
                id: 0,
                source: "remapped".into(),
                stamp: at,
                condition: condition.to_lowercase(),
                wallet: s("wallet"),
                token: s("token"),
                tx: s("tx"),
                price: s("price"),
                size: s("size"),
                side: s("side"),
                ts_ms: ts,
                seen_ms: at,
                body: b,
            };
            let result = if tx.try_send((o, None, resolved)).is_ok() {
                "mapping_sent"
            } else {
                "mapping_busy"
            };
            shadow::count(&db, result)?;
        }
        pending = wait;
        thread::sleep(Duration::from_millis(200));
    }
}
