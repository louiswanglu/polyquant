//! Forward BUY diagnostics only. No interpolation, settlement prices or synthetic fills.
use super::*;

pub fn init(db: &Connection) -> Result<()> {
    db.execute_batch("
        CREATE TABLE IF NOT EXISTS v7_marks(
            event TEXT, horizon TEXT, bid INTEGER, ask INTEGER, exchange_ms INTEGER,
            received_ms INTEGER, captured_ms INTEGER, source TEXT, PRIMARY KEY(event,horizon));
        CREATE INDEX IF NOT EXISTS marks_5 ON samples(at+5000);
        CREATE INDEX IF NOT EXISTS marks_60 ON samples(at+60000);
        CREATE INDEX IF NOT EXISTS marks_close ON samples(start-60000);
        CREATE VIEW IF NOT EXISTS v7_mark_targets AS
            SELECT event, '5s' AS horizon, at+5000 AS due, min(start,at+7500) AS stop FROM samples WHERE at+5000<start
            UNION ALL SELECT event, '60s', at+60000, min(start,at+65000) FROM samples WHERE at+60000<start
            UNION ALL SELECT event, 'pre60s', start-60000, start-52000 FROM samples WHERE start-60000>at;")?;
    Ok(())
}

fn bbo(book: &Value) -> Option<(i64, i64)> {
    let side = |name: &str, buy: bool| {
        let mut best = if buy { 0 } else { D };
        for level in book[name].as_array()? {
            let p = units_from(&level["price"])?;
            if !(1..D).contains(&p) || units_from(&level["size"])? <= 0 {
                return None;
            }
            best = if buy { best.max(p) } else { best.min(p) };
        }
        Some(best)
    };
    let (bid, ask) = (side("bids", true)?, side("asks", false)?);
    (bid > 0 && bid < ask && ask < D).then_some((bid, ask))
}

fn timely(due: i64, stop: i64, exchange: i64, received: i64, now: i64) -> bool {
    due <= exchange
        && exchange <= received
        && received <= now
        && now < stop
        && now - exchange <= 1500
}

// Failed reads leave the target open for retries until its hard deadline. Never hold
// a read cursor on the portfolio ledger during HTTP, or block other fresh WS marks.
pub fn tick(db: &Connection, ws: &Connection, client: &Client) -> Result<()> {
    let sql = "SELECT t.event,t.horizon,t.due,t.stop,s.token,s.market FROM v7_mark_targets t
        JOIN samples s USING(event) LEFT JOIN v7_marks m USING(event,horizon)
        WHERE m.event IS NULL AND t.due BETWEEN ?1-8000 AND ?1 AND t.stop>?1 AND s.won IS NULL
        ORDER BY t.stop LIMIT 32";
    let targets = db
        .prepare(sql)?
        .query_map([now_ms()], |r| {
            Ok((
                r.get::<_, String>(0)?,
                r.get::<_, String>(1)?,
                r.get::<_, i64>(2)?,
                r.get::<_, i64>(3)?,
                r.get::<_, String>(4)?,
                r.get::<_, String>(5)?,
            ))
        })?
        .collect::<rusqlite::Result<Vec<_>>>()?;
    let mut fallback = None;
    for rest in [false, true] {
        for (i, (event, horizon, due, stop, token, market)) in targets.iter().enumerate() {
            if rest && fallback != Some(i) {
                continue;
            }
            let now = now_ms();
            if !(*due..*stop).contains(&now) {
                continue;
            }
            let quote = if rest {
                feed::get_book_rest(client, token, market)
            } else {
                feed::quote_from_ws(ws, token, market, now, *due, 1500)
            };
            let mark = quote.ok().and_then(|q| {
                let (bid, ask) = bbo(&q.book)?;
                let at = now_ms();
                timely(*due, *stop, q.exchange_ms, q.received_ms, at).then_some((q, bid, ask, at))
            });
            if let Some((q, bid, ask, at)) = mark {
                db.execute(
                    "INSERT OR IGNORE INTO v7_marks VALUES(?,?,?,?,?,?,?,?)",
                    params![
                        event,
                        horizon,
                        bid,
                        ask,
                        q.exchange_ms,
                        q.received_ms,
                        at,
                        q.source
                    ],
                )?;
            } else if fallback.is_none() {
                fallback = Some(i);
            }
        }
    }
    Ok(())
}

pub fn summary(db: &Connection) -> Result<Value> {
    let mut result = json!({});
    let now = now_ms();
    for key in ["5s", "60s", "pre60s"] {
        let mut stmt = db.prepare(
            "WITH marks AS (
            SELECT t.stop,m.bid,m.ask,s.cost,s.shares,json_extract(s.audit,'$.best_u') AS entry
            FROM v7_mark_targets t JOIN samples s USING(event)
            LEFT JOIN v7_marks m USING(event,horizon) WHERE t.horizon=?1 AND t.due<=?2)
            SELECT count(*),count(bid),count(*) FILTER(WHERE bid IS NULL AND stop<=?2),
            avg(ask-entry),avg(bid-entry),avg((bid+ask)*0.5-entry),
            count(bid) FILTER(WHERE cost>0 AND shares>0),
            avg(bid-1.0*cost*?3/shares) FILTER(WHERE cost>0 AND shares>0) FROM marks",
        )?;
        result[key] = stmt.query_row(params![key, now, D], |r| {
            let (due, observed, missed) = (
                r.get::<_, i64>(0)?,
                r.get::<_, i64>(1)?,
                r.get::<_, i64>(2)?,
            );
            let cents = |i: usize| {
                r.get::<_, Option<f64>>(i)
                    .map(|v| v.map(|x| x * 100. / D as f64))
            };
            Ok(
                json!({"due":due,"observed":observed,"missed":missed,"pending":due-observed-missed,
                "coverage":(due>0).then(||observed as f64/due as f64),
                "ask_delta_cents":cents(3)?,"bid_delta_cents":cents(4)?,"mid_delta_cents":cents(5)?,
                "filled":r.get::<_,i64>(6)?,"fill_bid_delta_cents":cents(7)?}),
            )
        })?;
    }
    Ok(result)
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn requires_two_sides_and_live_window() {
        let mut b = json!({"bids":[{"price":"0.65","size":"2"}],"asks":[]});
        assert_eq!(bbo(&b), None);
        b["asks"] = json!([{"price":"0.66","size":"1"}]);
        assert_eq!(bbo(&b), Some((650000000, 660000000)));
        b["asks"][0]["price"] = json!("0.64");
        assert_eq!(bbo(&b), None);
        assert!(timely(10, 3000, 10, 11, 12));
        assert!(!timely(10, 3000, 9, 11, 12));
        assert!(!timely(10, 3000, 10, 11, 1511));
        assert!(!timely(10, 3000, 2999, 2999, 3000));
    }
    #[test]
    fn no_backfill_and_buy_sign() -> Result<()> {
        let db = Connection::open_in_memory()?;
        strategy::init(&db, 10000 * D)?;
        init(&db)?;
        assert!(summary(&db)?["5s"]["coverage"].is_null());
        db.execute("INSERT INTO samples(event,market,token,wallet,segment,band,at,start,reason,cost,shares,audit)
            VALUES('e','m','t','w','s',14,1000,100000,'paper',710000000,1000000000,?)",
            [json!({"best_u":700000000}).to_string()])?;
        db.execute(
            "INSERT INTO v7_marks VALUES('e','5s',720000000,740000000,6001,6002,6003,'ws')",
            [],
        )?;
        let s = summary(&db)?;
        assert_eq!(s["5s"]["mid_delta_cents"], json!(3.0));
        assert_eq!(s["5s"]["fill_bid_delta_cents"], json!(1.0));
        assert_eq!(s["pre60s"]["missed"], 1);
        assert!(s["60s"]["ask_delta_cents"].is_null());
        Ok(())
    }
}
