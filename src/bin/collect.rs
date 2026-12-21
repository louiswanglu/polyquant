use reqwest::blocking::Client;
use rusqlite::{Connection, params};
use serde_json::Value;
use std::{
    error::Error,
    fs, thread,
    time::{Duration, SystemTime, UNIX_EPOCH},
};

type Result<T> = std::result::Result<T, Box<dyn Error>>;
const OVERLAP: i64 = 60;

fn init(db: &Connection) -> Result<()> {
    db.execute_batch(
        "
        PRAGMA journal_mode=WAL;
        CREATE TABLE IF NOT EXISTS trades(
            tx TEXT NOT NULL, wallet TEXT NOT NULL, token TEXT NOT NULL,
            side TEXT NOT NULL, price TEXT NOT NULL, size TEXT NOT NULL,
            ts INTEGER NOT NULL, first_seen_ms INTEGER NOT NULL, raw TEXT NOT NULL,
            UNIQUE(tx,wallet,token,side,price,size,ts));
        CREATE INDEX IF NOT EXISTS by_wallet ON trades(wallet,ts);
        CREATE INDEX IF NOT EXISTS by_time ON trades(ts);
        CREATE INDEX IF NOT EXISTS by_token ON trades(token);
        CREATE TABLE IF NOT EXISTS progress(
            mode TEXT PRIMARY KEY, cursor TEXT, watermark INTEGER, pending INTEGER,
            finished INTEGER NOT NULL DEFAULT 0, version INTEGER NOT NULL DEFAULT 0);
        INSERT OR IGNORE INTO progress(mode) VALUES ('backfill'),('sync');",
    )?;
    Ok(())
}

#[derive(Debug, PartialEq)]
struct State {
    cursor: Option<String>,
    watermark: Option<i64>,
    pending: Option<i64>,
    finished: bool,
    version: i64,
}

fn state(db: &Connection, mode: &str) -> Result<State> {
    Ok(db.query_row(
        "SELECT cursor,watermark,pending,finished,version FROM progress WHERE mode=?",
        [mode],
        |r| {
            Ok(State {
                cursor: r.get(0)?,
                watermark: r.get(1)?,
                pending: r.get(2)?,
                finished: r.get(3)?,
                version: r.get(4)?,
            })
        },
    )?)
}

fn text<'a>(v: &'a Value, key: &str) -> Result<&'a str> {
    v[key]
        .as_str()
        .filter(|s| !s.is_empty())
        .ok_or_else(|| format!("missing {key}").into())
}

fn store(
    db: &mut Connection,
    mode: &str,
    prev: &State,
    page: &Value,
    seen: i64,
) -> Result<(usize, bool)> {
    let rows = page["data"].as_array().ok_or("missing trade array")?;
    let pg = &page["pagination"];
    let more = pg["has_more"].as_bool().ok_or("missing has_more")?;
    let next = if more {
        Some(text(pg, "next_cursor")?)
    } else {
        None
    };
    if more && (rows.is_empty() || next == prev.cursor.as_deref()) {
        return Err("pagination did not advance".into());
    }
    let wallet = mode.strip_prefix("wallet:");
    let txn = db.transaction()?;
    let mut inserted = 0;
    let mut newest = prev.pending;
    let mut last = i64::MAX;
    for r in rows {
        if let Some(expected) = wallet
            && !text(r, "proxy_wallet")?.eq_ignore_ascii_case(expected)
        {
            return Err("wallet filter mismatch".into());
        }
        let ts = r["timestamp"].as_i64().ok_or("invalid timestamp")?;
        if ts <= 0 || ts > last {
            return Err("expected descending trade times".into());
        }
        last = ts;
        newest = Some(newest.unwrap_or(ts).max(ts));
        let side = text(r, "side")?;
        if !matches!(side, "BUY" | "SELL") || !r["price"].is_number() || !r["size"].is_number() {
            return Err("invalid trade fields".into());
        }
        inserted += txn
            .prepare_cached(
                "INSERT INTO trades(tx,wallet,token,side,price,size,ts,first_seen_ms,raw)
            VALUES (?,?,?,?,?,?,?,?,?) ON CONFLICT DO NOTHING",
            )?
            .execute(params![
                text(r, "transaction_hash")?,
                text(r, "proxy_wallet")?,
                text(r, "token_id")?,
                side,
                r["price"].to_string(),
                r["size"].to_string(),
                ts,
                seen,
                r.to_string()
            ])?;
    }
    // Do not advance the committed head until the previous time window is covered.
    let live = mode == "sync" || wallet.is_some();
    let done = !more || (live && prev.watermark.is_none_or(|w| last < w - OVERLAP));
    let watermark = if live && done {
        prev.watermark.max(newest)
    } else {
        prev.watermark
    };
    let cursor = if done { None } else { next };
    let pending = if live && !done { newest } else { None };
    // Anchor live catch-up before a long backfill can open a gap at the head.
    if !live && prev.version == 0 && newest.is_some() {
        txn.execute("UPDATE progress SET watermark=?, version=version+1 WHERE mode='sync' AND watermark IS NULL", [newest])?;
    }
    if txn.execute("UPDATE progress SET cursor=?,watermark=?,pending=?,finished=?,version=version+1 WHERE mode=? AND version=?",
        params![cursor,watermark,pending,!live && done,mode,prev.version])? != 1 {
        return Err("another collector advanced this checkpoint".into());
    }
    txn.commit()?;
    Ok((inserted, done))
}

