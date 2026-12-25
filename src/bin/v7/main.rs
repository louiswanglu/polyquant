//! V7 is an isolated forward paper experiment. No trading or signing endpoint.
#![recursion_limit = "512"]
mod calibration;
mod consensus;
mod depth;
mod external;
#[allow(dead_code, unused_attributes)]
#[path = "../v6.rs"]
mod feed;
mod inplay;
mod intent;
mod live_score;
mod marks;
mod odds;
mod pair_probe;
mod ranking;
mod remap;
mod report;
mod scorecard;
mod shadow;
mod strategy;
mod stress;
use depth::D;
use feed::{FeedObs, MarketInfo, Quote, arr, now_ms, parse_market, parse_units, units_from};
use reqwest::blocking::Client;
use rusqlite::{Connection, OpenFlags, OptionalExtension, params};
use serde_json::{Value, json};
use std::error::Error;
use std::{
    collections::{HashMap, HashSet},
    path::{Path, PathBuf},
    sync::mpsc,
    thread,
    time::{Duration, Instant},
};
type Result<T> = std::result::Result<T, Box<dyn Error>>;
fn ro(p: impl AsRef<Path>) -> Result<Connection> {
    Ok(Connection::open_with_flags(
        p,
        OpenFlags::SQLITE_OPEN_READ_ONLY,
    )?)
}
fn reject(o: &FeedObs, t: i64) -> Option<&'static str> {
    if o.side != "BUY" {
        return Some("non_buy");
    }
    if o.tx.is_empty() {
        return Some("missing_tx");
    }
    if o.ts_ms <= 0 || o.ts_ms > o.seen_ms || o.seen_ms > t {
        return Some("clock");
    }
    if t - o.ts_ms > 12000 {
        return Some(if o.seen_ms - o.ts_ms > 12000 {
            "late_source"
        } else {
            "decision_ttl"
        });
    }
    if t - o.seen_ms > 4000 {
        return Some("seen_ttl");
    }
    if !parse_units(&o.size).is_some_and(|s| s > 0) {
        return Some("invalid_size");
    }
    None
}
fn fresh(o: &FeedObs, t: i64) -> bool {
    reject(o, t).is_none()
}
fn skip(db: &Connection, reason: &str) -> Result<()> {
    db.execute(
        "INSERT INTO skips VALUES(?,1) ON CONFLICT(reason) DO UPDATE SET n=n+1",
        [reason],
    )?;
    Ok(())
}
type Answer = (FeedObs, std::result::Result<(MarketInfo, Quote), String>);
// No network I/O on the single portfolio writer. Warm metadata lasts at most 15s.
fn worker(
    client: Client,
    ws: Connection,
    lab: mpsc::SyncSender<shadow::Job>,
    out: mpsc::Sender<Answer>,
) -> mpsc::SyncSender<FeedObs> {
    let (tx, rx) = mpsc::sync_channel::<FeedObs>(8);
    thread::spawn(move || {
        let mut cache: HashMap<String, (i64, Value)> = HashMap::new();
        for o in rx {
            let result = (|| {
                let t = now_ms();
                if !fresh(&o, t) {
                    return Err("queue_expired".to_string());
                }
                cache.retain(|_, (at, _)| (0..15000).contains(&(t - *at)));
                if !cache.contains_key(&o.condition) {
                    let v = feed::get_market(&client, &o.condition, false)
                        .map_err(|_| "metadata_unavailable")?;
                    cache.insert(o.condition.clone(), (t, v));
                }
                let v = &cache[&o.condition].1;
                let m = parse_market(v, &o.condition, &o.token, now_ms(), false).map_err(|e| {
                    if e == "unsupported_or_inactive" {
                        let reason = feed::unsupported_detail(v);
                        if reason == "segment_not_target"
                            && lab.try_send((o.clone(), Some(v.clone()), o.ts_ms)).is_err()
                        {
                            return "shadow_busy".into();
                        }
                        reason
                    } else {
                        e.to_string()
                    }
                })?;
                let q = feed::quote_from_ws(&ws, &o.token, &o.condition, now_ms(), o.ts_ms, 1500)
                    .ok()
                    .filter(|q| q.exchange_ms >= o.ts_ms && now_ms() - q.exchange_ms <= 1500);
                let quote = match q {
                    Some(q) => q,
                    None => feed::get_book_rest(&client, &o.token, &o.condition)
                        .map_err(|_| "book_unavailable")?,
                };
                Ok((m, quote))
            })();
            if out.send((o, result)).is_err() {
                break;
            }
        }
    });
    tx
}
fn settle(client: Client, path: PathBuf) -> Result<()> {
    let db = Connection::open(path)?;
    loop {
        let t = now_ms();
        let row=db.query_row("SELECT event,market,token,json_extract(audit,'$.event_id') FROM samples WHERE won IS NULL AND start<? AND checked<? ORDER BY checked LIMIT 1",params![t,t-300000],|r|Ok((r.get::<_,String>(0)?,r.get::<_,String>(1)?,r.get::<_,String>(2)?,r.get::<_,String>(3)?))).optional()?;
        if let Some((event, c, token, id)) = row {
            let won = feed::get_market(&client, &c, true)
                .ok()
                .and_then(|v| strategy::outcome(&v, &c, &token, &id));
            let at = now_ms();
            db.execute(
                "UPDATE samples SET checked=?,won=?,resolved=? WHERE event=? AND won IS NULL",
                params![at, won, won.map(|_| at), event],
            )?;
        }
        if let Err(e) = shadow::resolve(&db, &client) {
            eprintln!("shadow resolution: {e}")
        }
        thread::sleep(Duration::from_secs(2));
    }
}
fn main() -> Result<()> {
    let args: Vec<_> = std::env::args().collect();
    if args.len() == 3 && args[1] == "report" {
        return report::show(&ro(&args[2])?);
    }
    if args.len() != 6 || args[1] != "paper" {
        return Err(
            "v7 paper SPORTS_ROOT NEW_LEDGER CAPITAL_USD SECONDS(0=continuous) | v7 report LEDGER"
                .into(),
        );
    }
    let root = Path::new(&args[2]);
    let path = PathBuf::from(&args[3]);
    let capital = args[4]
        .parse::<i64>()?
        .checked_mul(D)
        .ok_or("capital overflow")?;
    let seconds = args[5].parse::<u64>()?;
    let ws = root.join("v6/data/ws_books.sqlite");
    let selection = root.join("v4/data/selection.json");
    let inputs = [
        ro(root.join("v6/data/direct.sqlite"))?,
        ro(root.join("v5/data/forward.sqlite"))?,
    ];
    let mut roster = feed::get_roster(&selection, now_ms())?.0;
    let start = now_ms();
    let mut cursor = [0i64; 2];
    for (i, input) in inputs.iter().enumerate() {
        cursor[i] = input.query_row("SELECT coalesce(max(id),0) FROM observations", [], |r| {
            r.get(0)
        })?;
    }
    if path.extension().and_then(|s| s.to_str()) != Some("v7db") {
        return Err("dedicated .v7db ledger required".into());
    }
    let lock = std::fs::OpenOptions::new()
        .create(true)
        .truncate(false)
        .write(true)
        .open(path.with_extension("v7lock"))?;
    lock.try_lock()?;
    let db = Connection::open(&path)?;
    strategy::init(&db, capital)?;
    let client = Client::builder()
        .timeout(Duration::from_millis(1800))
        .user_agent("polyquant/v7-paper")
        .build()?;
    let board = live_score::start();
    let (live_tx, live_rx) = mpsc::sync_channel(12);
    let live_db = Connection::open(&path)?;
    let live_client = client.clone();
    let live_board = board.clone();
    thread::spawn(move || inplay::run(live_db, live_client, live_board, live_rx));
    // Independent bounded probes: neither route may issue a signal or mutate the portfolio.
    for (cache, input_path) in [
        (true, "v6/data/direct.sqlite"),
        (false, "v5/data/forward.sqlite"),
    ] {
        let source = root.join(input_path);
        let live = live_tx.clone();
        let ledger = path.clone();
        let c = client.clone();
        thread::spawn(move || {
            loop {
                let sample_from = now_ms();
                let result = (|| -> Result<()> {
                    pair_probe::run(
                        ro(&source)?,
                        Connection::open(&ledger)?,
                        c.clone(),
                        sample_from,
                        cache,
                        &live,
                    )
                })();
                if let Err(e) = result {
                    eprintln!("pair observation (cache={cache}): {e}")
                }
                thread::sleep(Duration::from_secs(30));
            }
        });
    }
    let (lab, lab_rx) = mpsc::sync_channel(32);
    let shadow_db = Connection::open(&path)?;
    let shadow_ws = ro(&ws)?;
    let c = client.clone();
    let lab_thread = thread::spawn(move || shadow::run(shadow_db, shadow_ws, c, lab_rx));
    let feed_db = ro(root.join("v5/data/forward.sqlite"))?;
    let late_db = Connection::open(&path)?;
    let queue = lab.clone();
    let late_thread = thread::spawn(move || {
        if let Err(e) = remap::run(feed_db, late_db, start, cursor[1], queue) {
            eprintln!("remap: {e}")
        }
    });
    let marks_db = Connection::open(&path)?;
    let marks_ws = ro(&ws)?;
    let c = client.clone();
    let marks_thread = thread::spawn(move || {
        loop {
            if let Err(e) = marks::tick(&marks_db, &marks_ws, &c) {
                eprintln!("marks: {e}")
            }
            thread::sleep(Duration::from_millis(500));
        }
    });
    let (buys, buy_rx) = mpsc::sync_channel::<FeedObs>(512);
    let intent_db = Connection::open(&path)?;
    let intent_thread = thread::spawn(move || {
        for o in buy_rx {
            if let Err(e) = intent::observe(&intent_db, &o) {
                eprintln!("intent: {e}")
            }
        }
    });
    let (out, answers) = mpsc::channel();
    let mut workers = vec![];
    for _ in 0..4 {
        workers.push(worker(client.clone(), ro(&ws)?, lab.clone(), out.clone()))
    }
    drop(out);
    let (pulse, rx) = mpsc::sync_channel(1);
    let ledger = path.clone();
    let selection_path = selection.clone();
    thread::spawn(move || report::publish(ledger, selection_path, board, rx));
    let external_rx = external::watcher(path.with_extension("odds.json"));
    let mut quotes = external::Cache::default();
    let mut next_pulse = Instant::now();
    let mut next_audit = Instant::now();
    let stress_db = Connection::open(&path)?;
    let pressure = thread::spawn(move || stress::run(stress_db));
    let settlement = thread::spawn(move || {
        if let Err(e) = settle(client, path) {
            eprintln!("settlement stopped: {e}")
        }
    });
    let mut recent = HashMap::new();
    let mut busy = HashSet::new();
    let mut last = start;
    let timer = Instant::now();
    loop {
        let t = now_ms();
        if settlement.is_finished() {
            return Err("settler unavailable".into());
        }
        if pressure.is_finished()
            || lab_thread.is_finished()
            || late_thread.is_finished()
            || marks_thread.is_finished()
            || intent_thread.is_finished()
        {
            return Err("V7 research worker stopped".into());
        }
        if t - last >= 5000 {
            roster = feed::get_roster(&selection, t)?.0;
            last = t;
            recent.retain(|_, at| t - *at < 60000);
        }
        while let Ok(snapshot) = external_rx.try_recv() {
            quotes = snapshot;
        }
        while let Ok((o, r)) = answers.try_recv() {
            busy.remove(&o.token);
            match r {
                Err(e) => skip(&db, &e)?,
                Ok((m, q)) => {
                    if roster.contains(&o.wallet) {
                        let reason = strategy::record_with_odds(&db, &o, &m, &q, quotes.get(&o))?;
                        if reason != "recorded" {
                            skip(&db, reason)?
                        }
                    }
                }
            }
        }
        if seconds > 0 && timer.elapsed().as_secs() >= seconds {
            if busy.is_empty() {
                break;
            }
        } else {
            for (i, input) in inputs.iter().enumerate() {
                for mut o in feed::read_v5(input, cursor[i], start)? {
                    cursor[i] = o.id;
                    if i == 0 {
                        o.source = "direct".into()
                    }
                    if let Some(reason) = reject(&o, now_ms()).or_else(|| {
                        if !roster.contains(&o.wallet) {
                            Some("off_roster")
                        } else if o.seen_ms < start || o.ts_ms < start {
                            Some("pre_enrollment")
                        } else {
                            None
                        }
                    }) {
                        skip(&db, reason)?;
                        continue;
                    }
                    if buys.try_send(o.clone()).is_err() {
                        shadow::count(&db, "intent_busy")?;
                    }
                    let key = (o.wallet.clone(), o.token.clone(), o.tx.clone());
                    if recent.insert(key, t).is_some() {
                        skip(&db, "same_tx")?;
                        continue;
                    }
                    if !busy.insert(o.token.clone()) {
                        skip(&db, "in_flight")?;
                        continue;
                    }
                    let slot = o
                        .token
                        .bytes()
                        .fold(0usize, |a, b| (a * 31 + b as usize) % workers.len());
                    let token = o.token.clone();
                    match workers[slot].try_send(o) {
                        Ok(()) => (),
                        Err(mpsc::TrySendError::Full(_)) => {
                            busy.remove(&token);
                            skip(&db, "busy")?
                        }
                        Err(_) => return Err("worker stopped".into()),
                    }
                }
            }
        }
        if Instant::now() >= next_audit {
            scorecard::beat(&db, now_ms())?;
            next_audit = Instant::now() + Duration::from_secs(60);
        }
        if Instant::now() >= next_pulse {
            let _ = pulse.try_send((now_ms(), cursor, roster.len(), quotes.status()));
            next_pulse = Instant::now() + Duration::from_secs(5);
        }
        thread::sleep(Duration::from_millis(20));
    }
    report::show(&db)
}
#[cfg(test)]
mod tests;
