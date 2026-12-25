//! Research only: forward windows anchored on observed BUY transactions, never orders.
use super::*;

const WINDOW: i64 = 60_000;
const DAY: i64 = 86_400_000;
const FLOOR: i64 = 5 * D;

pub fn init(db: &Connection) -> Result<()> {
    db.execute_batch(
        "CREATE TABLE IF NOT EXISTS intent_buys(
        token TEXT NOT NULL, wallet TEXT NOT NULL, tx TEXT NOT NULL, idx INTEGER NOT NULL,
        seen INTEGER NOT NULL, amount INTEGER NOT NULL, PRIMARY KEY(token,wallet,tx,idx));
        CREATE INDEX IF NOT EXISTS intent_time ON intent_buys(seen);
        CREATE TRIGGER IF NOT EXISTS intent_trim AFTER INSERT ON intent_buys BEGIN
            DELETE FROM intent_buys WHERE seen < NEW.seen - 86400000;
        END;",
    )?;
    Ok(())
}

pub fn observe(db: &Connection, o: &FeedObs) -> Result<()> {
    if o.side != "BUY" || o.tx.is_empty() || o.wallet.is_empty() || o.token.is_empty() {
        return Ok(());
    }
    let (Some(price), Some(size)) = (parse_units(&o.price), parse_units(&o.size)) else {
        return Ok(());
    };
    if !(1..D).contains(&price) || size <= 0 || o.seen_ms <= 0 {
        return Ok(());
    }
    // We need threshold crossings only. Clamp before summation; never use floating point.
    let amount = (price as i128 * size as i128 / D as i128).min(FLOOR as i128) as i64;
    if amount == 0 {
        return Ok(());
    }
    let idx = o.body["idx"].as_i64().filter(|i| *i >= 0).unwrap_or(-1);
    db.execute(
        "INSERT INTO intent_buys VALUES(?, lower(?), lower(?), ?, ?, ?)
        ON CONFLICT(token,wallet,tx,idx) DO UPDATE SET
        seen=min(seen,excluded.seen), amount=min(amount,excluded.amount)
        WHERE excluded.seen<seen OR excluded.amount<amount",
        params![o.token, o.wallet, o.tx, idx, o.seen_ms, amount],
    )?;
    Ok(())
}

pub fn summary(db: &Connection) -> Result<Value> {
    at(db, now_ms())
}

fn at(db: &Connection, now: i64) -> Result<Value> {
    // Indexed fills supersede the single unindexed fallback. Credit their sum only
    // when the last component has been seen. A split tx is never a repeat buy.
    // RANGE includes simultaneous observations. Overlapping anchors are not iid.
    let sql = "WITH buys AS (
        SELECT token,wallet,tx,
            coalesce(max(seen) FILTER(WHERE idx>=0), min(seen)) AS stamp,
            coalesce(sum(amount) FILTER(WHERE idx>=0), min(amount)) AS cost
        FROM intent_buys WHERE seen BETWEEN ?1 AND ?2 GROUP BY token,wallet,tx
    ), windows AS (
        SELECT stamp,cost,count(*) OVER own AS own_n,sum(cost) OVER own AS total,
            count(*) OVER shared AS all_n FROM buys
        WINDOW own AS (PARTITION BY token,wallet ORDER BY stamp RANGE BETWEEN CURRENT ROW AND ?3 FOLLOWING),
            shared AS (PARTITION BY token ORDER BY stamp RANGE BETWEEN CURRENT ROW AND ?3 FOLLOWING)
    ) SELECT count(*),count(*) FILTER(WHERE stamp<=?2-?3),
        count(*) FILTER(WHERE stamp<=?2-?3 AND own_n>1),
        count(*) FILTER(WHERE stamp<=?2-?3 AND cost<?4),
        count(*) FILTER(WHERE stamp<=?2-?3 AND cost<?4 AND total>=?4),
        count(*) FILTER(WHERE stamp<=?2-?3 AND all_n>own_n) FROM windows";
    Ok(
        db.query_row(sql, params![now - DAY, now, WINDOW, FLOOR], |row| {
            Ok(json!({
                "window_ms": WINDOW, "lookback_ms": DAY, "threshold_usd": 5,
                "txs": row.get::<_,i64>(0)?, "anchors": row.get::<_,i64>(1)?,
                "repeat": row.get::<_,i64>(2)?, "small": row.get::<_,i64>(3)?,
                "crossed_5": row.get::<_,i64>(4)?, "multi_wallet": row.get::<_,i64>(5)?
            }))
        })?,
    )
}

#[cfg(test)]
mod tests {
    use super::*;
    const T: i64 = 2 * DAY;

    fn buy(tx: &str, delay: i64) -> FeedObs {
        FeedObs {
            id: 1,
            source: "wallet".into(),
            stamp: T + delay,
            body: json!({}),
            wallet: "w".into(),
            condition: "c".into(),
            token: "a".into(),
            side: "BUY".into(),
            tx: tx.into(),
            price: "0.5".into(),
            size: "5".into(),
            ts_ms: T,
            seen_ms: T + delay,
        }
    }

    #[test]
    fn indexed_fills_replace_wallet_fallback() -> Result<()> {
        let db = Connection::open_in_memory()?;
        init(&db)?;
        let mut o = buy("X", 0);
        observe(&db, &o)?;
        o.tx = "x".into();
        o.source = "direct".into();
        observe(&db, &o)?;
        o.body = json!({"idx":0});
        observe(&db, &o)?;
        o.source = "chain".into();
        observe(&db, &o)?;
        assert_eq!(at(&db, T + WINDOW)?["small"], 1);
        o.body = json!({"idx":1});
        observe(&db, &o)?;
        let s = at(&db, T + WINDOW)?;
        assert_eq!(s["txs"], 1);
        assert_eq!(s["small"], 0);
        assert_eq!(s["repeat"], 0);
        Ok(())
    }

    #[test]
    fn visible_mature_windows_only() -> Result<()> {
        let db = Connection::open_in_memory()?;
        init(&db)?;
        observe(&db, &buy("b", WINDOW + 1))?;
        observe(&db, &buy("a", 0))?;
        let mut other = buy("c", 100);
        other.wallet = "other".into();
        other.token = "b".into();
        observe(&db, &other)?;
        assert_eq!(at(&db, T + WINDOW - 1)?["anchors"], 0);
        let s = at(&db, T + WINDOW + 1)?;
        assert_eq!(s["crossed_5"], 0);
        assert_eq!(s["multi_wallet"], 0);
        other.token = "a".into();
        observe(&db, &other)?;
        observe(&db, &buy("d", WINDOW))?;
        let s = at(&db, T + WINDOW)?;
        assert_eq!(s["txs"], 4);
        for key in ["anchors", "small", "repeat", "crossed_5", "multi_wallet"] {
            assert_eq!(s[key], 1);
        }
        observe(&db, &buy("new", DAY + WINDOW + 2))?;
        let left: i64 = db.query_row("SELECT count(*) FROM intent_buys", [], |r| r.get(0))?;
        assert_eq!(left, 1);
        Ok(())
    }
}