fn follow(db: &mut Connection, client: &Client, path: &str) -> Result<()> {
    let mut wallets = std::collections::BTreeSet::new();
    for line in fs::read_to_string(path)?.lines() {
        let score: Value = serde_json::from_str(line)?;
        if score["eligible"] == true {
            let wallet = text(&score, "wallet")?.to_ascii_lowercase();
            if wallet.len() != 42
                || !wallet.starts_with("0x")
                || !wallet[2..].bytes().all(|b| b.is_ascii_hexdigit())
            {
                return Err("invalid candidate address".into());
            }
            wallets.insert(wallet);
        }
    }
    if wallets.len() > 50 {
        return Err("at most 50 candidate wallets per request batch".into());
    }
    for (i, wallet) in wallets.iter().enumerate() {
        if i > 0 {
            thread::sleep(Duration::from_millis(500));
        }
        let mode = format!("wallet:{wallet}");
        db.execute("INSERT OR IGNORE INTO progress(mode) VALUES (?)", [&mode])?;
        let prev = state(db, &mode)?;
        let mut req = client
            .get("https://data-api.polymarket.com/v2/trades")
            .query(&[("limit", "100"), ("user", wallet.as_str())]);
        if let Some(cursor) = &prev.cursor {
            req = req.query(&[("cursor", cursor)]);
        }
        let response = req.send()?.error_for_status()?;
        let age = response
            .headers()
            .get("age")
            .and_then(|h| h.to_str().ok())
            .map(str::to_owned);
        let bytes = response.bytes()?;
        let seen = SystemTime::now().duration_since(UNIX_EPOCH)?.as_millis() as i64;
        let page: Value = serde_json::from_slice(&bytes)?;
        let (inserted, done) = store(db, &mode, &prev, &page, seen)?;
        let lag = page["data"][0]["timestamp"]
            .as_i64()
            .map(|t| seen / 1000 - t);
        println!(
            "candidate={} inserted={inserted} latest_age_s={lag:?} cache_age_s={age:?} complete={done}",
            i + 1
        );
    }
    Ok(())
}

fn main() -> Result<()> {
    let args: Vec<_> = std::env::args().skip(1).collect();
    let [cmd, count] = args.as_slice() else {
        return Err(
            "usage: collect backfill PAGES | sync PAGES | watch SECONDS | follow SCORES.jsonl"
                .into(),
        );
    };
    let n: u64 = if cmd == "follow" { 1 } else { count.parse()? };
    if n == 0 || !matches!(cmd.as_str(), "backfill" | "sync" | "watch" | "follow") {
        return Err("invalid mode or count".into());
    }
    let watch = cmd == "watch";
    let mode = if watch { "sync" } else { cmd };
    fs::create_dir_all("data")?;
    let mut db = Connection::open("data/trades.sqlite")?;
    init(&db)?;
    let client = Client::builder()
        .timeout(Duration::from_secs(20))
        .user_agent("polyquant/1.0-rc")
        .build()?;
    if cmd == "follow" {
        return follow(&mut db, &client, count);
    }
    let mut pages = 0;
    loop {
        let prev = state(&db, mode)?;
        if prev.finished {
            println!("backfill exhausted");
            break;
        }
        let mut req = client
            .get("https://data-api.polymarket.com/v2/trades")
            .query(&[("limit", 1000)]);
        if let Some(cursor) = &prev.cursor {
            req = req.query(&[("cursor", cursor)]);
        }
        let response = req.send()?.error_for_status()?;
        let cache_age = response
            .headers()
            .get("age")
            .and_then(|h| h.to_str().ok())
            .and_then(|s| s.parse::<u64>().ok());
        let bytes = response.bytes()?;
        let seen = SystemTime::now().duration_since(UNIX_EPOCH)?.as_millis() as i64;
        let page = serde_json::from_slice(&bytes)?;
        let (inserted, done) = store(&mut db, mode, &prev, &page, seen)?;
        pages += 1;
        let rows = page["data"].as_array().unwrap();
        let age = rows
            .first()
            .and_then(|r| r["timestamp"].as_i64())
            .map(|ts| seen / 1000 - ts);
        println!(
            "{mode} page={pages} rows={} inserted={inserted} latest_age_s={age:?} cache_age_s={cache_age:?} complete={done}",
            rows.len()
        );
        if !watch && (pages >= n || done) {
            break;
        }
        thread::sleep(Duration::from_secs(if watch && done { n } else { 1 }));
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    fn db() -> Connection {
        let db = Connection::open_in_memory().unwrap();
        init(&db).unwrap();
        db
    }

    fn page(times: &[i64], next: Option<&str>) -> Value {
        let data: Vec<_> = times
            .iter()
            .map(|t| {
                json!({"timestamp":t,"transaction_hash":"tx",
            "proxy_wallet":"wallet","token_id":"token","side":"BUY","price":0.3,"size":1})
            })
            .collect();
        json!({"data":data,"pagination":{"has_more":next.is_some(),"next_cursor":next}})
    }

    #[test]
    fn isolated_wallet_progress_and_wrong_address_rollback() -> Result<()> {
        let mut db = db();
        let global = state(&db, "sync")?;
        let mode = "wallet:wallet";
        db.execute("INSERT INTO progress(mode) VALUES(?)", [mode])?;
        let start = state(&db, mode)?;
        let mut bad = page(&[200, 190], None);
        bad["data"][1]["proxy_wallet"] = json!("other");
        assert!(store(&mut db, mode, &start, &bad, 300000).is_err());
        assert_eq!(state(&db, mode)?, start);
        assert_eq!(
            store(&mut db, mode, &start, &page(&[200], Some("a")), 301000)?,
            (1, true)
        );
        assert_eq!(state(&db, mode)?.watermark, Some(200));
        assert_eq!(state(&db, "sync")?, global);
        assert_eq!(
            store(&mut db, "sync", &global, &page(&[200], None), 302000)?.0,
            0
        );
        Ok(())
    }

    #[test]
    fn resume_and_keep_first_observation() -> Result<()> {
        let mut db = db();
        let s = state(&db, "backfill")?;
        store(&mut db, "backfill", &s, &page(&[200], Some("a")), 1000)?;
        assert_eq!(state(&db, "sync")?.watermark, Some(200));
        let s = state(&db, "backfill")?;
        assert_eq!(s.cursor.as_deref(), Some("a"));
        let mut p = page(&[200, 200], None);
        p["data"][1]["size"] = json!(2);
        assert_eq!(store(&mut db, "backfill", &s, &p, 2000)?, (1, true));
        assert!(state(&db, "backfill")?.finished);
        assert_eq!(
            db.query_row("SELECT first_seen_ms FROM trades WHERE size='1'", [], |r| r
                .get::<_, i64>(0))?,
            1000
        );
        Ok(())
    }

    #[test]
    fn catch_up_across_pages_and_ignore_stale_heads() -> Result<()> {
        let mut db = db();
        let mut s = state(&db, "sync")?;
        for (times, cursor, expected) in [
            (vec![200], Some("a"), 200),
            (vec![400, 300], Some("b"), 200),
            (vec![210, 140], Some("c"), 200),
            (vec![139], Some("d"), 400),
            (vec![100], None, 400),
        ] {
            store(&mut db, "sync", &s, &page(&times, cursor), 1000)?;
            s = state(&db, "sync")?;
            assert_eq!(s.watermark, Some(expected));
        }
        assert!(s.cursor.is_none());
        Ok(())
    }

    #[test]
    fn bad_rows_stalled_cursor_and_stale_writer_do_not_advance() -> Result<()> {
        let mut db = db();
        let s = state(&db, "backfill")?;
        assert!(store(&mut db, "backfill", &s, &page(&[200, 201], None), 1000).is_err());
        assert_eq!(state(&db, "backfill")?, s);
        assert_eq!(
            store(&mut db, "backfill", &s, &page(&[200], Some("a")), 1000)?.0,
            1
        );
        let saved = state(&db, "backfill")?;
        assert!(store(&mut db, "backfill", &saved, &page(&[199], Some("a")), 1000).is_err());
        assert!(store(&mut db, "backfill", &s, &page(&[198], None), 1000).is_err());
        assert_eq!(state(&db, "backfill")?, saved);
        assert_eq!(
            db.query_row("SELECT count(*) FROM trades", [], |r| r.get::<_, i64>(0))?,
            1
        );
        Ok(())
    }

    #[test]
    fn init_keeps_summary_indexes() -> Result<()> {
        let db = db();
        let mut statement = db.prepare(
            "SELECT name FROM sqlite_master
             WHERE type='index' AND tbl_name='trades' AND name LIKE 'by_%' ORDER BY name",
        )?;
        let names = statement
            .query_map([], |r| r.get::<_, String>(0))?
            .collect::<std::result::Result<Vec<_>, _>>()?;
        assert_eq!(names, ["by_time", "by_token", "by_wallet"]);
        Ok(())
    }
}
