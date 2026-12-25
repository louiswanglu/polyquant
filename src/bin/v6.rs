//! PolyQuant V6: Rust paper execution engine over V5 verified observations.
//! No order signing, credentials, or live trading adapter exists in this binary.
#![recursion_limit = "512"]

use reqwest::blocking::Client;
use rusqlite::{params, Connection, OptionalExtension};
use serde_json::{json, Value};
use std::collections::HashSet;
use std::collections::HashMap;
use std::error::Error;
use std::fs;
use std::os::unix::io::AsRawFd;
use std::path::{Path, PathBuf};
use std::thread;
use std::time::{Duration, SystemTime, UNIX_EPOCH};

const D: i64 = 1_000_000_000;
const STAKE: i64 = 5 * D;
const CAPITAL: i64 = 300 * D;
const MAX_EXPOSURE: i64 = 90 * D;
const MAX_AGE_MS: i64 = 60_000;
const DELAY_MS: i64 = 250;
const MAX_CHASE: i64 = 2 * D / 100;
const MAX_PRICE: i64 = 9 * D / 10;
const ROSTER_MAX_AGE: i64 = 900_000;
const DRAFT_VERSION: &str = "v6-rust-paper-29";

// High-notional paper-only experiment arm: same source/execution rules as
// `chain` but $1000 notional per order. Its paper capital and caps are scaled
// 200x to keep the same relative risk limits: capital $60,000, max exposure
// $18,000, daily stop $1,800. It is ALWAYS simulated paper; no live trading,
// keys or signing exists. The five original arms remain untouched
// ($5 stake, $300 capital, $90 max exposure, $9 daily stop).
const HIGH_NOTIONAL_STAKE: i64 = 1000 * D;
const HIGH_NOTIONAL_CAPITAL: i64 = 60_000 * D;
fn stake_for(pool: &str) -> i64 { if pool == "chain_big" { HIGH_NOTIONAL_STAKE } else { STAKE } }
fn capital_for(pool: &str) -> i64 { if pool == "chain_big" { HIGH_NOTIONAL_CAPITAL } else { CAPITAL } }
fn max_exposure_for(pool: &str) -> i64 { if pool == "chain_big" { MAX_EXPOSURE * 200 } else { MAX_EXPOSURE } }

// Independent low-source-floor experiment arm. It has its own $300 paper
// ledger and still stakes $5 per order, so the only changed parameter is the
// V4 source batch minimum. Main arms keep $5 and remain untouched.
// 2.5 nominal is stored as 2.499998 due price*size integer truncation, so
// use $2.4 as the effective floor to include the intended two-$1.25 batches
// without relaxing to the $1.25 noise level.
const LOW_SOURCE_FLOOR: i64 = 24 * D / 10;
// Model-cohort observation arm: same $5 chain rules, but only V4 `model`
// candidate wallets. Separate $300 paper ledger; never live.
const MODEL_POOL: &str = "model";
fn source_floor(pool: &str) -> i64 { if pool == "chain_low" { LOW_SOURCE_FLOOR } else { STAKE } }
fn source_floor_reason(pool: &str, source_usd: i64) -> Option<&'static str> {
    if source_usd < source_floor(pool) { Some("source_usd_below_min") } else { None }
}

pub(crate) fn now_ms() -> i64 {
    SystemTime::now().duration_since(UNIX_EPOCH).unwrap().as_millis() as i64
}

pub(crate) fn parse_units(s: &str) -> Option<i64> {
    let s = s.trim();
    if s.is_empty() || s.len() > 80 || s.starts_with('-') || s.starts_with('+') { return None; }
    let mut parts = s.split('.');
    let whole = parts.next()?;
    let frac = parts.next().unwrap_or("");
    if parts.next().is_some() || whole.is_empty() && frac.is_empty() { return None; }
    if !whole.bytes().all(|c| c.is_ascii_digit()) || !frac.bytes().all(|c| c.is_ascii_digit()) { return None; }
    let w: i128 = if whole.is_empty() { 0 } else { whole.parse().ok()? };
    let mut f: i128 = 0;
    let mut place: i128 = D as i128 / 10;
    for c in frac.chars().take(9) {
        let d = c.to_digit(10)? as i128;
        f += d * place;
        place /= 10;
    }
    let total = w.checked_mul(D as i128)?.checked_add(f)?;
    i64::try_from(total).ok()
}

pub(crate) fn units_from(v: &Value) -> Option<i64> {
    if let Some(s) = v.as_str() { parse_units(s) }
    else if let Some(n) = v.as_number() { parse_units(&n.to_string()) }
    else { None }
}

fn fmt_fixed(u: i64, digits: usize) -> String {
    let neg = u < 0;
    let a = (u as i128).abs();
    let whole = a / D as i128;
    let frac = (a % D as i128) as u64;
    let mut digits_s = format!("{:09}", frac);
    digits_s.truncate(digits);
    format!("{}{}{}{}", if neg { "-" } else { "" }, whole, if digits > 0 { "." } else { "" }, digits_s)
}

fn usd(u: i64) -> String { fmt_fixed(u, 6) }
fn price_str(u: i64) -> String { fmt_fixed(u, 6) }

fn days_from_civil(y: i64, m: i64, d: i64) -> i64 {
    let y = if m <= 2 { y - 1 } else { y };
    let era = if y >= 0 { y } else { y - 399 } / 400;
    let yoe = y - era * 400;
    let mp = (m + 9) % 12;
    let doy = (153 * mp + 2) / 5 + d - 1;
    let doe = yoe * 365 + yoe / 4 - yoe / 100 + doy;
    era * 146_097 + doe - 71_9468
}

pub(crate) fn parse_iso_ms(s: &str) -> Option<i64> {
    let s = s.trim();
    let sep = s.find(['T', ' '])?;
    let (date_s, rest) = (&s[..sep], &s[sep + 1..]);
    let dparts: Vec<&str> = date_s.split('-').collect();
    if dparts.len() != 3 { return None; }
    let y: i64 = dparts[0].parse().ok()?;
    let m: i64 = dparts[1].parse().ok()?;
    let d: i64 = dparts[2].parse().ok()?;
    if !(1..=12).contains(&m) || !(1..=31).contains(&d) { return None; }
    let (time_s, tz_sec) = if let Some(stripped) = rest.strip_suffix('Z') { (stripped, 0) }
    else {
        let pos = rest.rfind(['+', '-'])?;
        let sign = if &rest[pos..pos + 1] == "+" { 1 } else { -1 };
        let tail = &rest[pos + 1..];
        let (oh, om) = if let Some((a, b)) = tail.split_once(':') { (a.parse::<i64>().ok()?, b.parse::<i64>().ok()?) }
            else { (tail.parse::<i64>().ok()?, 0) };
        (&rest[..pos], sign * (oh * 3600 + om * 60))
    };
    let tparts: Vec<&str> = time_s.split(':').collect();
    if tparts.len() != 3 { return None; }
    let h: i64 = tparts[0].parse().ok()?;
    let mi: i64 = tparts[1].parse().ok()?;
    let (sec_s, ms) = if let Some((a, b)) = tparts[2].split_once('.') {
        let mut b2: String = b.chars().take(3).collect();
        while b2.len() < 3 { b2.push('0'); }
        (a, b2.parse::<i64>().ok()?)
    } else { (tparts[2], 0) };
    let sec: i64 = sec_s.parse().ok()?;
    if !(0..24).contains(&h) || !(0..60).contains(&mi) || !(0..61).contains(&sec) { return None; }
    Some(days_from_civil(y, m, d) * 86_400_000 + (h * 3600 + mi * 60 + sec) * 1000 + ms - tz_sec * 1000)
}

pub(crate) fn arr(v: &Value) -> Option<Vec<Value>> {
    if v.is_array() { return v.as_array().cloned(); }
    if let Some(s) = v.as_str() { return serde_json::from_str::<Value>(s).ok()?.as_array().cloned(); }
    None
}

fn segment(m: &Value) -> Option<String> {
    let kind = m["sportsMarketType"].as_str().unwrap_or("");
    let slug = m["slug"].as_str().unwrap_or("").to_lowercase();
    let tags: Vec<String> = m["tags"].as_array().map(|a| a.iter().filter_map(|t| t["slug"].as_str()).map(|s| s.to_lowercase()).collect()).unwrap_or_default();
    if tags.iter().any(|t| t == "soccer") && matches!(kind, "moneyline" | "totals" | "first_half_totals") {
        return Some(format!("soccer:{}", kind));
    }
    for prefix in ["cs2", "dota2"] {
        if slug.starts_with(&format!("{}-", prefix)) {
            if kind == "moneyline" { return Some(format!("{}:series", prefix)); }
            if kind == "child_moneyline" { return Some(format!("{}:map", prefix)); }
        }
    }
    None
}

pub(crate) fn fee_rate(m: &Value) -> Option<i64> {
    if m["feesEnabled"].as_bool() == Some(false) { return Some(0); }
    if m["feesEnabled"].as_bool() == Some(true) {
        let f = &m["feeSchedule"];
        if f["takerOnly"].as_bool() == Some(true) && f["exponent"].as_i64() == Some(1) {
            let r = units_from(&f["rate"])?;
            if (0..=D).contains(&r) { return Some(r); }
        }
    }
    None
}

pub(crate) struct MarketInfo {
    pub(crate) event_id: String, pub(crate) event_slug: String, pub(crate) segment: String, pub(crate) outcome: String,
    pub(crate) start_ms: i64, pub(crate) fee: i64, pub(crate) token_idx: usize, pub(crate) min_order_size: Option<i64>,
}


// Structured sub-reason for "unsupported_or_inactive" without changing the
// stable reason code (funnel/panel/tests key on that). It explains whether the
// market was closed, inactive, not accepting orders, or not in a target segment.
pub(crate) fn unsupported_detail(m: &Value) -> String {
    let closed = m["closed"].as_bool() == Some(true);
    let active = m["active"].as_bool() == Some(true);
    let accepting = m["acceptingOrders"].as_bool() == Some(true);
    if closed { return "market_closed".into(); }
    if !active { return "market_inactive".into(); }
    if !accepting { return "not_accepting_orders".into(); }
    if segment(m).unwrap_or_default().is_empty() { return "segment_not_target".into(); }
    "other".into()
}

pub(crate) fn parse_market(m: &Value, condition: &str, token: &str, now: i64, for_settle: bool) -> Result<MarketInfo, &'static str> {
    parse_with_segment(m,condition,token,now,for_settle,None)
}

// Optional classification is only for the V7 non-trading research ledger.
pub(crate) fn parse_with_segment(m: &Value, condition: &str, token: &str, now: i64, for_settle: bool, research: Option<String>) -> Result<MarketInfo, &'static str> {
    let cid = m["conditionId"].as_str().unwrap_or("");
    if !cid.eq_ignore_ascii_case(condition) { return Err("market_mismatch"); }
    let closed = m["closed"].as_bool() == Some(true);
    if for_settle { if !closed { return Err("not_closed"); } }
    else if closed || m["active"].as_bool() != Some(true) || m["acceptingOrders"].as_bool() != Some(true) {
        return Err("unsupported_or_inactive");
    }
    let events = m["events"].as_array().ok_or("market_mismatch")?;
    if events.len() != 1 { return Err("market_mismatch"); }
    let ev = &events[0];
    let event_id = ev["id"].as_i64().map(|n| n.to_string()).or_else(|| ev["id"].as_str().map(str::to_string)).ok_or("market_mismatch")?;
    let event_slug = ev["slug"].as_str().unwrap_or("").to_string();
    if event_slug.is_empty() { return Err("market_mismatch"); }
    let tokens = arr(&m["clobTokenIds"]).ok_or("market_mismatch")?;
    let outcomes = arr(&m["outcomes"]).ok_or("market_mismatch")?;
    if tokens.len() != 2 || outcomes.len() != 2 || tokens[0] == tokens[1] { return Err("market_mismatch"); }
    let mut token_idx = None;
    for (i, t) in tokens.iter().enumerate() {
        if t.as_str() == Some(token) { token_idx = Some(i); }
    }
    let token_idx = token_idx.ok_or("market_mismatch")?;
    let outcome = outcomes[token_idx].as_str().unwrap_or("").to_string();
    if outcome.is_empty() { return Err("market_mismatch"); }
    let seg = segment(m).or(research).unwrap_or_default();
    let fee = fee_rate(m).unwrap_or(0);
    let start_ms = m["gameStartTime"].as_str().and_then(parse_iso_ms).unwrap_or(0);
    if !for_settle {
        if seg.is_empty() { return Err("unsupported_or_inactive"); }
        if fee_rate(m).is_none() { return Err("unknown_fee"); }
        if start_ms == 0 { return Err("unknown_start"); }
        if ev["live"].as_bool() == Some(true) || m["live"].as_bool() == Some(true) { return Err("not_prematch"); }
        if start_ms <= now { return Err("not_prematch"); }
    }
    // Gamma publishes orderMinSize on the same market response as the other
    // metadata, so a fresh WS book needs no REST /book round-trip just to
    // learn the minimum size. Fall back to the book field when absent.
    let min_order_size = units_from(&m["orderMinSize"]).filter(|x| *x > 0);
    Ok(MarketInfo { event_id, event_slug, segment: seg, outcome, start_ms, fee, token_idx, min_order_size })
}

#[derive(Debug)]
struct Fill { shares: i64, principal: i64, fee: i64, cost: i64, vwap: i64, best_ask: i64 }

fn compute_fill(asks: &Value, source: i64, rate: i64, stake: i64) -> Result<Fill, &'static str> {
    let levels = asks.as_array().ok_or("invalid_book")?;
    let mut parsed = Vec::with_capacity(levels.len());
    for l in levels {
        let p = units_from(&l["price"]).ok_or("invalid_book")?;
        let q = units_from(&l["size"]).ok_or("invalid_book")?;
        if p <= 0 || p >= D || q <= 0 { return Err("invalid_book"); }
        parsed.push((p, q));
    }
    parsed.sort_by_key(|x| x.0);
    if parsed.is_empty() { return Err("invalid_book"); }
    if parsed[0].0 > source + MAX_CHASE { return Err("price_chase"); }
    let mut remaining = stake;
    let mut shares = 0i64;
    let mut principal = 0i64;
    let mut fee_total = 0i64;
    let mut best_ask = parsed[0].0;
    for (i, (p, q)) in parsed.into_iter().enumerate() {
        if p > source + MAX_CHASE { break; }
        if i == 0 { best_ask = p; }
        let unit_fee = ((rate as i128) * (p as i128) * ((D - p) as i128) / ((D as i128) * (D as i128))) as i64;
        let unit_cost = p + unit_fee;
        let affordable = (remaining as i128) * (D as i128) / (unit_cost as i128);
        let take = (q as i128).min(affordable);
        if take <= 0 { break; }
        let principal_take = (take * p as i128 / D as i128) as i64;
        let fee_take = (take * unit_fee as i128 / D as i128) as i64;
        let cost_take = principal_take + fee_take;
        shares += take as i64;
        principal += principal_take;
        fee_total += fee_take;
        remaining -= cost_take;
        if remaining <= 1_000 { break; }
    }
    if remaining > D / 100 { return Err("insufficient_depth"); }
    if shares <= 0 { return Err("insufficient_depth"); }
    let vwap = (principal as i128 * D as i128 / shares as i128) as i64;
    Ok(Fill { shares, principal, fee: fee_total, cost: principal + fee_total, vwap, best_ask })
}

fn init_db(conn: &Connection) -> rusqlite::Result<()> {
    conn.execute_batch(r#"
        PRAGMA journal_mode=WAL;
        PRAGMA busy_timeout=8000;
        CREATE TABLE IF NOT EXISTS meta(k TEXT PRIMARY KEY, v TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS orders(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            pool TEXT NOT NULL, ident TEXT NOT NULL, status TEXT NOT NULL,
            ts_ms INTEGER, seen_ms INTEGER, body TEXT NOT NULL,
            UNIQUE(pool, ident));
        CREATE INDEX IF NOT EXISTS v6_pool_status ON orders(pool,status);
        CREATE INDEX IF NOT EXISTS v6_time ON orders(ts_ms);
        CREATE TABLE IF NOT EXISTS errors(
            id INTEGER PRIMARY KEY AUTOINCREMENT, stamp INTEGER NOT NULL, message TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS settlements(
            order_id INTEGER PRIMARY KEY, observed_ms INTEGER NOT NULL, raw TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS gate_queue(
            id INTEGER PRIMARY KEY AUTOINCREMENT, pool TEXT NOT NULL, ident TEXT NOT NULL,
            attempt TEXT NOT NULL, due_ms INTEGER NOT NULL, queued_ms INTEGER NOT NULL,
            UNIQUE(pool,ident));
        CREATE INDEX IF NOT EXISTS v6_gate_due ON gate_queue(due_ms);
        CREATE TABLE IF NOT EXISTS ws_watch(
            token TEXT PRIMARY KEY, condition TEXT NOT NULL, first_ms INTEGER NOT NULL, until_ms INTEGER NOT NULL, source TEXT);
        CREATE INDEX IF NOT EXISTS v6_watch_until ON ws_watch(until_ms);
        CREATE TABLE IF NOT EXISTS health_samples(
            id INTEGER PRIMARY KEY AUTOINCREMENT, ts_ms INTEGER NOT NULL, version TEXT, attempts INTEGER, accepted INTEGER,
            pending INTEGER, won INTEGER, lost INTEGER, rejected INTEGER, gate_queue INTEGER, errors_total INTEGER,
            ws_valid INTEGER, ws_fresh INTEGER, ws_gaps INTEGER, ws_bad INTEGER, ws_watch_active INTEGER, body TEXT);
        CREATE INDEX IF NOT EXISTS v6_health_ts ON health_samples(ts_ms);
    "#)
}

fn meta_get(conn: &Connection, k: &str) -> Option<String> {
    conn.query_row("SELECT v FROM meta WHERE k=?", [k], |r| r.get(0)).optional().ok().flatten()
}
fn meta_set(conn: &Connection, k: &str, v: &str) -> rusqlite::Result<()> {
    conn.execute("INSERT INTO meta VALUES(?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v", params![k,v])?; Ok(())
}
fn log_error(conn: &Connection, msg: &str) {
    let _ = conn.execute("INSERT INTO errors(stamp,message) VALUES(?,?)", params![now_ms(), msg]);
    let _ = conn.execute("DELETE FROM errors WHERE id <= (SELECT max(id)-200 FROM errors)", []);
}

#[derive(Clone)]
pub(crate) struct FeedObs {
    pub(crate) id: i64, pub(crate) source: String, #[allow(dead_code)] pub(crate) stamp: i64, #[allow(dead_code)] pub(crate) body: Value,
    pub(crate) wallet: String, pub(crate) condition: String, pub(crate) token: String, pub(crate) side: String,
    pub(crate) tx: String, pub(crate) price: String, pub(crate) size: String, pub(crate) ts_ms: i64, pub(crate) seen_ms: i64,
}

pub(crate) fn read_v5(conn: &Connection, after_id: i64, enrolled: i64) -> Result<Vec<FeedObs>, String> {
    let mut stmt = conn.prepare("SELECT id,source,stamp,body FROM observations WHERE id>? AND stamp>? AND source IN ('wallet','chain') AND channel='rows' ORDER BY id LIMIT 500")
        .map_err(|e| e.to_string())?;
    let mut out = Vec::new();
    let rows = stmt.query_map(params![after_id, enrolled], |r| {
        Ok((r.get::<_, i64>(0)?, r.get::<_, String>(1)?, r.get::<_, i64>(2)?, r.get::<_, String>(3)?))
    }).map_err(|e| e.to_string())?;
    for row in rows {
        let (id, source, stamp, body_s) = row.map_err(|e| e.to_string())?;
        let b: Value = serde_json::from_str(&body_s).map_err(|e| e.to_string())?;
        let getstr = |k: &str| b[k].as_str().unwrap_or("").to_string();
        let wallet = getstr("wallet").to_lowercase();
        let condition = getstr("condition").to_lowercase();
        let token = getstr("token");
        let side = getstr("side");
        let tx = getstr("tx").to_lowercase();
        let price = b["price"].as_str().unwrap_or("").to_string();
        let size = b["size"].as_str().unwrap_or("").to_string();
        let ts_ms = b["ts_ms"].as_i64().unwrap_or(-1);
        let seen_ms = b["seen_ms"].as_i64().unwrap_or(stamp);
        if wallet.is_empty() || condition.is_empty() || token.is_empty() { continue; }
        out.push(FeedObs { id, source, stamp, body: b, wallet, condition, token, side, tx, price, size, ts_ms, seen_ms });
    }
    Ok(out)
}

#[derive(Clone)]
struct Attempt {
    pool: String, source: String, obs_id: i64, ident: String, wallet: String, condition: String,
    token: String, tx: String, price: String, size: String, ts_ms: i64, seen_ms: i64, ingest_ms: i64,
    side: String,
}

fn attempt_to_json(a:&Attempt)->Value { json!({"pool":a.pool,"source":a.source,"obs_id":a.obs_id,"ident":a.ident,"wallet":a.wallet,"condition":a.condition,"token":a.token,"tx":a.tx,"price":a.price,"size":a.size,"ts_ms":a.ts_ms,"seen_ms":a.seen_ms,"ingest_ms":a.ingest_ms,"side":a.side}) }
fn attempt_from_json(v:&Value)->Option<Attempt> {
    let g=|k:&str|v[k].as_str().map(str::to_string);
    Some(Attempt{pool:g("pool")?,source:g("source")?,obs_id:v["obs_id"].as_i64()?,ident:g("ident")?,wallet:g("wallet")?,condition:g("condition")?,token:g("token")?,tx:g("tx")?,price:g("price")?,size:g("size")?,ts_ms:v["ts_ms"].as_i64()?,seen_ms:v["seen_ms"].as_i64()?,ingest_ms:v["ingest_ms"].as_i64()?,side:g("side")?})
}
const FASTEST_SETTLE_MS: i64 = 15_000;
#[derive(Clone)]
struct FastestRow { seen_ms: i64, priority: u8, origin: String, obs_id: i64, price: String, size: String }

fn fastest_rows_add(db: &Connection, is_direct: bool, a: &Attempt, p_target: i64, s_target: i64, out: &mut Vec<FastestRow>) -> Result<(), String> {
    let mut st=db.prepare("SELECT id,source,stamp,json_extract(body,'$.price'),json_extract(body,'$.size'),json_extract(body,'$.ts_ms') FROM observations WHERE channel='rows' AND source IN ('wallet','chain') AND json_extract(body,'$.tx')=? AND lower(json_extract(body,'$.wallet'))=? AND lower(json_extract(body,'$.condition'))=? AND json_extract(body,'$.token')=? AND json_extract(body,'$.side')=?").map_err(|e|e.to_string())?;
    let it=st.query_map(params![a.tx,a.wallet,a.condition,a.token,a.side],|r|Ok((r.get::<_,i64>(0)?,r.get::<_,String>(1)?,r.get::<_,i64>(2)?,r.get::<_,String>(3)?,r.get::<_,String>(4)?,r.get::<_,i64>(5)?))).map_err(|e|e.to_string())?;
    for row in it {
        let (id,source,seen,price,size,ts)=row.map_err(|e|e.to_string())?;
        if ts!=a.ts_ms {continue;}
        let (Some(p),Some(q))=(parse_units(&price),parse_units(&size)) else {continue;};
        if (p+500)/1000!=p_target || (q+500)/1000!=s_target {continue;}
        let origin=if is_direct {"direct".to_string()} else {source};
        let priority=match origin.as_str(){"direct"=>0,"chain"=>1,_=>2};
        out.push(FastestRow{seen_ms:seen,priority,origin,obs_id:id,price,size});
    }
    Ok(())
}

fn fastest_candidate(v5: &Connection, direct: Option<&Connection>, a: &Attempt, now: i64) -> Result<Option<FastestRow>, String> {
    let p=(parse_units(&a.price).ok_or("invalid_source")?+500)/1000;
    let s=(parse_units(&a.size).ok_or("invalid_source")?+500)/1000;
    let mut rows=Vec::new();
    fastest_rows_add(v5,false,a,p,s,&mut rows)?;
    if let Some(d)=direct { fastest_rows_add(d,true,a,p,s,&mut rows)?; }
    rows.retain(|r|r.seen_ms<=now);
    rows.sort_by(|x,y|(x.seen_ms,x.priority,x.origin.as_str(),x.obs_id).cmp(&(y.seen_ms,y.priority,y.origin.as_str(),y.obs_id)));
    Ok(rows.into_iter().next())
}
fn queue_attempt(conn:&Connection,a:&Attempt)->Result<bool,String> {
    let wait=if a.pool=="fastest" {FASTEST_SETTLE_MS} else {5_000};
    if now_ms() < a.ts_ms + wait {
        conn.execute("INSERT INTO gate_queue(pool,ident,attempt,due_ms,queued_ms) VALUES(?,?,?,?,?) ON CONFLICT(pool,ident) DO NOTHING",
            params![a.pool,a.ident,attempt_to_json(a).to_string(),a.ts_ms+wait,now_ms()]).map_err(|e|e.to_string())?;
        return Ok(true);
    }
    Ok(false)
}
// A signal token is not always in V5's currently active frame or pending set.
// Register it here for a short window so v6_ws subscribes before its 15s
// fastest evaluation and before REST-only fallback is chosen.
const WS_WATCH_MS: i64 = 120_000;
fn watch_signal(conn: &Connection, token: &str, condition: &str, source: &str, now: i64) -> Result<(), String> {
    if token.is_empty() || condition.is_empty() { return Ok(()); }
    conn.execute("INSERT INTO ws_watch(token,condition,first_ms,until_ms,source) VALUES(?,?,?,?,?) ON CONFLICT(token) DO UPDATE SET until_ms=MAX(until_ms,excluded.until_ms)",
        params![token,condition,now,now+WS_WATCH_MS,source]).map_err(|e|e.to_string())?;
    Ok(())
}
impl Attempt {
    fn record(&self, conn: &Connection, status: &str, reason: Option<&str>, mut extra: Value) -> Result<(), String> {
        if let Some(o) = extra.as_object_mut() {
            o.insert("status".into(), json!(status));
            o.insert("reason".into(), json!(reason));
        }
        let body = json!({
            "version": DRAFT_VERSION, "pool": self.pool, "source": self.source, "obs_id": self.obs_id,
            "ident": self.ident, "wallet": self.wallet, "condition": self.condition, "token": self.token,
            "tx": self.tx, "source_price": self.price, "source_size": self.size,
            "ts_ms": self.ts_ms, "seen_ms": self.seen_ms, "ingest_ms": self.ingest_ms,
            "stake_usd": usd(stake_for(&self.pool)), "stake_u": stake_for(&self.pool),
            "capital_usd": usd(capital_for(&self.pool)), "capital_u": capital_for(&self.pool),
            "extra": extra
        });
        // Flatten extra into top-level JSON for straightforward SQL/read only summaries.
        let mut body = body;
        if let Some(obj)=extra.as_object() { if let Some(root)=body.as_object_mut() { for (k,v) in obj { root.insert(k.clone(), v.clone()); } } }
        conn.execute("INSERT INTO orders(pool,ident,status,ts_ms,seen_ms,body) VALUES(?,?,?,?,?,?)
            ON CONFLICT(pool,ident) DO UPDATE SET status=excluded.status,body=excluded.body",
            params![self.pool,self.ident,status,self.ts_ms,self.seen_ms,body.to_string()]).map_err(|e| e.to_string())?;
        Ok(())
    }
}

pub(crate) fn get_market(client: &Client, condition: &str, closed: bool) -> Result<Value, String> {
    let url = "https://gamma-api.polymarket.com/markets";
    let resp = client.get(url)
        .query(&[("condition_ids", condition), ("limit", "5"), ("closed", if closed {"true"} else {"false"}), ("include_tag","true")])
        .send().map_err(|e| e.to_string())?.error_for_status().map_err(|e| e.to_string())?;
    let bytes = resp.bytes().map_err(|e| e.to_string())?;
    let v: Value = serde_json::from_slice(&bytes).map_err(|e| e.to_string())?;
    let a = v.as_array().ok_or("invalid_market_response")?;
    let matches: Vec<&Value> = a.iter().filter(|m| m["conditionId"].as_str().map(|s| s.eq_ignore_ascii_case(condition)).unwrap_or(false)).collect();
    if matches.len() != 1 { return Err(if matches.is_empty() {"no_market".into()} else {"ambiguous_market".into()}); }
    Ok(matches[0].clone())
}

#[derive(Debug)]
pub(crate) struct Quote {
    pub(crate) book: Value, pub(crate) request_ms: i64, pub(crate) received_ms: i64, pub(crate) exchange_ms: i64,
    pub(crate) source: &'static str, pub(crate) ws_epoch: Option<String>, pub(crate) ws_seq: Option<i64>,
    ws_fallback_reason: Option<String>,
}

fn ws_fresh_window_ms(a: &Attempt) -> i64 {
    if a.pool == "fastest" { FASTEST_SETTLE_MS + 5_000 } else { 5_000 }
}

pub(crate) fn quote_from_ws(conn: &Connection, token: &str, condition: &str, now: i64, min_recv: i64, max_age: i64) -> Result<Quote, String> {
    // Reading only a fresh, sequence-validated book. Never fall back to stale cache.
    let (body, epoch, seq, recv): (String, String, i64, i64) = conn.query_row(
        "SELECT body,epoch,seq,updated_ms FROM books WHERE token=? AND condition=? AND valid=1",
        params![token,condition], |r| Ok((r.get(0)?,r.get(1)?,r.get(2)?,r.get(3)?)))
        .map_err(|_| "ws_missing".to_string())?;
    if epoch.is_empty() || seq <= 0 { return Err("ws_missing".into()); }
    if recv > now || now-recv > max_age { return Err("ws_stale".into()); }
    if recv < min_recv { return Err("ws_pre_delay".into()); }
    let b: Value=serde_json::from_str(&body).map_err(|_| "ws_invalid".to_string())?;
    if b["asset_id"].as_str()!=Some(token) || b["market"].as_str().unwrap_or("") != condition { return Err("ws_identity".into()); }
    let exch=b["timestamp"].as_str().and_then(|x| x.parse::<i64>().ok()).or_else(|| b["timestamp"].as_i64()).ok_or("ws_invalid")?;
    if exch<=0 || exch>recv { return Err("ws_invalid".into()); }
    Ok(Quote{book:b,request_ms:recv,received_ms:recv,exchange_ms:exch,source:"ws",ws_epoch:Some(epoch),ws_seq:Some(seq),ws_fallback_reason:None})
}

pub(crate) fn get_book_rest(client: &Client, token: &str, condition: &str) -> Result<Quote, String> {
    let req = now_ms();
    let resp = client.get("https://clob.polymarket.com/book")
        .query(&[("token_id", token)])
        .send().map_err(|e| e.to_string())?.error_for_status().map_err(|e| e.to_string())?;
    let recv = now_ms();
    let bytes = resp.bytes().map_err(|e| e.to_string())?;
    let b: Value = serde_json::from_slice(&bytes).map_err(|e| e.to_string())?;
    if b["asset_id"].as_str() != Some(token) || !b["market"].as_str().unwrap_or("").eq_ignore_ascii_case(condition) {
        return Err("book_identity".into());
    }
    let exch = b["timestamp"].as_str().and_then(|s| s.parse::<i64>().ok()).or_else(|| b["timestamp"].as_i64()).ok_or("invalid_book_timestamp")?;
    if exch <= 0 || exch > recv { return Err("invalid_book_timestamp".into()); }
    if b["asks"].as_array().is_none() || b["bids"].as_array().is_none() { return Err("invalid_book".into()); }
    Ok(Quote { book: b, request_ms: req, received_ms: recv, exchange_ms: exch, source: "rest", ws_epoch: None, ws_seq: None, ws_fallback_reason: None })
}

fn get_book(ws: Option<&Connection>, client: &Client, token: &str, condition: &str, min_ws_received: i64, max_ws_age: i64, min_size_hint: Option<i64>) -> Result<Quote, String> {
    // WS first: a fresh, sequence-validated book from the subscription feed is
    // the quote. The REST /book round-trip (median ~250ms) is no longer on the
    // warm path; min order size comes from the Gamma market metadata fetched
    // for the same attempt (orderMinSize, same value as book.min_order_size).
    // If that metadata is absent we still ask REST for the limit, as before.
    let mut ws_fallback_reason: Option<String> = None;
    if let Some(w)=ws {
        match quote_from_ws(w,token,condition,now_ms(),min_ws_received,max_ws_age) {
          Ok(mut q) => {
            if let Some(m)=min_size_hint { q.book["min_order_size"]=json!(fmt_fixed(m,6)); return Ok(q); }
            if let Ok(r)=get_book_rest(client,token,condition) { if let Some(v)=r.book.get("min_order_size") { q.book["min_order_size"]=v.clone(); } }
            return Ok(q);
          }
          Err(e) => ws_fallback_reason=Some(e),
        }
    }
    match get_book_rest(client,token,condition) { Ok(mut q) => { q.ws_fallback_reason=ws_fallback_reason; Ok(q) }, Err(_) => Err(ws_fallback_reason.unwrap_or_else(|| "book_fetch_error".into())) }
}

fn best_bid(book: &Value) -> Option<i64> {
    book["bids"].as_array()?.iter().filter_map(|x| units_from(&x["price"])).filter(|p| *p > 0 && *p < D).max()
}

fn mark_pending(conn: &Connection, client: &Client, ws: Option<&Connection>) -> Result<usize, String> {
    // Diagnostic mark-to-market only; never changes the realized P&L ledger.
    let pending: Vec<(i64,String)> = conn.prepare("SELECT id,body FROM orders WHERE status='pending' ORDER BY id")
        .map_err(|e|e.to_string())?.query_map([], |r| Ok((r.get(0)?,r.get(1)?))).map_err(|e|e.to_string())?.filter_map(Result::ok).collect();
    let mut updated=0;
    for (id, body) in pending {
        let mut v: Value = match serde_json::from_str(&body) { Ok(x)=>x, Err(_)=>continue };
        let token=v["token"].as_str().unwrap_or(""); let condition=v["condition"].as_str().unwrap_or("");
        let Ok(q)=get_book(ws,client,token,condition,0,5_000,None) else { continue };
        let age=now_ms()-q.received_ms;
        if !(0..=5000).contains(&(q.received_ms-q.exchange_ms)) || age>5000 { continue; }
        let Some(bid)=best_bid(&q.book) else { continue };
        let shares=v["shares_u"].as_i64().unwrap_or(0);
        if shares<=0 { continue; }
        let value=(shares as i128)*(bid as i128)/D as i128;
        let cost=v["cost_u"].as_i64().unwrap_or(0);
        let unreal=(value as i64)-cost;
        if let Some(o)=v.as_object_mut() {
            o.insert("mark_ms".into(),json!(q.received_ms));
            o.insert("mark_bid_u".into(),json!(bid)); o.insert("mark_value_u".into(),json!(value as i64));
            o.insert("unrealized_u".into(),json!(unreal));
            o.insert("mark_bid".into(),json!(fmt_fixed(bid,6)));
            o.insert("mark_value_usd".into(),json!(usd(value as i64)));
            o.insert("unrealized_usd".into(),json!(usd(unreal)));
        }
        conn.execute("UPDATE orders SET body=? WHERE id=? AND status='pending'",params![v.to_string(),id]).map_err(|e|e.to_string())?;
        updated+=1;
    }
    Ok(updated)
}

fn budget_or_reason(conn: &Connection, pool: &str, wallet: &str, segment: &str, now: i64) -> Option<&'static str> {
    let pool_stake=stake_for(pool); let pool_capital=capital_for(pool); let pool_max_exposure=max_exposure_for(pool);
    let exposure: i64 = conn.query_row("SELECT COALESCE(SUM(CAST(json_extract(body,'$.cost_u') AS INTEGER)),0) FROM orders WHERE pool=? AND status='pending'", [pool], |r| r.get(0)).unwrap_or(i64::MAX/100);
    let realized: i64 = conn.query_row("SELECT COALESCE(SUM(CAST(json_extract(body,'$.net_u') AS INTEGER)),0) FROM orders WHERE pool=? AND status IN ('won','lost')", [pool], |r| r.get(0)).unwrap_or(0);
    if exposure > i64::MAX/200 { return Some("ledger_error"); }
    let cash = pool_capital + realized - exposure;
    if exposure + pool_stake > pool_max_exposure || cash < pool_stake { return Some("budget"); }
    let pw: i64 = conn.query_row("SELECT COUNT(*) FROM orders WHERE pool=? AND status='pending' AND json_extract(body,'$.wallet')=?", params![pool,wallet], |r| r.get(0)).unwrap_or(0);
    if pw >= 3 { return Some("wallet_limit"); }
    let ps: i64 = conn.query_row("SELECT COUNT(*) FROM orders WHERE pool=? AND status='pending' AND json_extract(body,'$.segment')=?", params![pool,segment], |r| r.get(0)).unwrap_or(0);
    if ps >= 9 { return Some("sport_limit"); }
    let today = now / 86_400_000;
    let daily_loss: i64 = conn.query_row("SELECT COALESCE(SUM(CAST(json_extract(body,'$.net_u') AS INTEGER)),0) FROM orders WHERE pool=? AND status IN ('won','lost') AND json_extract(body,'$.resolved_ms')/86400000=?", params![pool,today], |r| r.get(0)).unwrap_or(0);
    if daily_loss <= -pool_stake * 9 / 5 { return Some("day_stop"); }
    let mut eq = pool_capital; let mut peak = pool_capital;
    if let Ok(mut st) = conn.prepare("SELECT CAST(json_extract(body,'$.net_u') AS INTEGER) FROM orders WHERE pool=? AND status IN ('won','lost') ORDER BY json_extract(body,'$.resolved_ms'),id") {
        if let Ok(rows) = st.query_map([pool], |r| r.get::<_, i64>(0)) {
            for net in rows.flatten() { eq += net; peak = peak.max(eq); }
        }
    }
    if eq * 100 <= peak * 90 { return Some("drawdown_stop"); }
    None
}

fn event_already_filled(conn: &Connection, pool: &str, event_id: &str) -> bool {
    conn.query_row("SELECT 1 FROM orders WHERE pool=? AND json_extract(body,'$.event_id')=? AND status IN ('pending','won','lost') LIMIT 1", params![pool,event_id], |_| Ok(())).optional().ok().flatten().is_some()
}

fn revoke_ineligible_pending(conn: &Connection, v5: &Connection, direct: Option<&Connection>) -> Result<usize,String> {
    let mut st=conn.prepare("SELECT id,body FROM orders WHERE status='pending' ORDER BY id").map_err(|e|e.to_string())?;
    let rows:Vec<(i64,String)>=st.query_map([],|r|Ok((r.get(0)?,r.get(1)?))).map_err(|e|e.to_string())?.filter_map(Result::ok).collect();
    let mut n=0;
    for (id,body) in rows {
        let Ok(mut x)=serde_json::from_str::<Value>(&body) else {continue};
        let (Some(w),Some(c),Some(t))=(x["wallet"].as_str(),x["condition"].as_str(),x["token"].as_str()) else {continue};
        let ts=x["ts_ms"].as_i64().unwrap_or(-1); let cut=x["seen_ms"].as_i64().unwrap_or(-1);
        let Ok(batch)=batch_source_usd(v5,direct,w,c,t,ts,cut) else {continue};
        let amount=batch.usd; let cnt=batch.n;
        let pool=x["pool"].as_str().unwrap_or("");
        let bad_amount=amount<source_floor(pool);
        let bad_batch_price=batch.price().is_some_and(|p|p>=MAX_PRICE);
        let bad_price=x["source_price_u"].as_i64().is_some_and(|p|p>=MAX_PRICE)||x["price_vwap_u"].as_i64().is_some_and(|p|p>=MAX_PRICE);
        if !bad_amount&&!bad_price&&!bad_batch_price {continue;}
        if let Some(o)=x.as_object_mut() {
            let prior_cost=o.get("cost_u").cloned(); let prior_shares=o.get("shares_u").cloned();
            let prior_fee=o.get("fee_u").cloned(); let prior_vwap=o.get("vwap_u").cloned();
            o.insert("status".into(),json!("rejected"));
            o.insert("reason".into(),json!(if bad_amount{"source_usd_below_min"}else{"common_price_or_size"}));
            o.insert("review_reason".into(),json!(if bad_amount{"source_usd_below_min"}else{"common_price_or_size"}));
            o.insert("review_ms".into(),json!(now_ms())); o.insert("review_before_status".into(),json!("pending"));
            o.insert("review_prior_cost_u".into(),prior_cost.unwrap_or(Value::Null)); o.insert("review_prior_shares_u".into(),prior_shares.unwrap_or(Value::Null));
            o.insert("review_prior_fee_u".into(),prior_fee.unwrap_or(Value::Null)); o.insert("review_prior_vwap_u".into(),prior_vwap.unwrap_or(Value::Null));
            if let Some(extra)=o.get_mut("extra").and_then(|e|e.as_object_mut()) {
                extra.insert("status".into(),json!("rejected")); extra.insert("reason".into(),json!(if bad_amount{"source_usd_below_min"}else{"common_price_or_size"}));
            }
            o.insert("source_usd".into(),json!(usd(amount))); o.insert("source_usd_u".into(),json!(amount)); o.insert("source_batch_n".into(),json!(cnt));
            o.insert("source_batch_shares_u".into(),json!(batch.shares)); o.insert("source_anchor_ms".into(),json!(batch.anchor));
            if let Some(p)=batch.price() { o.insert("source_batch_price_u".into(),json!(p)); o.insert("source_batch_price".into(),json!(fmt_fixed(p,9))); }
            o.insert("cost_usd".into(),Value::Null); o.insert("cost_u".into(),Value::Null);
            o.insert("shares_u".into(),Value::Null); o.insert("fee_u".into(),Value::Null);
        }
        conn.execute("UPDATE orders SET status='rejected',body=? WHERE id=? AND status='pending'",params![x.to_string(),id]).map_err(|e|e.to_string())?;
        n+=1;
    }
    Ok(n)
}

#[derive(Clone,Debug)]
struct SourceBatch { usd: i64, shares: i64, n: i64, anchor: i64 }
impl SourceBatch { fn price(&self) -> Option<i64> { if self.shares>0 {Some((self.usd as i128*D as i128/self.shares as i128) as i64)} else {None} } }

fn batch_source_usd(v5: &Connection, direct: Option<&Connection>, wallet: &str, condition: &str, token: &str, ts_ms: i64, seen_ms: i64) -> Result<SourceBatch, String> {
    // V4 common gate: initial BUY batch for this wallet/token, anchored at the
    // earliest source trade, five seconds wide. Use whole-batch USD value and
    // quantity to compute the source weighted average price. Source views
    // overlap: use unique chain (tx,idx) fills when they exist, else one wallet
    // row per tx. Only rows already visible at the decision time are counted.
    let mut dbs: Vec<&Connection> = vec![v5];
    if let Some(d) = direct { dbs.push(d); }
    let mut rows: Vec<(String,i64,String,String,String,Option<i64>)> = Vec::new();
    for db in dbs {
        let mut st = db.prepare("SELECT source,CAST(json_extract(body,'$.ts_ms') AS INTEGER),json_extract(body,'$.price'),json_extract(body,'$.size'),lower(json_extract(body,'$.tx')),json_extract(body,'$.idx') FROM observations WHERE channel='rows' AND source IN ('wallet','chain') AND lower(json_extract(body,'$.wallet'))=? AND lower(json_extract(body,'$.condition'))=? AND json_extract(body,'$.token')=? AND json_extract(body,'$.side')='BUY' AND stamp<=?").map_err(|e|e.to_string())?;
        let it=st.query_map(params![wallet,condition,token,seen_ms],|r|Ok((r.get::<_,String>(0)?,r.get::<_,i64>(1)?,r.get::<_,String>(2)?,r.get::<_,String>(3)?,r.get::<_,String>(4)?,r.get::<_,Option<i64>>(5)?))).map_err(|e|e.to_string())?;
        for row in it { let (s,t,p,z,x,i)=row.map_err(|e|e.to_string())?; if !x.is_empty() { rows.push((s,t,p,z,x,i)); } }
    }
    let anchor=rows.iter().filter(|r|r.1>=ts_ms-5000 && r.1<=ts_ms).map(|r|r.1).min().unwrap_or(ts_ms);
    let mut chain: HashMap<(String,Option<i64>), (i128,i128)>=HashMap::new(); let mut chain_tx:HashSet<String>=HashSet::new();
    let mut wallet:HashMap<String,(i128,i128)>=HashMap::new();
    for (source,px,sz,tx,idx) in rows.iter().filter(|r|r.1>=anchor && r.1<=anchor+5000).map(|r|(&r.0,&r.2,&r.3,&r.4,r.5)) {
        let p=parse_units(px).ok_or("invalid_source_batch")?; let q=parse_units(sz).ok_or("invalid_source_batch")?;
        if p<=0 || q<=0 {return Err("invalid_source_batch".into());}
        let cost=(p as i128)*(q as i128)/D as i128;
        if source=="chain" {chain_tx.insert(tx.clone());let slot=chain.entry((tx.clone(),idx)).or_insert((0,0));if cost>slot.0{*slot=(cost,q as i128);}}
        else {let slot=wallet.entry(tx.clone()).or_insert((0,0));if cost>slot.0{*slot=(cost,q as i128);}}
    }
    let indexed_tx:HashSet<String>=chain.keys().filter(|(_,idx)|idx.is_some()).map(|(tx,_)|tx.clone()).collect();
    let mut total=0i128; let mut shares=0i128; let mut count=0i64;
    for ((tx,idx),(a,q)) in &chain {if chain_tx.contains(tx)&&(idx.is_some()||!indexed_tx.contains(tx)){total+=*a;shares+=*q;count+=1;}}
    for (tx,(a,q)) in &wallet {if !chain_tx.contains(tx){total+=*a;shares+=*q;count+=1;}}
    if total>i64::MAX as i128 || shares>i64::MAX as i128{return Err("source_batch_overflow".into());}
    Ok(SourceBatch { usd:total as i64, shares:shares as i64, n:count, anchor })
}

fn attempt(conn: &Connection, client: &Client, ws: Option<&Connection>, v5: &Connection, direct: Option<&Connection>, a: &Attempt, enrolled: i64) -> Result<(), String> {
    if a.ts_ms <= enrolled { return Ok(()); }
    if a.side != "BUY" { return Ok(()); }
    // Any prior row for this exact signal is final (including interrupted).
    // Never quote a second time after an ambiguous crash or network timeout.
    let exists: bool = conn.query_row("SELECT 1 FROM orders WHERE pool=? AND ident=?", params![a.pool,a.ident], |_| Ok(())).optional().ok().flatten().is_some();
    if exists { return Ok(()); }
    // fastest waits 15s for all three source views, then plays only the row
    // (direct < chain < wallet on equal millisecond) that actually saw the
    // same fill first. Never choose a row whose seen_ms is later than now.
    let mut chosen=a.clone();
    let mut fastest_extra=json!({});
    if a.pool=="fastest" {
        match fastest_candidate(v5,direct,a,now_ms()) {
            Ok(Some(c)) => {
                fastest_extra=json!({"fastest_origin":c.origin,"fastest_seen_ms":c.seen_ms,"fastest_obs_id":c.obs_id,
                    "fastest_original_source":a.source,"fastest_original_seen_ms":a.seen_ms,"fastest_original_obs_id":a.obs_id,
                    "fastest_window_ms":FASTEST_SETTLE_MS});
                chosen.source=c.origin.clone(); chosen.obs_id=c.obs_id; chosen.seen_ms=c.seen_ms;
                chosen.price=c.price; chosen.size=c.size;
            }
            Ok(None) => { a.record(conn,"rejected",Some("fastest_source_missing"),json!({"reason":"fastest_source_missing","fastest_window_ms":FASTEST_SETTLE_MS}))?; return Ok(()); }
            Err(e) => { a.record(conn,"rejected",Some("fastest_source_error"),json!({"reason":"fastest_source_error","detail":e}))?; return Ok(()); }
        }
    }
    let a=&chosen;
    // A V4 source batch is one order, at its weighted average price. Rows from
    // the same batch can become due independently; the first one that gets a
    // claimed order decides it, and then all siblings are skipped (not quoted).
    if let Ok(b)=batch_source_usd(v5,direct,&a.wallet,&a.condition,&a.token,a.ts_ms,now_ms()) {
        let dup: bool=conn.query_row("SELECT EXISTS(SELECT 1 FROM orders WHERE pool=? AND json_extract(body,'$.wallet')=? AND json_extract(body,'$.token')=? AND json_extract(body,'$.ts_ms') BETWEEN ? AND ? AND status IN ('processing','pending','rejected','won','lost'))",params![a.pool,a.wallet,a.token,b.anchor,b.anchor+5000],|r|r.get(0)).unwrap_or(false);
        if dup { return Ok(()); }
    }
    // Claim before any network request. A crash can never lead to a second quote.
    let mut processing_extra=json!({"started_ms": now_ms()});
    if let (Some(dst),Some(src))=(processing_extra.as_object_mut(),fastest_extra.as_object()) { for (k,v) in src { dst.insert(k.clone(),v.clone()); } }
    a.record(conn, "processing", None, processing_extra)?;
    let source = parse_units(&a.price).ok_or("invalid_source")?;
    let qty_source = parse_units(&a.size).ok_or("invalid_source")?;
    if source <= 0 || source >= D || qty_source <= 0 { return Err("invalid_source".into()); }
    let single_usd = (source as i128 * qty_source as i128 / D as i128) as i64;

    let mut base = json!({"source_single_usd": usd(single_usd), "source_single_usd_u": single_usd});
    if let Some(o)=base.as_object_mut() { o.insert("source_price_u".into(), json!(source)); o.insert("source_size_u".into(), json!(qty_source)); }
    if let (Some(dst),Some(src))=(base.as_object_mut(),fastest_extra.as_object()) { for (k,v) in src { dst.insert(k.clone(),v.clone()); } }

    macro_rules! reject {
        ($conn:expr,$reason:expr,$extra:expr) => {{
            let mut x = base.clone();
            if let (Some(dst),Some(src)) = (x.as_object_mut(), $extra.as_object()) { for (k,v) in src { dst.insert(k.clone(),v.clone()); } }
            a.record($conn, "rejected", Some($reason), x)?;
            return Ok(());
        }};
    }

    let now = now_ms();
    let batch = match batch_source_usd(v5,direct,&a.wallet,&a.condition,&a.token,a.ts_ms,now_ms()) {
        Ok(x)=>x, Err(e)=>reject!(conn,"source_gate_error",json!({"detail":e})),
    };
    let source_usd=batch.usd; let source_batch_n=batch.n;
    let source_batch_price=batch.price();
    if let Some(o)=base.as_object_mut() {
        o.insert("source_usd".into(),json!(usd(source_usd))); o.insert("source_usd_u".into(),json!(source_usd)); o.insert("source_batch_n".into(),json!(source_batch_n));
        o.insert("source_batch_shares_u".into(),json!(batch.shares)); o.insert("source_anchor_ms".into(),json!(batch.anchor));
        if let Some(p)=source_batch_price { o.insert("source_batch_price_u".into(),json!(p)); o.insert("source_batch_price".into(),json!(fmt_fixed(p,9))); }
        else if source_usd>0 { o.insert("source_batch_price_u".into(),Value::Null); }
    }
    let min_source=source_floor(&a.pool);
    if let Some(reason)=source_floor_reason(&a.pool,source_usd) { reject!(conn,reason,json!({"minimum_u":min_source,"source_floor_u":min_source})); }
    let Some(source)=source_batch_price else { reject!(conn,"source_gate_error",json!({"detail":"source_batch_price_missing"})); };
    if source >= MAX_PRICE { reject!(conn,"common_price_or_size",json!({"boundary_u":MAX_PRICE,"gate_detail":"source_price_at_or_above_boundary"})); }
    if a.ts_ms > a.seen_ms || a.seen_ms > now || now - a.seen_ms > MAX_AGE_MS + 5_000 { reject!(conn, "clock_error", json!({})); }
    if now - a.ts_ms > MAX_AGE_MS { reject!(conn, "stale_signal", json!({"age_ms": now-a.ts_ms})); }
    let due = a.seen_ms + DELAY_MS;
    if now < due { thread::sleep(Duration::from_millis((due - now) as u64)); }
    if now_ms() - a.ts_ms > MAX_AGE_MS { reject!(conn, "stale_signal", json!({"age_ms": now_ms()-a.ts_ms})); }

    let meta_start = now_ms();
    let market = match get_market(client, &a.condition, false) {
        Ok(m) => m,
        Err(e) => reject!(conn, if e == "no_market" { "no_open_market" } else if e == "ambiguous_market" { "market_identity" } else { "market_fetch_error" }, json!({"detail": e})),
    };
    let meta_ms = now_ms();
    let info = match parse_market(&market, &a.condition, &a.token, meta_ms, false) {
        Ok(i) => i,
        Err(reason) => {
            let mut d=json!({"meta_ms":meta_ms, "meta_request_ms":meta_start});
            if reason=="unsupported_or_inactive" { if let Some(o)=d.as_object_mut(){ o.insert("gate_detail".into(),json!(unsupported_detail(&market))); } }
            reject!(conn, reason, d)
        },
    };
    let event_id = info.event_id.clone();
    let meta_extra = json!({"event_id":event_id,"event_slug":info.event_slug,"segment":info.segment,
        "outcome":info.outcome,"start_ms":info.start_ms,"fee_rate": price_str(info.fee),"fee_rate_u":info.fee,
        "meta_ms":meta_ms,"meta_request_ms":meta_start});
    let mut meta_extra = meta_extra;
    if let Some(o)=meta_extra.as_object_mut() { if let Some(b)=base.as_object() { for (k,v) in b { if k.starts_with("source_")||k.starts_with("fastest_") {o.insert(k.clone(),v.clone());} } } }
    if event_already_filled(conn, &a.pool, &event_id) { reject!(conn, "duplicate_event", meta_extra); }
    if let Some(reason) = budget_or_reason(conn, &a.pool, &a.wallet, &info.segment, now_ms()) { reject!(conn, reason, meta_extra); }
    if let Some(reason) = budget_or_reason(conn, &a.pool, &a.wallet, &info.segment, meta_ms) { reject!(conn, reason, meta_extra); }
    let quote = match get_book(ws,client, &a.token, &a.condition, a.seen_ms+DELAY_MS, ws_fresh_window_ms(a), info.min_order_size) {
        Ok(q) => q,
        Err(e) => reject!(conn, if e.starts_with("invalid") || e=="book_identity" { "invalid_book" } else { "book_fetch_error" }, json!({"detail":e,"meta_ms":meta_ms,"meta_request_ms":meta_start})),
    };
    let mut extra = meta_extra.clone();
    if let Some(o)=extra.as_object_mut() {
        o.insert("request_ms".into(),json!(quote.request_ms)); o.insert("received_ms".into(),json!(quote.received_ms));
        o.insert("exchange_ms".into(),json!(quote.exchange_ms)); o.insert("book_age_ms".into(),json!(quote.received_ms-quote.exchange_ms));
        if a.pool=="fastest" { o.insert("ws_window_ms".into(),json!(ws_fresh_window_ms(a))); }
        o.insert("quote_source".into(),json!(quote.source)); o.insert("ws_epoch".into(),json!(quote.ws_epoch)); o.insert("ws_seq".into(),json!(quote.ws_seq));
        if let Some(r)=&quote.ws_fallback_reason { o.insert("ws_fallback_reason".into(),json!(r)); }
    }
    if quote.request_ms < a.seen_ms + DELAY_MS { reject!(conn, "premature_request", extra); }
    if quote.exchange_ms < a.ts_ms { reject!(conn, "pre_signal_book", extra); }
    if quote.received_ms - quote.exchange_ms > 5000 { reject!(conn, "stale_exchange_book", extra); }
    if quote.received_ms >= info.start_ms { reject!(conn, "not_prematch", extra); }
    if quote.received_ms - a.ts_ms > MAX_AGE_MS { reject!(conn, "stale_signal", extra); }
    let min_size = match units_from(&quote.book["min_order_size"]) {
        Some(x) if x > 0 => x,
        _ => reject!(conn, "invalid_book", extra),
    };
    let fill = match compute_fill(&quote.book["asks"], source, info.fee, stake_for(&a.pool)) {
        Ok(f) => f,
        Err(reason) => reject!(conn, reason, extra),
    };
    if fill.vwap >= MAX_PRICE { if let Some(o)=extra.as_object_mut(){ o.insert("gate_detail".into(),json!("fill_vwap_at_or_above_boundary")); } reject!(conn, "common_price_or_size", extra); }
    if fill.shares < min_size { reject!(conn, "below_minimum", extra); }
    if let Some(o)=extra.as_object_mut() {
        o.insert("fill_ms".into(),json!(quote.received_ms));
        o.insert("shares_u".into(),json!(fill.shares)); o.insert("principal_u".into(),json!(fill.principal));
        o.insert("fee_u".into(),json!(fill.fee)); o.insert("cost_u".into(),json!(fill.cost));
        o.insert("vwap_u".into(),json!(fill.vwap)); o.insert("best_ask_u".into(),json!(fill.best_ask));
        o.insert("net_u".into(),json!(Value::Null)); o.insert("resolved_ms".into(),json!(Value::Null));
        o.insert("proceeds_u".into(),json!(Value::Null)); o.insert("payout".into(),json!(Value::Null));
        o.insert("shares".into(),json!(fmt_fixed(fill.shares,6))); o.insert("principal_usd".into(),json!(usd(fill.principal)));
        o.insert("fee_usd".into(),json!(usd(fill.fee))); o.insert("cost_usd".into(),json!(usd(fill.cost)));
        o.insert("price_vwap".into(),json!(fmt_fixed(fill.vwap,6))); o.insert("best_ask".into(),json!(fmt_fixed(fill.best_ask,6)));
        o.insert("depth_usd".into(),json!(usd(fill.cost)));
    }
    a.record(conn, "pending", None, extra)?;
    Ok(())
}

fn settle_pending(conn: &Connection, client: &Client) -> Result<usize, String> {
    let mut stmt=conn.prepare("SELECT id,body FROM orders WHERE status='pending' ORDER BY id").map_err(|e|e.to_string())?;
    let rows: Vec<(i64,String)> = stmt.query_map([], |r| Ok((r.get(0)?,r.get(1)?))).map_err(|e|e.to_string())?.filter_map(Result::ok).collect();
    let mut by_condition: std::collections::HashMap<String, Vec<(i64,Value)>> = std::collections::HashMap::new();
    for (id,body_s) in rows {
        if let Ok(v)=serde_json::from_str::<Value>(&body_s) {
            if let Some(c)=v["condition"].as_str() { by_condition.entry(c.to_string()).or_default().push((id,v)); }
        }
    }
    let mut count=0usize;
    for (condition, items) in by_condition {
        if items.len()>20 { continue; }
        let market=match get_market(client,&condition,true){Ok(m)=>m,Err(_)=>continue};
        for (id,mut v) in items {
            let token=v["token"].as_str().unwrap_or("").to_string();
            let info=match parse_market(&market,&condition,&token,now_ms(),true){Ok(i)=>i,Err(_)=>continue};
            let event_ok = v["event_id"].as_str()==Some(info.event_id.as_str()) || v["event_slug"].as_str().is_some_and(|s| !s.is_empty() && s == info.event_slug);
            if !event_ok { continue; }
            let prices = match arr(&market["outcomePrices"]) { Some(p)=>p,None=>continue };
            if prices.len()!=2 || !prices.iter().all(|x| x.as_str()==Some("0")||x.as_str()==Some("1")) { continue; }
            if prices[0].as_str()==prices[1].as_str() { continue; }
            let mut statuses=Vec::new();
            for k in ["resolutionStatus","umaResolutionStatus"] { if let Some(s)=market[k].as_str(){ if !s.is_empty(){statuses.push(s.to_lowercase());} } }
            if statuses.is_empty() || statuses.iter().any(|s|s!="resolved") { continue; }
            let payout= if prices[info.token_idx].as_str()==Some("1") {1i64} else if prices[info.token_idx].as_str()==Some("0") {0i64} else {continue};
            let shares=v["shares_u"].as_i64().unwrap_or(0); let cost=v["cost_u"].as_i64().unwrap_or(0);
            if shares<=0 || cost<=0 { continue; }
            let proceeds=shares*payout; let net=proceeds-cost; let at=now_ms();
            v["status"]=json!(if payout==1 {"won"} else {"lost"}); v["resolved_ms"]=json!(at);
            v["payout"]=json!(payout.to_string()); v["proceeds_u"]=json!(proceeds); v["net_u"]=json!(net);
            v["proceeds_usd"]=json!(usd(proceeds)); v["net_usd"]=json!(usd(net));
            let tx=conn.execute("UPDATE orders SET status=?,body=? WHERE id=? AND status='pending'",params![v["status"].as_str().unwrap_or("lost"),v.to_string(),id]).map_err(|e|e.to_string())?;
            if tx==1 { let _=conn.execute("INSERT OR REPLACE INTO settlements(order_id,observed_ms,raw) VALUES(?,?,?)",params![id,at,market.to_string()]); count+=1; }
        }
    }
    Ok(count)
}

pub(crate) fn get_roster(path:&Path, now:i64) -> Result<(HashSet<String>, HashSet<String>, i64, String), String> {
    let raw=fs::read_to_string(path).map_err(|e|format!("roster_read:{}",e))?;
    let v:Value=serde_json::from_str(&raw).map_err(|e|format!("roster_json:{}",e))?;
    let updated=v["updated_ms"].as_i64().ok_or("roster_missing_updated")?;
    if !(0..=ROSTER_MAX_AGE).contains(&(now-updated)) { return Err("roster_stale".into()); }
    if v["stale"].as_bool()==Some(true) { return Err("roster_stale".into()); }
    let mut wallets=HashSet::new(); let mut models=HashSet::new(); let mut cohort=String::new();
    for key in ["control","model"] {
        if let Some(m)=v[key].as_object() { for w in m.keys() { let w=w.to_lowercase(); if w.starts_with("0x") && w.len()==42 { if key=="model" { models.insert(w.clone()); } if wallets.insert(w.clone()) { if !cohort.is_empty(){cohort.push(',');} cohort.push_str(&format!("{}:{}",key,w)); } } } }
    }
    if wallets.is_empty() { return Err("roster_empty".into()); }
    Ok((wallets,models,updated,cohort))
}

fn pct(values: &mut Vec<i64>, p:f64) -> Option<i64> {
    if values.is_empty(){return None;} values.sort(); let n=values.len();
    let i=((n as f64)*p).ceil().max(1.0) as usize; Some(values[i.min(n)-1])
}
fn lat_stats(mut v:Vec<i64>)->Value { let (p50,p95)=(pct(&mut v,0.50),pct(&mut v,0.95)); json!({"n":v.len(),"p50_ms":p50,"p95_ms":p95,"max_ms":v.last().copied()}) }

fn state_json(conn:&Connection, enrolled:i64,last_obs:i64, roster_err:Option<&str>, root:&Path)->Result<Value,String> {
    let now=now_ms();
    let mut pools=Vec::new();
    for pool in ["api","chain","fastest","direct","chain_low","chain_big","model"] {
        let mut counts=std::collections::HashMap::new();
        let mut stmt=conn.prepare("SELECT status,COUNT(*) FROM orders WHERE pool=? GROUP BY status").map_err(|e|e.to_string())?;
        let rows=stmt.query_map([pool],|r|Ok((r.get::<_,String>(0)?,r.get::<_,i64>(1)?))).map_err(|e|e.to_string())?;
        for r in rows.flatten(){counts.insert(r.0,r.1);}
        let exposure:i64=conn.query_row("SELECT COALESCE(SUM(CAST(json_extract(body,'$.cost_u') AS INTEGER)),0) FROM orders WHERE pool=? AND status='pending'",[pool],|r|r.get(0)).unwrap_or(0);
        let realized:i64=conn.query_row("SELECT COALESCE(SUM(CAST(json_extract(body,'$.net_u') AS INTEGER)),0) FROM orders WHERE pool=? AND status IN ('won','lost')",[pool],|r|r.get(0)).unwrap_or(0);
        let mut reasons:serde_json::Map<String,Value>=serde_json::Map::new();
        if let Ok(mut s)=conn.prepare("SELECT json_extract(body,'$.reason'),COUNT(*) FROM orders WHERE pool=? AND status='rejected' GROUP BY 1") {
            if let Ok(rs)=s.query_map([pool],|r|Ok((r.get::<_,String>(0)?,r.get::<_,i64>(1)?))) { for r in rs.flatten(){reasons.insert(r.0,json!(r.1));} }
        }
        let mut latencies=Vec::new(); let mut report_lat=Vec::new();
        if let Ok(mut s)=conn.prepare("SELECT json_extract(body,'$.ts_ms'),json_extract(body,'$.fill_ms'),json_extract(body,'$.seen_ms') FROM orders WHERE pool=? AND status IN ('pending','won','lost')") {
            if let Ok(rs)=s.query_map([pool],|r|Ok((r.get::<_,Option<i64>>(0)?,r.get::<_,Option<i64>>(1)?,r.get::<_,Option<i64>>(2)?))) {
                for (t,f,se) in rs.flatten(){ if let (Some(t),Some(f))=(t,f){latencies.push(f-t);} if let (Some(t),Some(se))=(t,se){report_lat.push(se-t);} }
            }
        }
        let pending_count=*counts.get("pending").unwrap_or(&0);
        let fresh_cutoff=now-120_000;
        let valued:i64=conn.query_row("SELECT COUNT(*) FROM orders WHERE pool=? AND status='pending' AND json_extract(body,'$.mark_ms')>?",params![pool,fresh_cutoff],|r|r.get(0)).unwrap_or(0);
        let unrealized:i64=conn.query_row("SELECT COALESCE(SUM(CAST(json_extract(body,'$.unrealized_u') AS INTEGER)),0) FROM orders WHERE pool=? AND status='pending' AND json_extract(body,'$.mark_ms')>?",params![pool,fresh_cutoff],|r|r.get(0)).unwrap_or(0);
        let mark_updated:i64=conn.query_row("SELECT COALESCE(MAX(json_extract(body,'$.mark_ms')),0) FROM orders WHERE pool=? AND status='pending'",[pool],|r|r.get(0)).unwrap_or(0);
        let marks=json!({"pending":pending_count,"valued":valued,"unrealized_usd":usd(unrealized),"updated_ms":if mark_updated>0 {Some(mark_updated)} else {None}});
        let mut quotes=serde_json::Map::new();
        if let Ok(mut s)=conn.prepare("SELECT COALESCE(json_extract(body,'$.quote_source'),'none'),COUNT(*) FROM orders WHERE pool=? AND status IN ('pending','won','lost') GROUP BY 1") {
            if let Ok(rs)=s.query_map([pool],|r|Ok((r.get::<_,String>(0)?,r.get::<_,i64>(1)?))) { for r in rs.flatten(){quotes.insert(r.0,json!(r.1));} }
        }
        let mut ws_fallbacks=serde_json::Map::new();
        if let Ok(mut s)=conn.prepare("SELECT json_extract(body,'$.ws_fallback_reason'),COUNT(*) FROM orders WHERE pool=? AND status IN ('pending','won','lost') AND json_extract(body,'$.ws_fallback_reason') IS NOT NULL GROUP BY 1") {
            if let Ok(rs)=s.query_map([pool],|r|Ok((r.get::<_,String>(0)?,r.get::<_,i64>(1)?))) { for r in rs.flatten(){ws_fallbacks.insert(r.0,json!(r.1));} }
        }
        pools.push(json!({"name":pool,"statuses":counts,"exposure_usd":usd(exposure),"cash_usd":usd(capital_for(pool)+realized-exposure),"realized_net_usd":usd(realized),"reject_reasons":reasons,"decision_latency":lat_stats(latencies),"report_age":lat_stats(report_lat),"marks":marks,"quote_source":quotes,"ws_fallback_reasons":ws_fallbacks,"source_floor_usd":usd(source_floor(pool)),"stake_usd":usd(stake_for(pool)),"capital_usd":usd(capital_for(pool)),"experiment":pool=="chain_low"||pool=="chain_big","model_arm":pool=="model"}));
    }
    // Top-level overview so the dashboard answers the first questions without
    // reading five pool cards: total attempts, accepted orders, wins/losses,
    // settlement P&L, open exposure, and aggregate rejection reasons.
    let mut accepted:Vec<Value>=Vec::new();
    if let Ok(mut s)=conn.prepare("SELECT id,pool,body FROM orders WHERE status!='rejected' ORDER BY id DESC LIMIT 200") {
        if let Ok(rs)=s.query_map([],|r|Ok((r.get::<_,i64>(0)?,r.get::<_,String>(1)?,r.get::<_,String>(2)?))) {
            for (id,pool,body) in rs.flatten() { if let Ok(mut v)=serde_json::from_str::<Value>(&body){v["id"]=json!(id);v["pool_actual"]=json!(pool);accepted.push(v);} }
        }
    }
    let ov={ let q=|sql:&str|->i64{conn.query_row(sql,[],|r|r.get(0)).unwrap_or(0)};
        let won=q("SELECT COUNT(*) FROM orders WHERE status='won'");
        let lost=q("SELECT COUNT(*) FROM orders WHERE status='lost'");
        let pending=q("SELECT COUNT(*) FROM orders WHERE status='pending'");
        let rejected=q("SELECT COUNT(*) FROM orders WHERE status='rejected'");
        let settled_cost=q("SELECT COALESCE(SUM(CAST(json_extract(body,'$.cost_u') AS INTEGER)),0) FROM orders WHERE status IN ('won','lost')");
        let net=q("SELECT COALESCE(SUM(CAST(json_extract(body,'$.net_u') AS INTEGER)),0) FROM orders WHERE status IN ('won','lost')");
        let exposure=q("SELECT COALESCE(SUM(CAST(json_extract(body,'$.cost_u') AS INTEGER)),0) FROM orders WHERE status='pending'");
        let mut rr:serde_json::Map<String,Value>=serde_json::Map::new();
        if let Ok(mut s)=conn.prepare("SELECT json_extract(body,'$.reason'),COUNT(*) FROM orders WHERE status='rejected' GROUP BY 1 ORDER BY 2 DESC") {
            if let Ok(rs)=s.query_map([],|r|Ok((r.get::<_,String>(0)?,r.get::<_,i64>(1)?))) { for r in rs.flatten(){rr.insert(r.0,json!(r.1));} }
        }
        json!({"attempts":q("SELECT COUNT(*) FROM orders"),"accepted":won+lost+pending,"won":won,"lost":lost,"pending":pending,"rejected":rejected,
            "win_rate_pct":if won+lost>0 {Some((won as f64)*100.0/((won+lost) as f64))} else {None},
            "settled_cost_usd":usd(settled_cost),"realized_net_usd":usd(net),"exposure_usd":usd(exposure),"reject_reasons":rr})
    };


    // P&L decomposition: where the realized money came from and went.
    let pnl_breakdown = {
        let q=|sql:&str|->i64{conn.query_row(sql,[],|r|r.get(0)).unwrap_or(0)};
        let won_count=q("SELECT COUNT(*) FROM orders WHERE status='won'");
        let lost_count=q("SELECT COUNT(*) FROM orders WHERE status='lost'");
        let won_net=q("SELECT COALESCE(SUM(CAST(json_extract(body,'$.net_u') AS INTEGER)),0) FROM orders WHERE status='won'");
        let lost_net=q("SELECT COALESCE(SUM(CAST(json_extract(body,'$.net_u') AS INTEGER)),0) FROM orders WHERE status='lost'");
        let won_proceeds=q("SELECT COALESCE(SUM(CAST(json_extract(body,'$.proceeds_u') AS INTEGER)),0) FROM orders WHERE status='won'");
        let cost=q("SELECT COALESCE(SUM(CAST(json_extract(body,'$.cost_u') AS INTEGER)),0) FROM orders WHERE status IN ('won','lost')");
        let fee=q("SELECT COALESCE(SUM(CAST(json_extract(body,'$.fee_u') AS INTEGER)),0) FROM orders WHERE status IN ('won','lost')");
        let principal=q("SELECT COALESCE(SUM(CAST(json_extract(body,'$.principal_u') AS INTEGER)),0) FROM orders WHERE status IN ('won','lost')");
        let turnover=q("SELECT COALESCE(SUM(CAST(json_extract(body,'$.proceeds_u') AS INTEGER)),0) FROM orders WHERE status IN ('won','lost')");
        json!({
            "won_count":won_count,"lost_count":lost_count,
            "won_net_usd":usd(won_net),"lost_net_usd":usd(lost_net),
            "won_proceeds_usd":usd(won_proceeds),
            "settled_principal_usd":usd(principal),"settled_fee_usd":usd(fee),"settled_cost_usd":usd(cost),
            "avg_win_usd":if won_count>0 {Some(usd(won_net/won_count))} else {None},
            "avg_loss_usd":if lost_count>0 {Some(usd(lost_net/lost_count))} else {None},
            "profit_factor":if lost_net<0 {Some((won_net as f64)/(-lost_net as f64))} else {None},
            // Break-even win rate using average win/loss magnitude: p*avg_win = (1-p)*|avg_loss|.
            "breakeven_win_rate_pct":if won_count>0 && lost_count>0 {let aw=(won_net as f64)/(won_count as f64); let al=(-lost_net as f64)/(lost_count as f64); if aw+al>0.0 {Some(al*100.0/(aw+al))} else {None}} else {None},
            "fee_share_of_cost_pct":if cost>0 {Some((fee as f64)*100.0/(cost as f64))} else {None},
            "turnover_usd":usd(turnover)
        })
    };
    // Signal-level funnel: group every pool attempt by ident, which is the same
    // source signal across chain/chain_low/chain_big. Stage 1 = stopped at the
    // source-amount gate only, 2 = passed that gate but rejected later, 5 = accepted.
    let sf=conn.query_row("SELECT COUNT(*),COALESCE(SUM(CASE WHEN mx>=2 THEN 1 ELSE 0 END),0),COALESCE(SUM(CASE WHEN mx>=5 THEN 1 ELSE 0 END),0) FROM (SELECT ident,MAX(CASE WHEN status!='rejected' THEN 5 WHEN json_extract(body,'$.reason')!='source_usd_below_min' THEN 2 ELSE 1 END) mx FROM orders GROUP BY ident)",[],|r|Ok((r.get::<_,i64>(0)?,r.get::<_,i64>(1)?,r.get::<_,i64>(2)?))).unwrap_or((0,0,0));
    let mut funnel_reasons:Vec<Value>=Vec::new();
    if let Ok(mut s)=conn.prepare("SELECT json_extract(body,'$.reason'),COUNT(DISTINCT ident),COUNT(*) FROM orders WHERE status='rejected' GROUP BY 1 ORDER BY 2 DESC") {
        if let Ok(rs)=s.query_map([],|r|Ok((r.get::<_,String>(0)?,r.get::<_,i64>(1)?,r.get::<_,i64>(2)?))) {
            for row in rs.flatten() { funnel_reasons.push(json!({"reason":row.0,"signals":row.1,"attempts":row.2})); }
        }
    }
    let signal_funnel=json!({"signals":sf.0,"source_gate_passed":sf.1,"accepted_signals":sf.2,"rejected_signals":sf.0-sf.2});
    let mut daily_pnl:Vec<Value>=Vec::new();
    if let Ok(mut s)=conn.prepare("SELECT date(json_extract(body,'$.resolved_ms')/1000,'unixepoch'),COUNT(*),SUM(status='won'),SUM(status='lost'),COALESCE(SUM(CAST(json_extract(body,'$.net_u') AS INTEGER)),0) FROM orders WHERE status IN ('won','lost') GROUP BY 1 ORDER BY 1 DESC LIMIT 60") {
        if let Ok(rs)=s.query_map([],|r|Ok((r.get::<_,String>(0)?,r.get::<_,i64>(1)?,r.get::<_,i64>(2)?,r.get::<_,i64>(3)?,r.get::<_,i64>(4)?))) {
            for row in rs.flatten() { daily_pnl.push(json!({"date_utc":row.0,"settled":row.1,"won":row.2,"lost":row.3,"net_usd":usd(row.4)})); }
        }
    }

    // Daily activity: new source signals / attempts / newly accepted orders by
    // the signal's source timestamp (UTC date), so the funnel can be tracked
    // over time instead of only as a lifetime total.
    let mut daily_activity:Vec<Value>=Vec::new();
    if let Ok(mut s)=conn.prepare("SELECT date(COALESCE(json_extract(body,'$.ts_ms'),json_extract(body,'$.seen_ms'),0)/1000,'unixepoch'),COUNT(*),COUNT(DISTINCT ident),SUM(status!='rejected'),SUM(status='rejected') FROM orders GROUP BY 1 ORDER BY 1 DESC LIMIT 60") {
        if let Ok(rs)=s.query_map([],|r|Ok((r.get::<_,String>(0)?,r.get::<_,i64>(1)?,r.get::<_,i64>(2)?,r.get::<_,i64>(3)?,r.get::<_,i64>(4)?))) {
            for row in rs.flatten() { daily_activity.push(json!({"date_utc":row.0,"attempts":row.1,"signals":row.2,"accepted":row.3,"rejected":row.4})); }
        }
    }
    // Event-level P&L: same condition+outcome across pools is ONE independent
    // outcome. Report its combined cost/net once, and an event-level curve.
    let mut event_pnl:Vec<Value>=Vec::new();
    let mut event_curve:Vec<Value>=Vec::new();
    if let Ok(mut s)=conn.prepare("SELECT json_extract(body,'$.condition')||'|'||COALESCE(json_extract(body,'$.outcome'),''),MIN(COALESCE(json_extract(body,'$.event_slug'),'')),COUNT(*),GROUP_CONCAT(DISTINCT pool),COALESCE(SUM(CAST(json_extract(body,'$.cost_u') AS INTEGER)),0),COALESCE(SUM(CAST(json_extract(body,'$.net_u') AS INTEGER)),0),MAX(json_extract(body,'$.resolved_ms')) FROM orders WHERE status IN ('won','lost') GROUP BY 1 ORDER BY 7,1") {
        if let Ok(rs)=s.query_map([],|r|Ok((r.get::<_,String>(0)?,r.get::<_,String>(1)?,r.get::<_,i64>(2)?,r.get::<_,String>(3)?,r.get::<_,i64>(4)?,r.get::<_,i64>(5)?,r.get::<_,Option<i64>>(6)?))) {
            let mut cum=0i64;
            for row in rs.flatten() { cum+=row.5; event_pnl.push(json!({"key":row.0,"event_slug":row.1,"orders":row.2,"pools":row.3,"cost_usd":usd(row.4),"net_usd":usd(row.5),"resolved_ms":row.6,"cumulative_net_usd":usd(cum)})); event_curve.push(json!({"ts_ms":row.6,"net_usd":usd(row.5),"cumulative_net_usd":usd(cum)})); }
        }
    }

    // Event-level summary: count one independent outcome per condition|outcome,
    // not per pool order. This is the sample unit for judging the strategy.
    let event_summary:Value = conn.query_row("SELECT COUNT(*),COALESCE(SUM(net>0),0),COALESCE(SUM(net<=0),0),COALESCE(SUM(cost),0),COALESCE(SUM(net),0),COALESCE(SUM(CASE WHEN net>0 THEN net ELSE 0 END),0),COALESCE(SUM(CASE WHEN net<=0 THEN -net ELSE 0 END),0) FROM (SELECT json_extract(body,'$.condition')||'|'||COALESCE(json_extract(body,'$.outcome'),'') k,COALESCE(SUM(CAST(json_extract(body,'$.cost_u') AS INTEGER)),0) cost,COALESCE(SUM(CAST(json_extract(body,'$.net_u') AS INTEGER)),0) net FROM orders WHERE status IN ('won','lost') GROUP BY k)",[],|r|{let n:i64=r.get(0)?;let w:i64=r.get(1)?;let l:i64=r.get(2)?;let c:i64=r.get(3)?;let net:i64=r.get(4)?;let win_net:i64=r.get(5)?;let loss_mag:i64=r.get(6)?;Ok(json!({"events":n,"won":w,"lost":l,"win_rate_pct":if n>0 {Some((w as f64)*100.0/(n as f64))} else {None},"cost_usd":usd(c),"net_usd":usd(net),"avg_net_usd":if n>0 {Some(usd(net/n))} else {None},"profit_factor":if loss_mag>0 {Some((win_net as f64)/(loss_mag as f64))} else {None},"avg_win_net_usd":if w>0 {Some(usd(win_net/w))} else {None},"avg_loss_net_usd":if l>0 {Some(usd(-loss_mag/l))} else {None},"breakeven_win_rate_pct":if w>0 && l>0 {let aw=(win_net as f64)/(w as f64);let al=(loss_mag as f64)/(l as f64);if aw+al>0.0 {Some(al*100.0/(aw+al))} else {None}} else {None},"note":"独立样本单位为 condition|outcome；跨池重复订单不重复计"}))}).unwrap_or(Value::Null);

    // Validation progress: how far are we from a statistically meaningful
    // answer? 155 independent settled events is the pre-registered target for
    // 80% power to separate ~29.5% break-even from a 40% true win-rate.
    let validation_progress = {
        let ev = event_summary["events"].as_i64().unwrap_or(0);
        let target: i64 = 155;
        let p = event_summary["win_rate_pct"].as_f64();
        let be = event_summary["breakeven_win_rate_pct"].as_f64();
        json!({
            "events": ev, "target": target,
            "remaining": (target - ev).max(0),
            "progress_pct": if target>0 { Some((ev as f64)*100.0/(target as f64)) } else { None },
            "win_rate_pct": p,
            "breakeven_win_rate_pct": be,
            "above_breakeven": match (p,be) { (Some(p),Some(be)) => Some(p>be), _ => None },
            "note": "155 个独立已结算事件 = 80% 把握区分约 29.5% 盈亏平衡与 40% 真实胜率的粗估目标；不是统计保证"
        })
    };

    // Cumulative realized P&L over settled events (w/l only). This is an
    // accounting curve of paper results, not a prediction or live equity.
    let mut equity_curve:Vec<Value>=Vec::new();
    if let Ok(mut s)=conn.prepare("SELECT json_extract(body,'$.resolved_ms'),COALESCE(SUM(CAST(json_extract(body,'$.net_u') AS INTEGER)),0),COUNT(*) FROM orders WHERE status IN ('won','lost') GROUP BY 1 ORDER BY 1") {
        if let Ok(rs)=s.query_map([],|r|Ok((r.get::<_,Option<i64>>(0)?,r.get::<_,i64>(1)?,r.get::<_,i64>(2)?))) {
            let mut cum=0i64;
            for row in rs.flatten() { cum+=row.1; equity_curve.push(json!({"ts_ms":row.0,"net_u":row.1,"cumulative_u":cum,"orders":row.2})); }
        }
    }
    // Per-pool funnel (same ident accounting inside each pool) so experiment
    // arms are visible instead of being folded into the all-pool signal view.
    let mut pool_funnels:Vec<Value>=Vec::new();
    if let Ok(mut s)=conn.prepare("SELECT pool,COUNT(*),COALESCE(SUM(CASE WHEN mx>=2 THEN 1 ELSE 0 END),0),COALESCE(SUM(CASE WHEN mx>=5 THEN 1 ELSE 0 END),0) FROM (SELECT pool,ident,MAX(CASE WHEN status!='rejected' THEN 5 WHEN json_extract(body,'$.reason')!='source_usd_below_min' THEN 2 ELSE 1 END) mx FROM orders GROUP BY pool,ident) GROUP BY pool ORDER BY pool") {
        if let Ok(rs)=s.query_map([],|r|Ok((r.get::<_,String>(0)?,r.get::<_,i64>(1)?,r.get::<_,i64>(2)?,r.get::<_,i64>(3)?))) {
            for row in rs.flatten() { pool_funnels.push(json!({"pool":row.0,"signals":row.1,"source_gate_passed":row.2,"accepted_signals":row.3})); }
        }
    }

    // After the source-amount gate: which gate rejects the rest of the signals
    // per pool. The first non-source rejection reason per ident is the gate that
    // stopped it (state rows are rewritten on later gates, so take any latest).
    let mut pool_post_gate:Vec<Value>=Vec::new();
    if let Ok(mut s)=conn.prepare("SELECT pool,reason,COUNT(*) FROM (SELECT pool,ident,MAX(CASE WHEN status!='rejected' THEN '__accepted__' ELSE json_extract(body,'$.reason') END) reason FROM orders GROUP BY pool,ident HAVING reason IS NOT NULL AND reason!='source_usd_below_min') GROUP BY pool,reason ORDER BY pool,COUNT(*) DESC") {
        if let Ok(rs)=s.query_map([],|r|Ok((r.get::<_,String>(0)?,r.get::<_,String>(1)?,r.get::<_,i64>(2)?))) {
            for row in rs.flatten() { pool_post_gate.push(json!({"pool":row.0,"reason":row.1,"signals":row.2})); }
        }
    }

    // Optional gate_detail explains unsupported_or_inactive / price-boundary
    // further (only for new v14 rows; older rows lack the field).
    let mut gate_detail_stats:Vec<Value>=Vec::new();
    if let Ok(mut s)=conn.prepare("SELECT pool,json_extract(body,'$.reason'),COALESCE(json_extract(body,'$.gate_detail'),'unknown'),COUNT(DISTINCT ident) FROM orders WHERE status='rejected' AND json_extract(body,'$.gate_detail') IS NOT NULL GROUP BY 1,2,3 ORDER BY 4 DESC LIMIT 100") {
        if let Ok(rs)=s.query_map([],|r|Ok((r.get::<_,String>(0)?,r.get::<_,String>(1)?,r.get::<_,String>(2)?,r.get::<_,i64>(3)?))) {
            for row in rs.flatten() { gate_detail_stats.push(json!({"pool":row.0,"reason":row.1,"gate_detail":row.2,"signals":row.3})); }
        }
    }
    let mut wallet_stats:Vec<Value>=Vec::new();
    if let Ok(mut s)=conn.prepare("SELECT json_extract(body,'$.wallet'),COUNT(*),SUM(status='won'),SUM(status='lost'),SUM(status='pending'),COALESCE(SUM(CAST(json_extract(body,'$.net_u') AS INTEGER)),0) FROM orders WHERE status!='rejected' GROUP BY 1 ORDER BY 6 ASC,4 DESC LIMIT 50") {
        if let Ok(rs)=s.query_map([],|r|Ok((r.get::<_,String>(0)?,r.get::<_,i64>(1)?,r.get::<_,i64>(2)?,r.get::<_,i64>(3)?,r.get::<_,i64>(4)?,r.get::<_,i64>(5)?))) {
            for row in rs.flatten() { wallet_stats.push(json!({"wallet":row.0,"orders":row.1,"won":row.2,"lost":row.3,"pending":row.4,"net_usd":usd(row.5)})); }
        }
    }
    let mut segment_stats:Vec<Value>=Vec::new();
    if let Ok(mut s)=conn.prepare("SELECT COALESCE(json_extract(body,'$.segment'),''),COUNT(*),SUM(status='won'),SUM(status='lost'),SUM(status='pending'),COALESCE(SUM(CAST(json_extract(body,'$.net_u') AS INTEGER)),0) FROM orders WHERE status!='rejected' GROUP BY 1 ORDER BY 6 ASC,4 DESC LIMIT 50") {
        if let Ok(rs)=s.query_map([],|r|Ok((r.get::<_,String>(0)?,r.get::<_,i64>(1)?,r.get::<_,i64>(2)?,r.get::<_,i64>(3)?,r.get::<_,i64>(4)?,r.get::<_,i64>(5)?))) {
            for row in rs.flatten() { segment_stats.push(json!({"segment":row.0,"orders":row.1,"won":row.2,"lost":row.3,"pending":row.4,"net_usd":usd(row.5)})); }
        }
    }

    // Candidate follow-copy classifications. Event-level (condition|outcome)
    // deduplicated stats by price band and by source-amount band. These are
    // descriptive buckets, not a validated selection rule.
    let mut band_stats:Vec<Value>=Vec::new();
    if let Ok(mut s)=conn.prepare("SELECT CASE WHEN vwap<300000000 THEN '<0.30' WHEN vwap<500000000 THEN '0.30-0.50' WHEN vwap<700000000 THEN '0.50-0.70' WHEN vwap<900000000 THEN '0.70-0.90' ELSE '>=0.90' END band,COUNT(*),SUM(won),SUM(lost),SUM(pending),COALESCE(SUM(net),0) FROM (SELECT json_extract(body,'$.condition')||'|'||COALESCE(json_extract(body,'$.outcome'),'') k,CAST(json_extract(body,'$.vwap_u') AS INTEGER) vwap,CASE WHEN status='won' THEN 1 ELSE 0 END won,CASE WHEN status='lost' THEN 1 ELSE 0 END lost,CASE WHEN status='pending' THEN 1 ELSE 0 END pending,COALESCE(SUM(CAST(json_extract(body,'$.net_u') AS INTEGER)),0) net FROM orders WHERE status!='rejected' GROUP BY k) GROUP BY band ORDER BY band") {
        if let Ok(rs)=s.query_map([],|r|Ok((r.get::<_,String>(0)?,r.get::<_,i64>(1)?,r.get::<_,i64>(2)?,r.get::<_,i64>(3)?,r.get::<_,i64>(4)?,r.get::<_,i64>(5)?))) {
            for row in rs.flatten() { band_stats.push(json!({"band":row.0,"events":row.1,"won":row.2,"lost":row.3,"pending":row.4,"net_usd":usd(row.5)})); }
        }
    }
    let mut source_band_stats:Vec<Value>=Vec::new();
    if let Ok(mut s)=conn.prepare("SELECT CASE WHEN amt<5000000000 THEN '<5' WHEN amt<10000000000 THEN '5-10' WHEN amt<50000000000 THEN '10-50' ELSE '>=50' END band,COUNT(*),SUM(won),SUM(lost),SUM(pending),COALESCE(SUM(net),0) FROM (SELECT json_extract(body,'$.condition')||'|'||COALESCE(json_extract(body,'$.outcome'),'') k,MAX(CAST(json_extract(body,'$.source_usd_u') AS INTEGER)) amt,MAX(CASE WHEN status='won' THEN 1 ELSE 0 END) won,MAX(CASE WHEN status='lost' THEN 1 ELSE 0 END) lost,MAX(CASE WHEN status='pending' THEN 1 ELSE 0 END) pending,COALESCE(SUM(CAST(json_extract(body,'$.net_u') AS INTEGER)),0) net FROM orders WHERE status!='rejected' GROUP BY k) GROUP BY band ORDER BY band") {
        if let Ok(rs)=s.query_map([],|r|Ok((r.get::<_,String>(0)?,r.get::<_,i64>(1)?,r.get::<_,i64>(2)?,r.get::<_,i64>(3)?,r.get::<_,i64>(4)?,r.get::<_,i64>(5)?))) {
            for row in rs.flatten() { source_band_stats.push(json!({"band":row.0,"events":row.1,"won":row.2,"lost":row.3,"pending":row.4,"net_usd":usd(row.5)})); }
        }
    }
    let mut event_class_stats:Vec<Value>=Vec::new();
    if let Ok(mut s)=conn.prepare("SELECT COALESCE(json_extract(body,'$.segment'),''),CAST(json_extract(body,'$.vwap_u') AS INTEGER),json_extract(body,'$.condition')||'|'||COALESCE(json_extract(body,'$.outcome'),''),MAX(json_extract(body,'$.event_slug')),MAX(CASE WHEN status='won' THEN 1 ELSE 0 END),MAX(CASE WHEN status='lost' THEN 1 ELSE 0 END),MAX(CASE WHEN status='pending' THEN 1 ELSE 0 END),COALESCE(SUM(CAST(json_extract(body,'$.net_u') AS INTEGER)),0),COALESCE(SUM(CAST(json_extract(body,'$.cost_u') AS INTEGER)),0),GROUP_CONCAT(DISTINCT pool) FROM orders WHERE status!='rejected' GROUP BY 3") {
        if let Ok(rs)=s.query_map([],|r|Ok((r.get::<_,String>(0)?,r.get::<_,i64>(1)?,r.get::<_,String>(2)?,r.get::<_,String>(3)?,r.get::<_,i64>(4)?,r.get::<_,i64>(5)?,r.get::<_,i64>(6)?,r.get::<_,i64>(7)?,r.get::<_,i64>(8)?,r.get::<_,String>(9)?))) {
            for row in rs.flatten() { event_class_stats.push(json!({"segment":row.0,"vwap_band":if row.1<300000000 {"<0.30"} else if row.1<500000000 {"0.30-0.50"} else if row.1<700000000 {"0.50-0.70"} else if row.1<900000000 {"0.70-0.90"} else {">=0.90"},"key":row.2,"event_slug":row.3,"won":row.4,"lost":row.5,"pending":row.6,"net_usd":usd(row.7),"cost_usd":usd(row.8),"pools":row.9})); }
        }
    }

    // Per-category validation progress: how far each classification bucket is
    // from 155 independent settled events. Uses settled (won/lost) events only.
    let mut band_validation:Vec<Value>=Vec::new();
    if let Ok(mut s)=conn.prepare("SELECT CASE WHEN av<300000000 THEN '<0.30' WHEN av<500000000 THEN '0.30-0.50' WHEN av<700000000 THEN '0.50-0.70' WHEN av<900000000 THEN '0.70-0.90' ELSE '>=0.90' END band,COUNT(*),COALESCE(SUM(won),0),COALESCE(SUM(lost),0) FROM (SELECT json_extract(body,'$.condition')||'|'||COALESCE(json_extract(body,'$.outcome'),'') k,AVG(CAST(json_extract(body,'$.vwap_u') AS INTEGER)) av,MAX(CASE WHEN status='won' THEN 1 ELSE 0 END) won,MAX(CASE WHEN status='lost' THEN 1 ELSE 0 END) lost FROM orders WHERE status IN ('won','lost') GROUP BY k) GROUP BY band ORDER BY band") {
        if let Ok(rs)=s.query_map([],|r|Ok((r.get::<_,String>(0)?,r.get::<_,i64>(1)?,r.get::<_,i64>(2)?,r.get::<_,i64>(3)?))) {
            for row in rs.flatten() { let ev=row.1; let rem=(155-ev).max(0); band_validation.push(json!({"band":row.0,"events":ev,"won":row.2,"lost":row.3,"remaining":rem,"progress_pct":if 155>0 {Some((ev as f64)*100.0/155.0)} else {None},"win_rate_pct":if ev>0 {Some((row.2 as f64)*100.0/(ev as f64))} else {None}})); }
        }
    }
    let mut source_band_validation:Vec<Value>=Vec::new();
    if let Ok(mut s)=conn.prepare("SELECT CASE WHEN amt<5000000000 THEN '<5' WHEN amt<10000000000 THEN '5-10' WHEN amt<50000000000 THEN '10-50' ELSE '>=50' END band,COUNT(*),COALESCE(SUM(won),0),COALESCE(SUM(lost),0) FROM (SELECT json_extract(body,'$.condition')||'|'||COALESCE(json_extract(body,'$.outcome'),'') k,MAX(CAST(json_extract(body,'$.source_usd_u') AS INTEGER)) amt,MAX(CASE WHEN status='won' THEN 1 ELSE 0 END) won,MAX(CASE WHEN status='lost' THEN 1 ELSE 0 END) lost FROM orders WHERE status IN ('won','lost') GROUP BY k) GROUP BY band ORDER BY band") {
        if let Ok(rs)=s.query_map([],|r|Ok((r.get::<_,String>(0)?,r.get::<_,i64>(1)?,r.get::<_,i64>(2)?,r.get::<_,i64>(3)?))) {
            for row in rs.flatten() { let ev=row.1; let rem=(155-ev).max(0); source_band_validation.push(json!({"band":row.0,"events":ev,"won":row.2,"lost":row.3,"remaining":rem,"progress_pct":if 155>0 {Some((ev as f64)*100.0/155.0)} else {None},"win_rate_pct":if ev>0 {Some((row.2 as f64)*100.0/(ev as f64))} else {None}})); }
        }
    }
    let mut wallet_validation:Vec<Value>=Vec::new();
    if let Ok(mut s)=conn.prepare("SELECT wallet,COUNT(*),COALESCE(SUM(won),0),COALESCE(SUM(lost),0) FROM (SELECT json_extract(body,'$.wallet') wallet,json_extract(body,'$.condition')||'|'||COALESCE(json_extract(body,'$.outcome'),'') k,MAX(CASE WHEN status='won' THEN 1 ELSE 0 END) won,MAX(CASE WHEN status='lost' THEN 1 ELSE 0 END) lost FROM orders WHERE status IN ('won','lost') GROUP BY 1,2) GROUP BY wallet ORDER BY 3 DESC,2 DESC") {
        if let Ok(rs)=s.query_map([],|r|Ok((r.get::<_,String>(0)?,r.get::<_,i64>(1)?,r.get::<_,i64>(2)?,r.get::<_,i64>(3)?))) {
            for row in rs.flatten() { let ev=row.1; let rem=(155-ev).max(0); wallet_validation.push(json!({"wallet":row.0,"events":ev,"won":row.2,"lost":row.3,"remaining":rem,"progress_pct":if 155>0 {Some((ev as f64)*100.0/155.0)} else {None},"win_rate_pct":if ev>0 {Some((row.2 as f64)*100.0/(ev as f64))} else {None}})); }
        }
    }

    let mut pending_orders:Vec<Value>=Vec::new();
    if let Ok(mut s)=conn.prepare("SELECT id,pool,body FROM orders WHERE status='pending' ORDER BY json_extract(body,'$.fill_ms') ASC") {
        if let Ok(rs)=s.query_map([],|r|Ok((r.get::<_,i64>(0)?,r.get::<_,String>(1)?,r.get::<_,String>(2)?))) {
            for (id,pool,body) in rs.flatten() { if let Ok(mut v)=serde_json::from_str::<Value>(&body){ v["id"]=json!(id); v["pool_actual"]=json!(pool); v["age_ms"]=json!(now-v["fill_ms"].as_i64().unwrap_or(now)); pending_orders.push(v);} }
        }
    }
    let mut recent=Vec::new();
    if let Ok(mut s)=conn.prepare("SELECT id,pool,body FROM orders ORDER BY id DESC LIMIT 20") {
        if let Ok(rs)=s.query_map([],|r|Ok((r.get::<_,i64>(0)?,r.get::<_,String>(1)?,r.get::<_,String>(2)?))) {
            for (id,pool,body) in rs.flatten() { if let Ok(mut v)=serde_json::from_str::<Value>(&body){v["id"]=json!(id);v["pool_actual"]=json!(pool);recent.push(v);} }
        }
    }
    let errors:Vec<Value>=conn.prepare("SELECT stamp,message FROM errors ORDER BY id DESC LIMIT 6").and_then(|mut s|{let r=s.query_map([],|r|Ok(json!({"stamp":r.get::<_,i64>(0)?,"message":r.get::<_,String>(1)?})));Ok(r?.filter_map(Result::ok).collect())}).unwrap_or_default();
    let compare = if let Ok(direction) = std::fs::read_to_string(root.join("comparison.json")) { serde_json::from_str::<Value>(&direction).unwrap_or(Value::Null) } else { Value::Null };
    let marks = json!({"updated_ms":meta_get(conn,"mark_updated_ms").and_then(|s|s.parse::<i64>().ok()),
        "count":meta_get(conn,"mark_count").and_then(|s|s.parse::<i64>().ok()).unwrap_or(0)});
    let ws = if let Ok(feed)=Connection::open_with_flags(root.join("ws_books.sqlite"),rusqlite::OpenFlags::SQLITE_OPEN_READ_ONLY) {
        let now_v:i64=feed.query_row("SELECT COUNT(*) FROM books WHERE valid=1 AND updated_ms>?",[now-5000],|r|r.get(0)).unwrap_or(0);
        let valid:i64=feed.query_row("SELECT COUNT(*) FROM books WHERE valid=1",[],|r|r.get(0)).unwrap_or(0);
        let total:i64=feed.query_row("SELECT COUNT(*) FROM books",[],|r|r.get(0)).unwrap_or(0);
        let get=|k:&str|feed.query_row("SELECT v FROM meta WHERE k=?",[k],|r|r.get::<_,String>(0)).ok();
        json!({"total":total,"valid":valid,"fresh":now_v,"connected_ms":get("connected_ms").and_then(|s|s.parse::<i64>().ok()),"last_message_ms":get("last_message_ms").and_then(|s|s.parse::<i64>().ok()),"deltas":get("deltas").and_then(|s|s.parse::<i64>().ok()),"gaps":get("gaps").and_then(|s|s.parse::<i64>().ok()),"bad_events":get("bad_events").and_then(|s|s.parse::<i64>().ok())})
    } else { json!({"available":false}) };
    // Outcomes are the unit of independent evidence. Three pools quoting the
    // same condition/outcome once are one outcome, not three. Keep this view
    // separate so the pool ledgers keep their independent accounting.
    let mut event_results:Vec<Value>=Vec::new();
    if let Ok(mut s)=conn.prepare("SELECT json_extract(body,'$.condition')||'|'||COALESCE(json_extract(body,'$.outcome'),''),MIN(COALESCE(json_extract(body,'$.event_slug'),'')),COUNT(*),GROUP_CONCAT(DISTINCT pool),SUM(status='won'),SUM(status='lost'),SUM(status='pending'),COALESCE(SUM(CAST(json_extract(body,'$.cost_u') AS INTEGER)),0),COALESCE(SUM(CAST(json_extract(body,'$.net_u') AS INTEGER)),0) FROM orders WHERE status!='rejected' GROUP BY 1 ORDER BY MAX(id) DESC LIMIT 200") {
        if let Ok(rs)=s.query_map([],|r|Ok((r.get::<_,String>(0)?,r.get::<_,String>(1)?,r.get::<_,i64>(2)?,r.get::<_,String>(3)?,r.get::<_,i64>(4)?,r.get::<_,i64>(5)?,r.get::<_,i64>(6)?,r.get::<_,i64>(7)?,r.get::<_,i64>(8)?))) {
            for row in rs.flatten() { let (k,slug,n,pools,won,lost,pending,cost,net)=row; event_results.push(json!({"key":k,"event_slug":slug,"orders":n,"pools":pools,"won":won,"lost":lost,"pending":pending,"cost_usd":usd(cost),"net_usd":usd(net),"settled":won+lost})); }
        }
    }
    let watch:Value=json!({"active":conn.query_row("SELECT COUNT(*) FROM ws_watch WHERE until_ms>?",[now],|r|r.get::<_,i64>(0)).unwrap_or(0),"total":conn.query_row("SELECT COUNT(*) FROM ws_watch",[],|r|r.get::<_,i64>(0)).unwrap_or(0)});
    // Paired threshold experiment: chain_low and chain see the same source
    // signal. Compare them only on the same ident, and only from the v5 epoch
    // onward (chain_low did not exist before). A rejected pair still counts as
    // a threshold gate (chain_low reached later gates, chain did not).
    let mut threshold_pairs:Vec<Value>=Vec::new();
    let (mut pair_low_gate, mut pair_chain_gate, mut pair_both_settled): (i64,i64,i64)=(0,0,0);
    if let Ok(mut s)=conn.prepare("SELECT json_extract(a.body,'$.event_slug'),a.status,l.status,CASE WHEN a.status='rejected' THEN 'chain' ELSE 'chain_low' END,CASE WHEN l.status='rejected' THEN json_extract(l.body,'$.reason') ELSE NULL END,CAST(COALESCE(json_extract(l.body,'$.net_u'),'0') AS INTEGER),CAST(COALESCE(json_extract(a.body,'$.net_u'),'0') AS INTEGER),CAST(COALESCE(json_extract(l.body,'$.cost_u'),'0') AS INTEGER),CAST(COALESCE(json_extract(a.body,'$.cost_u'),'0') AS INTEGER) FROM orders l JOIN orders a ON a.ident=l.ident AND a.pool='chain' WHERE l.pool='chain_low' ORDER BY l.id DESC LIMIT 200") {
        if let Ok(rs)=s.query_map([],|r|Ok((r.get::<_,Option<String>>(0)?,r.get::<_,String>(1)?,r.get::<_,String>(2)?,r.get::<_,String>(3)?,r.get::<_,Option<String>>(4)?,r.get::<_,i64>(5)?,r.get::<_,i64>(6)?,r.get::<_,i64>(7)?,r.get::<_,i64>(8)?))) {
            for row in rs.flatten() { let (ev,cs,ls,blocked,reason,ln,an,lc,ac)=row; if ls!="rejected" && cs=="rejected" { pair_low_gate+=1; } else if cs!="rejected" && ls=="rejected" { pair_chain_gate+=1; } if (ls=="won"||ls=="lost") && (cs=="won"||cs=="lost") { pair_both_settled+=1; } threshold_pairs.push(json!({"event_slug":ev,"chain_status":cs,"chain_low_status":ls,"blocked_pool":blocked,"chain_low_reason":reason,"chain_low_net_u":ln,"chain_net_u":an,"chain_low_cost_u":lc,"chain_cost_u":ac})); }
        }
    }
    // Paired notional experiment: the same chain signal is attempted in both
    // `chain` ($5) and `chain_big` ($1000). Compare fill price/shares and why
    // one side is rejected. Same ident means the same source event, not two
    // independent samples.
    let mut notional_pairs:Vec<Value>=Vec::new();
    let (mut np_both_accepted, mut np_big_only, mut np_chain_only, mut np_both_settled, mut np_big_depth_reject): (i64,i64,i64,i64,i64)=(0,0,0,0,0);
    if let Ok(mut s)=conn.prepare("SELECT json_extract(c.body,'$.event_slug'),c.status,b.status,CASE WHEN c.status='rejected' THEN json_extract(c.body,'$.reason') END,CASE WHEN b.status='rejected' THEN json_extract(b.body,'$.reason') END,CAST(COALESCE(json_extract(c.body,'$.vwap_u'),'0') AS INTEGER),CAST(COALESCE(json_extract(b.body,'$.vwap_u'),'0') AS INTEGER),CAST(COALESCE(json_extract(c.body,'$.net_u'),'0') AS INTEGER),CAST(COALESCE(json_extract(b.body,'$.net_u'),'0') AS INTEGER),CAST(COALESCE(json_extract(c.body,'$.cost_u'),'0') AS INTEGER),CAST(COALESCE(json_extract(b.body,'$.cost_u'),'0') AS INTEGER) FROM orders b JOIN orders c ON c.ident=b.ident AND c.pool='chain' WHERE b.pool='chain_big' ORDER BY b.id DESC LIMIT 200") {
        if let Ok(rs)=s.query_map([],|r|Ok((r.get::<_,Option<String>>(0)?,r.get::<_,String>(1)?,r.get::<_,String>(2)?,r.get::<_,Option<String>>(3)?,r.get::<_,Option<String>>(4)?,r.get::<_,i64>(5)?,r.get::<_,i64>(6)?,r.get::<_,i64>(7)?,r.get::<_,i64>(8)?,r.get::<_,i64>(9)?,r.get::<_,i64>(10)?))) {
            for row in rs.flatten() { let (ev,cs,bs,cr,br,cv,bv,cn,bn,cc,bc)=row; let ca=cs!="rejected"; let ba=bs!="rejected"; if ca&&ba {np_both_accepted+=1;} else if ba&&!ca {np_big_only+=1;} else if ca&&!ba {np_chain_only+=1;} if (cs=="won"||cs=="lost")&&(bs=="won"||bs=="lost") {np_both_settled+=1;} if br.as_deref()==Some("insufficient_depth") {np_big_depth_reject+=1;} notional_pairs.push(json!({"event_slug":ev,"chain_status":cs,"chain_big_status":bs,"chain_reason":cr,"chain_big_reason":br,"chain_vwap_u":cv,"chain_big_vwap_u":bv,"chain_net_u":cn,"chain_big_net_u":bn,"chain_cost_u":cc,"chain_big_cost_u":bc})); }
        }
    }
    let mut health_history:Vec<Value>=Vec::new();
    if let Ok(mut s)=conn.prepare("SELECT ts_ms,attempts,accepted,pending,won,lost,gate_queue,errors_total,ws_valid,ws_fresh,ws_gaps,ws_bad,ws_watch_active FROM health_samples ORDER BY id DESC LIMIT 120") {
        if let Ok(rs)=s.query_map([],|r|Ok((r.get::<_,i64>(0)?,r.get::<_,i64>(1)?,r.get::<_,i64>(2)?,r.get::<_,i64>(3)?,r.get::<_,i64>(4)?,r.get::<_,i64>(5)?,r.get::<_,i64>(6)?,r.get::<_,i64>(7)?,r.get::<_,i64>(8)?,r.get::<_,i64>(9)?,r.get::<_,i64>(10)?,r.get::<_,i64>(11)?,r.get::<_,i64>(12)?))) {
            for row in rs.flatten() { health_history.push(json!({"ts_ms":row.0,"attempts":row.1,"accepted":row.2,"pending":row.3,"won":row.4,"lost":row.5,"gate_queue":row.6,"errors_total":row.7,"ws_valid":row.8,"ws_fresh":row.9,"ws_gaps":row.10,"ws_bad":row.11,"ws_watch_active":row.12})); }
        }
        health_history.reverse();
    }
    let mut alerts:Vec<Value>=Vec::new();
    {
        let gq:i64=conn.query_row("SELECT COUNT(*) FROM gate_queue",[],|r|r.get(0)).unwrap_or(0);
        if gq>0 { alerts.push(json!({"level":"warn","message":format!("源批次待评估队列积压 {} 条",gq)})); }
        let gaps=ws["gaps"].as_i64().unwrap_or(0); let bad=ws["bad_events"].as_i64().unwrap_or(0);
        if gaps>0 || bad>0 { alerts.push(json!({"level":"error","message":format!("WS 序列缺口 {} / 坏事件 {}",gaps,bad)})); }
        if ws["fresh"].as_i64().unwrap_or(0)==0 { alerts.push(json!({"level":"warn","message":"WS 当前没有 5 秒内新鲜盘口".to_string()})); }
        if let Some(max_age)=pending_orders.iter().filter_map(|x|x["age_ms"].as_i64()).max() { if max_age>24*3600*1000 { alerts.push(json!({"level":"warn","message":format!("最长待结算持仓已 {:.1} 小时",(max_age as f64)/3600000.0)})); } }
        if !errors.is_empty() { alerts.push(json!({"level":"warn","message":format!("最近有 {} 条错误记录",errors.len())})); }
        if let Some(h)=health_history.last() { let ts=h["ts_ms"].as_i64().unwrap_or(0); if now-ts>180_000 { alerts.push(json!({"level":"warn","message":format!("健康采样已 {} 秒未更新",(now-ts)/1000)})); } }
        if health_history.is_empty() { alerts.push(json!({"level":"info","message":"健康采样刚开始，尚无历史".to_string()})); }
    }
    let v=json!({"now_ms":now,"enrolled_ms":enrolled,"last_obs_id":last_obs,"version":DRAFT_VERSION,"comparison":compare,"marks":marks,"ws_books":ws,
        "roster_error":roster_err,"pools":pools,"recent":recent,"errors":errors,
        "gate_queue":{"queued":conn.query_row("SELECT COUNT(*) FROM gate_queue",[],|r|r.get::<_,i64>(0)).unwrap_or(0)},
        "ws_watch":watch,"events":event_results,"threshold_pairs":threshold_pairs,"threshold_pairs_n":threshold_pairs.len(),
        "threshold_pairs_summary":{"low_only_gate_passed":pair_low_gate,"chain_only_gate_passed":pair_chain_gate,"both_settled":pair_both_settled},
        "notional_pairs":notional_pairs,"notional_pairs_n":notional_pairs.len(),
        "notional_pairs_summary":{"both_accepted":np_both_accepted,"big_only":np_big_only,"chain_only":np_chain_only,"both_settled":np_both_settled,"big_insufficient_depth":np_big_depth_reject},
        "overview":ov,"accepted_orders":accepted,"pnl_breakdown":pnl_breakdown,
        "signal_funnel":signal_funnel,"funnel_reasons":funnel_reasons,"daily_pnl":daily_pnl,
        "daily_activity":daily_activity,"event_pnl":event_pnl,"event_curve":event_curve,"event_pnl_summary":event_summary,"validation_progress":validation_progress,
        "wallet_stats":wallet_stats,"segment_stats":segment_stats,"pending_orders":pending_orders,
        "band_stats":band_stats,"source_band_stats":source_band_stats,"event_class_stats":event_class_stats,
        "band_validation":band_validation,"source_band_validation":source_band_validation,"wallet_validation":wallet_validation,
        "equity_curve":equity_curve,"pool_funnels":pool_funnels,"pool_post_gate":pool_post_gate,"gate_detail_stats":gate_detail_stats,
        "health_history":health_history,"alerts":alerts,
        "totals":{"attempts":conn.query_row("SELECT COUNT(*) FROM orders",[],|r|r.get::<_,i64>(0)).unwrap_or(0)}});
    Ok(v)
}

fn sample_health(conn:&Connection, v:&Value, now:i64) -> Result<(),String> {
    let ov=&v["overview"]; let ws=&v["ws_books"];
    let num=|x:&Value|->i64{x.as_i64().or_else(||x.as_str().and_then(|s|s.parse().ok())).unwrap_or(0)};
    conn.execute("INSERT INTO health_samples(ts_ms,version,attempts,accepted,pending,won,lost,rejected,gate_queue,errors_total,ws_valid,ws_fresh,ws_gaps,ws_bad,ws_watch_active,body) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        params![now,&v["version"].as_str().unwrap_or(""),num(&ov["attempts"]),num(&ov["accepted"]),num(&ov["pending"]),num(&ov["won"]),num(&ov["lost"]),num(&ov["rejected"]),num(&v["gate_queue"]["queued"]),v["errors"].as_array().map(|a|a.len() as i64).unwrap_or(0),num(&ws["valid"]),num(&ws["fresh"]),num(&ws["gaps"]),num(&ws["bad_events"]),num(&v["ws_watch"]["active"]),json!({"net_usd":ov["realized_net_usd"],"exposure_usd":ov["exposure_usd"],"win_rate_pct":ov["win_rate_pct"]}).to_string()]).map_err(|e|e.to_string())?;
    // retain 7 days at 60s sampling = 10080 rows; delete in small batches
    let _=conn.execute("DELETE FROM health_samples WHERE ts_ms < ?",[now-7*24*3600*1000]);
    Ok(())
}

fn write_state(root:&Path, v:&Value) -> Result<(),String> {
    let tmp=root.join("status.tmp"); let out=root.join("status.json");
    fs::write(&tmp,v.to_string()).map_err(|e|e.to_string())?; fs::rename(&tmp,&out).map_err(|e|e.to_string())
}

fn run(root:&Path,v5_path:&Path,selection:&Path,once:bool,direct_path:Option<&Path>,ws_path:Option<&Path>)->Result<(),String>{
    unsafe extern "C" { fn flock(fd: i32, operation: i32) -> i32; }
    fs::create_dir_all(root).map_err(|e|e.to_string())?;
    let lockfile=fs::OpenOptions::new().create(true).write(true).open(root.join("v6.lock")).map_err(|e|e.to_string())?;
    if unsafe{flock(lockfile.as_raw_fd(),2|4)}!=0 { return Err("another v6 writer is active".into()); }
    let conn=Connection::open(root.join("v6.sqlite")).map_err(|e|e.to_string())?;
    init_db(&conn).map_err(|e|e.to_string())?;
    let _=conn.execute("UPDATE orders SET status='rejected', body=json_set(body,'$.status','rejected','$.reason','interrupted') WHERE status='processing'", []);
    let v5=Connection::open_with_flags(v5_path, rusqlite::OpenFlags::SQLITE_OPEN_READ_ONLY).map_err(|e|format!("v5 open:{}",e))?;
    let direct = match direct_path {
        Some(p) => Some(Connection::open_with_flags(p, rusqlite::OpenFlags::SQLITE_OPEN_READ_ONLY).map_err(|e|format!("direct feed open:{}",e))?),
        None => None,
    };
    let ws = match ws_path {
        Some(p) => Some(Connection::open_with_flags(p, rusqlite::OpenFlags::SQLITE_OPEN_READ_ONLY).map_err(|e|format!("ws book open:{}",e))?),
        None => None,
    };
    let enrolled:i64 = if let Some(s)=meta_get(&conn,"enrolled_ms"){s.parse().unwrap_or(now_ms())} else {let n=now_ms(); meta_set(&conn,"enrolled_ms",&n.to_string()).map_err(|e|e.to_string())?;n};
    if meta_get(&conn,"last_obs_id").is_none(){
        let m:i64=v5.query_row("SELECT COALESCE(MAX(id),0) FROM observations",[],|r|r.get(0)).unwrap_or(0);
        meta_set(&conn,"last_obs_id",&m.to_string()).map_err(|e|e.to_string())?;
    }
    if meta_get(&conn,"last_direct_id").is_none(){
        let m = direct.as_ref().map(|d| d.query_row("SELECT COALESCE(MAX(id),0) FROM observations", [], |r| r.get::<_,i64>(0)).unwrap_or(0)).unwrap_or(0);
        meta_set(&conn,"last_direct_id",&m.to_string()).map_err(|e|e.to_string())?;
    }
    let client=Client::builder().user_agent("polyquant/v6-paper").timeout(Duration::from_secs(12)).build().map_err(|e|e.to_string())?;
    let mut last_settle=0i64; let mut last_error=String::new(); let mut last_state=0i64;
    // v26: the loop runs at 100ms. Re-reading and re-parsing the 65KB
    // selection.json and rewriting six meta rows on every tick burned ~75% of
    // a CPU core. Parse the roster once per second; within that second the
    // cached sets are used exactly as returned from the last successful parse.
    let mut roster_cache: Option<(HashSet<String>, HashSet<String>, i64, String)> = None; let mut roster_at=0i64;
    let mut roster_error_persist: Option<String> = None;
    loop {
        let now=now_ms(); let mut roster_err:Option<String>=None;
        if roster_cache.is_none() || now>=roster_at+1_000 {
            roster_cache=match get_roster(selection,now) {
                Ok((r,m,u,c))=>{
                    let _=meta_set(&conn,"roster_updated_ms",&u.to_string());
                    let _=meta_set(&conn,"roster_count",&r.len().to_string());
                    let _=meta_set(&conn,"cohort",&c);
                    let mut mw:Vec<String>=m.iter().cloned().collect(); mw.sort(); let _=meta_set(&conn,"model_wallets",&mw.join(","));
                    roster_error_persist=None;
                    Some((r,m,u,c))
                },
                Err(e)=>{ if e!=last_error {log_error(&conn,&format!("roster: {}",e)); last_error=e.clone();} roster_error_persist=Some(e); None }
            };
            roster_at=now;
        }
        if roster_err.is_none() { if let Some(e)=roster_error_persist.as_ref() { roster_err=Some(e.clone()); } }
        match roster_cache.clone() {
            Some((roster,models,updated,cohort))=>{
                let last_obs:i64=meta_get(&conn,"last_obs_id").and_then(|s|s.parse().ok()).unwrap_or(0);
                let obs=match read_v5(&v5,last_obs,enrolled){Ok(v)=>v,Err(e)=>{roster_err=Some(format!("v5:{}",e));Vec::new()}};
                for o in obs {
                    if roster.contains(&o.wallet) {
                        let _=watch_signal(&conn,&o.token,&o.condition,&o.source,now);
                        let ident=format!("{}|{}|{}|{}|{}|{}|{}",o.tx,o.wallet,o.token,o.side,o.ts_ms, (parse_units(&o.price).unwrap_or(0)+500)/1000, (parse_units(&o.size).unwrap_or(0)+500)/1000);
                        let mut pools:Vec<&str>=match o.source.as_str(){"wallet"=>vec!["api","fastest"],"chain"=>vec!["chain","fastest","chain_low","chain_big"],_=>vec![]};
                        if models.contains(&o.wallet) && !pools.is_empty() { pools.push(MODEL_POOL); }
                        for pool in pools {
                            let a=Attempt{pool:pool.to_string(),source:o.source.clone(),obs_id:o.id,ident:ident.clone(),wallet:o.wallet.clone(),condition:o.condition.clone(),token:o.token.clone(),tx:o.tx.clone(),price:o.price.clone(),size:o.size.clone(),ts_ms:o.ts_ms,seen_ms:o.seen_ms,ingest_ms:now,side:o.side.clone()};
                            match queue_attempt(&conn,&a) { Ok(true)=>{}, Ok(false)=>{ if let Err(e)=attempt(&conn,&client,ws.as_ref(),&v5,direct.as_ref(),&a,enrolled){let _=log_error(&conn,&format!("attempt {}: {}",pool,e));} }, Err(e)=>log_error(&conn,&format!("queue {}: {}",pool,e)) }
                        }
                    }
                    let _=meta_set(&conn,"last_obs_id",&o.id.to_string());
                }
                if let Some(direct_db)=direct.as_ref() {
                    let last_direct:i64=meta_get(&conn,"last_direct_id").and_then(|s|s.parse().ok()).unwrap_or(0);
                    match read_v5(direct_db,last_direct,enrolled) {
                        Ok(obs) => for o in obs {
                            if roster.contains(&o.wallet) {
                                let _=watch_signal(&conn,&o.token,&o.condition,"direct",now);
                                let ident=format!("{}|{}|{}|{}|{}|{}|{}",o.tx,o.wallet,o.token,o.side,o.ts_ms, (parse_units(&o.price).unwrap_or(0)+500)/1000, (parse_units(&o.size).unwrap_or(0)+500)/1000);
                                let a=Attempt{pool:"direct".to_string(),source:o.source.clone(),obs_id:o.id,ident,wallet:o.wallet.clone(),condition:o.condition.clone(),token:o.token.clone(),tx:o.tx.clone(),price:o.price.clone(),size:o.size.clone(),ts_ms:o.ts_ms,seen_ms:o.seen_ms,ingest_ms:now,side:o.side.clone()};
                                match queue_attempt(&conn,&a) { Ok(true)=>{}, Ok(false)=>{ if let Err(e)=attempt(&conn,&client,ws.as_ref(),&v5,direct.as_ref(),&a,enrolled){let _=log_error(&conn,&format!("attempt direct: {}",e));} }, Err(e)=>log_error(&conn,&format!("queue direct: {}",e)) }
                                let mut fa=a.clone(); fa.pool="fastest".to_string();
                                match queue_attempt(&conn,&fa) { Ok(true)=>{}, Ok(false)=>{ if let Err(e)=attempt(&conn,&client,ws.as_ref(),&v5,direct.as_ref(),&fa,enrolled){let _=log_error(&conn,&format!("attempt direct fastest: {}",e));} }, Err(e)=>log_error(&conn,&format!("queue direct fastest: {}",e)) }
                            }
                            let _=meta_set(&conn,"last_direct_id",&o.id.to_string());
                        },
                        Err(e)=>log_error(&conn,&format!("direct feed: {}",e)),
                    }
                }
            },
            None=>{}
        };
        let due_attempts:Vec<(i64,String)> = conn.prepare("SELECT id,attempt FROM gate_queue WHERE due_ms<=? ORDER BY due_ms,id LIMIT 200").and_then(|mut s|{let r=s.query_map([now_ms()],|r|Ok((r.get::<_,i64>(0)?,r.get::<_,String>(1)?)));Ok(r?.filter_map(Result::ok).collect())}).unwrap_or_default();
        for (qid,js) in due_attempts {
            let Some(a)=serde_json::from_str::<Value>(&js).ok().as_ref().and_then(attempt_from_json) else {let _=conn.execute("DELETE FROM gate_queue WHERE id=?",[qid]);continue};
            let res=attempt(&conn,&client,ws.as_ref(),&v5,direct.as_ref(),&a,enrolled);
            // Delete only after attempt returns; a crash before this leaves the
            // queued attempt retryable, and attempt's ident claim prevents a
            // second quote once processing was recorded.
            let _=conn.execute("DELETE FROM gate_queue WHERE id=?",[qid]);
            if let Err(e)=res {let _=log_error(&conn,&format!("attempt queued {}: {}",a.pool,e));}
        }
        if now>=last_settle + 60_000 || once {
            match settle_pending(&conn,&client){Ok(_)=>{} Err(e)=>log_error(&conn,&format!("settle: {}",e))}
            let marks=mark_pending(&conn,&client,ws.as_ref());
            let _=meta_set(&conn,"mark_updated_ms",&now_ms().to_string());
            let _=meta_set(&conn,"mark_count",&marks.unwrap_or(0).to_string());
            last_settle=now;
        }
        // The poll loop is now 100ms, but rebuilding the 340KB state JSON runs
        // thousands of JSON-extract aggregations. Keep the observable state
        // fresh at 1s cadence and spend the rest of the wall time polling
        // sources and due attempts.
        // state_json rebuild is ~0.6s of SQLite JSON aggregation. It is
        // display-only, so run it every 3s instead of blocking the source poll
        // loop: attempts are synchronously executed and never wait for state.
        if now>=last_state+3_000 || once {
            let last_obs:i64=meta_get(&conn,"last_obs_id").and_then(|s|s.parse().ok()).unwrap_or(0);
            if let Ok(st)=state_json(&conn,enrolled,last_obs,roster_err.as_deref(),root) { let _=write_state(root,&st);
                let last_health:i64=meta_get(&conn,"last_health_ms").and_then(|s|s.parse().ok()).unwrap_or(0);
                if now>=last_health+60_000 { let _=sample_health(&conn,&st,now); let _=meta_set(&conn,"last_health_ms",&now.to_string()); }
            }
            last_state=now;
        }
        let _=conn.execute("DELETE FROM ws_watch WHERE until_ms < ?",[now-300_000]);
        if once { return Ok(()); }
        thread::sleep(Duration::from_millis(100));
    }
}

fn main()->Result<(),Box<dyn Error>> {
    let args:Vec<String>=std::env::args().collect();
    let mut root=PathBuf::from("data"); let mut v5=PathBuf::from("../v5/data/forward.sqlite");
    let mut selection=PathBuf::from("../v4/data/selection.json"); let mut once=false; let mut direct:Option<PathBuf>=None; let mut ws_path:Option<PathBuf>=None;
    let mut enroll_only=false;
    let mut i=1; while i<args.len() {
        match args[i].as_str() {
            "--root"=>{i+=1;root=PathBuf::from(args.get(i).ok_or("--root needs value")?);}
            "--v5"=>{i+=1;v5=PathBuf::from(args.get(i).ok_or("--v5 needs value")?);}
            "--selection"=>{i+=1;selection=PathBuf::from(args.get(i).ok_or("--selection needs value")?);}
            "--direct-feed"=>{i+=1;direct=Some(PathBuf::from(args.get(i).ok_or("--direct-feed needs value")?));}
            "--ws-books"=>{i+=1;ws_path=Some(PathBuf::from(args.get(i).ok_or("--ws-books needs value")?));}
            "once"=>once=true,
            "--enroll"=>{ enroll_only=true; }
            "review-pending"=>{},
            "run"=>{},
            "serve"=>{
                // Loopback-only read-only JSON status endpoint for the private panel.
                // No POST endpoint, order submission, credentials, or network binding beyond loopback.
                use std::io::{Read, Write};
                use std::net::TcpListener;
                let listener=TcpListener::bind("127.0.0.1:18749")?;
                loop {
                    let (mut s,_)=listener.accept()?;
                    let mut b=[0u8;1024]; let _=s.read(&mut b);
                    let req=String::from_utf8_lossy(&b);
                    let ok=req.starts_with("GET /") && !req.contains("..");
                    let host=req.to_ascii_lowercase();
                    let host_ok=host.contains("host: 127.0.0.1:")||host.contains("host: localhost:");
                    if ok && host_ok {
                        let body=fs::read(root.join("status.json")).unwrap_or_else(|_| b"{}".to_vec());
                        let _=write!(s,"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nCache-Control: no-store\r\nContent-Length: {}\r\nConnection: close\r\n\r\n",body.len());
                        let _=s.write_all(&body);
                    } else {
                        let _=s.write_all(b"HTTP/1.1 404 Not Found\r\nContent-Length: 0\r\nConnection: close\r\n\r\n");
                    }
                }
            }
            other=>return Err(format!("unknown argument {other}").into()),
        } i+=1;
    }
    if enroll_only {
        let conn=Connection::open(root.join("v6.sqlite")).map_err(|e|e.to_string())?;
        init_db(&conn).map_err(|e|e.to_string())?;
        if meta_get(&conn,"enrolled_ms").is_some() { return Err("already enrolled".into()); }
        meta_set(&conn,"enrolled_ms",&now_ms().to_string()).map_err(|e|e.to_string())?;
        return Ok(());
    }
    if args.iter().any(|a|a=="review-pending") {
        let conn=Connection::open(root.join("v6.sqlite")).map_err(|e|e.to_string())?;
        let v5db=Connection::open_with_flags(&v5,rusqlite::OpenFlags::SQLITE_OPEN_READ_ONLY).map_err(|e|e.to_string())?;
        let directdb=match direct.as_ref(){Some(p)=>Some(Connection::open_with_flags(p,rusqlite::OpenFlags::SQLITE_OPEN_READ_ONLY).map_err(|e|e.to_string())?),None=>None};
        let n=revoke_ineligible_pending(&conn,&v5db,directdb.as_ref())?;
        println!("reviewed pending, corrected {}",n);
        return Ok(());
    }
    if let Err(e)=run(&root,&v5,&selection,once,direct.as_deref(),ws_path.as_deref()){ eprintln!("v6 error: {e}"); return Err(e.into()); }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test] fn init_and_order_update() {
        let db=Connection::open_in_memory().unwrap(); init_db(&db).unwrap();
        let a=Attempt{pool:"api".into(),source:"wallet".into(),obs_id:1,ident:"i".into(),wallet:"w".into(),condition:"c".into(),token:"t".into(),tx:"x".into(),price:"0.5".into(),size:"2".into(),ts_ms:1,seen_ms:2,ingest_ms:3,side:"BUY".into()};
        a.record(&db,"processing",None,json!({})).unwrap();
        a.record(&db,"pending",None,json!({"cost_u":5000000000i64})).unwrap();
        let n:i64=db.query_row("SELECT count(*) FROM orders",[],|r|r.get(0)).unwrap(); assert_eq!(n,1);
        assert_eq!(meta_get(&db,"x"),None); meta_set(&db,"x","1").unwrap(); assert_eq!(meta_get(&db,"x"),Some("1".into()));
    }
    #[test] fn cutoff_rejects_replay() {
        assert_eq!(parse_units("0.999999999"),Some(999_999_999));
        let a=json!({"price":"0.5","size":"1"});
        assert_eq!(units_from(&a["price"]),Some(500_000_000));
        assert!(parse_units("1.00001").unwrap()>D);
    }
    #[test] fn best_bid_picks_highest_valid() {
        let b=json!({"bids":[{"price":"0.40","size":"5"},{"price":"0.52","size":"1"},{"price":"1.2","size":"1"}]});
        assert_eq!(best_bid(&b),Some(520_000_000));
        assert_eq!(best_bid(&json!({"bids":[]})),None);
    }
    #[test] fn ws_quote_is_fresh_identity_checked_and_delay_gated() {
        let db=Connection::open_in_memory().unwrap();
        db.execute_batch("CREATE TABLE books(token TEXT,condition TEXT,body TEXT,epoch TEXT,seq INTEGER,updated_ms INTEGER,valid INTEGER)").unwrap();
        db.execute("INSERT INTO books VALUES('t','c',?, 'ep',4,2000,1)",[json!({"asset_id":"t","market":"c","timestamp":"1500","asks":[{"price":"0.5","size":"9"}],"bids":[]}).to_string()]).unwrap();
        assert!(quote_from_ws(&db,"t","c",2500,0,5_000).is_ok());
        assert_eq!(quote_from_ws(&db,"t","c",2500,2500,5_000).unwrap_err(),"ws_pre_delay");
        assert_eq!(quote_from_ws(&db,"t","c",8000,0,5_000).unwrap_err(),"ws_stale");
        assert_eq!(quote_from_ws(&db,"wrong","c",2500,0,5_000).unwrap_err(),"ws_missing");
        assert!(quote_from_ws(&db,"t","c",20000,0,20_000).is_ok());
    }
    #[test] fn source_batch_sums_once_across_sources_and_five_seconds() {
        let db=Connection::open_in_memory().unwrap();
        db.execute_batch("CREATE TABLE observations(id INTEGER PRIMARY KEY,source TEXT,channel TEXT,stamp INTEGER,body TEXT)").unwrap();
        let add=|src:&str,tx:&str,ts:i64,price:&str,size:&str| {
            let body=json!({"wallet":"0xabc","condition":"c","token":"t","side":"BUY","tx":tx,"ts_ms":ts,"price":price,"size":size,"seen_ms":ts+100}).to_string();
            db.execute("INSERT INTO observations(source,channel,stamp,body) VALUES(?,'rows',?,?)",params![src,ts+100,body.as_str()]).unwrap();
        };
        add("chain","tx1",1000,"0.5","2"); add("wallet","tx1",1000,"0.5","2");
        add("chain","tx2",6001,"0.5","2"); add("chain","tx3",1001,"0.5","50");
        let b=batch_source_usd(&db,None,"0xabc","c","t",1000,10000).unwrap();
        assert_eq!((b.usd,b.n,b.price().unwrap()),(26_000_000_000,2,500_000_000));
        assert_eq!(batch_source_usd(&db,None,"0xabc","c","t",1000,1099).unwrap().usd,0);
        assert_eq!(batch_source_usd(&db,None,"0xabc","c","t",1000,1100).unwrap().usd,1_000_000_000);
        assert!(batch_source_usd(&db,None,"other","c","t",1000,10000).is_ok());
    }
    #[test] fn source_gate_boundaries_are_five_dollars_and_ninety_cents() {
        let under=SourceBatch{usd:5*D-1,shares:10*D,n:1,anchor:1}; assert!(under.usd<STAKE);
        let exact=SourceBatch{usd:5*D,shares:10*D,n:1,anchor:1}; assert!(exact.usd>=STAKE); assert_eq!(exact.price(),Some(500_000_000));
        let edge=SourceBatch{usd:9*D,shares:10*D,n:1,anchor:1}; assert_eq!(edge.price(),Some(MAX_PRICE)); assert!(edge.price().unwrap()>=MAX_PRICE);
        let cheap=SourceBatch{usd:5*D,shares:10*D,n:1,anchor:1}; assert!(cheap.price().unwrap()<MAX_PRICE);
        let a=Attempt{pool:"api".into(),source:"wallet".into(),obs_id:1,ident:"i".into(),wallet:"w".into(),condition:"c".into(),token:"t".into(),tx:"x".into(),price:"0.5".into(),size:"2".into(),ts_ms:1,seen_ms:2,ingest_ms:3,side:"BUY".into()};
        assert_eq!(attempt_from_json(&attempt_to_json(&a)).unwrap().ident,"i");
        assert_eq!(source_floor("api"),5*D); assert_eq!(source_floor("chain"),5*D);
        assert_eq!(source_floor("fastest"),5*D); assert_eq!(source_floor("direct"),5*D);
        assert_eq!(source_floor("chain_low"),LOW_SOURCE_FLOOR);
        assert!(LOW_SOURCE_FLOOR < STAKE);
        assert_eq!(source_floor_reason("chain_low",LOW_SOURCE_FLOOR),None);
        assert_eq!(source_floor_reason("chain_low",LOW_SOURCE_FLOOR-1),Some("source_usd_below_min"));
        assert_eq!(source_floor_reason("chain",LOW_SOURCE_FLOOR),Some("source_usd_below_min"));
        assert_eq!(source_floor_reason("chain",STAKE),None);
    }
    #[test] fn gate_queue_waits_for_five_second_window_then_dedups() {
        let db=Connection::open_in_memory().unwrap(); init_db(&db).unwrap();
        let n=now_ms();
        let a=Attempt{pool:"api".into(),source:"wallet".into(),obs_id:1,ident:"q".into(),wallet:"w".into(),condition:"c".into(),token:"t".into(),tx:"x".into(),price:"0.5".into(),size:"14".into(),ts_ms:n+2000,seen_ms:n+2000,ingest_ms:n,side:"BUY".into()};
        assert!(queue_attempt(&db,&a).unwrap()); assert!(queue_attempt(&db,&a).unwrap());
        let (js,due):(String,i64)=db.query_row("SELECT attempt,due_ms FROM gate_queue",[],|r|Ok((r.get(0)?,r.get(1)?))).unwrap();
        assert_eq!(due,n+7000); assert_eq!(attempt_from_json(&serde_json::from_str::<Value>(&js).unwrap()).unwrap().ident,"q");
        let mut old=a.clone(); old.ident="q2".into(); old.ts_ms=n-5000; old.seen_ms=n-5000;
        assert!(!queue_attempt(&db,&old).unwrap());
    }
    #[test] fn fastest_uses_earliest_visible_source_and_waits_fifteen_seconds() {
        let db=Connection::open_in_memory().unwrap();
        db.execute_batch("CREATE TABLE observations(id INTEGER PRIMARY KEY,source TEXT,channel TEXT,stamp INTEGER,body TEXT); CREATE TABLE gate_queue(id INTEGER PRIMARY KEY AUTOINCREMENT,pool TEXT NOT NULL,ident TEXT NOT NULL,attempt TEXT NOT NULL,due_ms INTEGER NOT NULL,queued_ms INTEGER NOT NULL,UNIQUE(pool,ident));").unwrap();
        let add=|id:i64,src:&str,seen:i64| {
            let body=json!({"wallet":"w","condition":"c","token":"t","side":"BUY","tx":"x","ts_ms":1000,"price":"0.5","size":"2","seen_ms":seen}).to_string();
            db.execute("INSERT INTO observations VALUES(?,?,'rows',?,?)",params![id,src,seen,body]).unwrap();
        };
        add(1,"wallet",12000); add(2,"chain",11000); add(3,"chain",15000);
        let a=Attempt{pool:"fastest".into(),source:"wallet".into(),obs_id:1,ident:"f".into(),wallet:"w".into(),condition:"c".into(),token:"t".into(),tx:"x".into(),price:"0.5".into(),size:"2".into(),ts_ms:1000,seen_ms:12000,ingest_ms:0,side:"BUY".into()};
        let c=fastest_candidate(&db,None,&a,10999).unwrap(); assert!(c.is_none());
        let c=fastest_candidate(&db,None,&a,11000).unwrap().unwrap(); assert_eq!((c.origin.as_str(),c.obs_id,c.seen_ms),("chain",2,11000));
        let c=fastest_candidate(&db,None,&a,12000).unwrap().unwrap(); assert_eq!(c.obs_id,2);
        let mut q=a.clone(); q.ts_ms=now_ms(); q.seen_ms=q.ts_ms;
        assert!(queue_attempt(&db,&q).unwrap());
        let due:i64=db.query_row("SELECT due_ms FROM gate_queue WHERE pool='fastest'",[],|r|r.get(0)).unwrap();
        assert_eq!(due,q.ts_ms+FASTEST_SETTLE_MS);
        let mut other=a.clone(); other.pool="api".into();
        other.ts_ms=q.ts_ms; other.seen_ms=q.ts_ms;
        assert!(queue_attempt(&db,&other).unwrap());
        let due2:i64=db.query_row("SELECT due_ms FROM gate_queue WHERE pool='api'",[],|r|r.get(0)).unwrap();
        assert_eq!(due2,q.ts_ms+5_000);
    }
    #[test] fn ws_watch_registers_signal_token_and_extends_window() {
        let db=Connection::open_in_memory().unwrap(); init_db(&db).unwrap();
        watch_signal(&db,"tok","cond","chain",1000).unwrap();
        let until:i64=db.query_row("SELECT until_ms FROM ws_watch WHERE token='tok'",[],|r|r.get(0)).unwrap();
        assert_eq!(until,1000+WS_WATCH_MS);
        watch_signal(&db,"tok","cond","direct",2000).unwrap();
        let until:i64=db.query_row("SELECT until_ms FROM ws_watch WHERE token='tok'",[],|r|r.get(0)).unwrap();
        assert_eq!(until,2000+WS_WATCH_MS);
        assert_eq!(db.query_row("SELECT COUNT(*) FROM ws_watch",[],|r|r.get::<_,i64>(0)).unwrap(),1);
        watch_signal(&db,"tok","cond","chain",0).unwrap();
        let until:i64=db.query_row("SELECT until_ms FROM ws_watch WHERE token='tok'",[],|r|r.get(0)).unwrap();
        assert_eq!(until,2000+WS_WATCH_MS,"shorter window never shrinks existing watch");
    }
    #[test] fn review_revokes_only_amount_or_price_ineligible_pending() {
        let db=Connection::open_in_memory().unwrap(); init_db(&db).unwrap();
        db.execute_batch("CREATE TABLE observations(id INTEGER PRIMARY KEY,source TEXT,channel TEXT,stamp INTEGER,body TEXT); INSERT INTO observations VALUES(1,'wallet','rows',1100,'{\"wallet\":\"w\",\"condition\":\"c\",\"token\":\"t\",\"side\":\"BUY\",\"tx\":\"x\",\"ts_ms\":1000,\"price\":\"0.5\",\"size\":\"1\",\"seen_ms\":1100}');").unwrap();
        let a=Attempt{pool:"api".into(),source:"wallet".into(),obs_id:1,ident:"i".into(),wallet:"w".into(),condition:"c".into(),token:"t".into(),tx:"x".into(),price:"0.5".into(),size:"1".into(),ts_ms:1000,seen_ms:1100,ingest_ms:1200,side:"BUY".into()};
        a.record(&db,"pending",None,json!({"source_price_u":500_000_000i64,"price_vwap_u":500_000_000i64,"cost_usd":"5.0"})).unwrap();
        assert_eq!(revoke_ineligible_pending(&db,&db,None).unwrap(),1);
        let (st,body):(String,String)=db.query_row("SELECT status,body FROM orders",[],|r|Ok((r.get(0)?,r.get(1)?))).unwrap();
        assert_eq!(st,"rejected"); assert!(body.contains("source_usd_below_min")); assert!(body.contains("review_before_status"));
    }
    #[test] fn parse_and_format_decimal() {
        assert_eq!(parse_units("0.5"),Some(500_000_000));
        assert_eq!(parse_units("0.919999985279"),Some(919_999_985));
        assert_eq!(parse_units("bad"),None); assert_eq!(parse_units("-1"),None);
        assert_eq!(fmt_fixed(500_000_000,6),"0.500000");
    }
    #[test] fn iso_and_fee() {
        assert_eq!(parse_iso_ms("1970-01-01 00:00:01+00"),Some(1000));
        let m=json!({"feesEnabled":true,"feeSchedule":{"takerOnly":true,"exponent":1,"rate":0.05}});
        assert_eq!(fee_rate(&m),Some(50_000_000));
        let q=json!([{"price":"0.50","size":"20"}]);
        let f=compute_fill(&q,500_000_000,50_000_000,STAKE).unwrap();
        assert!((4_999_990_000..=5_000_000_000).contains(&f.cost)); assert!(f.shares>9_000_000_000); assert_eq!(f.fee, f.cost-f.principal);
    }
    #[test] fn chase_and_depth() {
        let q=json!([{"price":"0.53","size":"20"}]); assert!(compute_fill(&q,500_000_000,0,STAKE).is_err());
        let q=json!([{"price":"0.50","size":"0.1"}]); assert_eq!(compute_fill(&q,500_000_000,0,STAKE).unwrap_err(),"insufficient_depth");
        // $1000 stake requires far more depth than the $5 arm normally sees.
        let q=json!([{"price":"0.50","size":"3000"}]); let f=compute_fill(&q,500_000_000,0,HIGH_NOTIONAL_STAKE).unwrap();
        assert!(f.cost >= 999_999_000_000, "cost was {}", f.cost); assert!(f.cost <= HIGH_NOTIONAL_STAKE);
        assert_eq!(f.shares, 2000_000_000_000);
        let shallow=json!([{"price":"0.50","size":"100"}]); assert_eq!(compute_fill(&shallow,500_000_000,0,HIGH_NOTIONAL_STAKE).unwrap_err(),"insufficient_depth");
    }
    #[test] fn unsupported_detail_classifies_closed_inactive_and_segment() {
        assert_eq!(unsupported_detail(&json!({"closed":true})),"market_closed");
        assert_eq!(unsupported_detail(&json!({"closed":false,"active":false})),"market_inactive");
        assert_eq!(unsupported_detail(&json!({"closed":false,"active":true,"acceptingOrders":false})),"not_accepting_orders");
        assert_eq!(unsupported_detail(&json!({"closed":false,"active":true,"acceptingOrders":true,"sportsMarketType":"moneyline","slug":"epl-a-b","tags":[{"slug":"soccer"}]})),"other");
    }
    #[test] fn high_notional_helpers_are_pool_scoped() {
        assert_eq!(stake_for("chain_big"),1000*D); assert_eq!(capital_for("chain_big"),60_000*D);
        assert_eq!(stake_for("chain"),5*D); assert_eq!(capital_for("chain"),300*D);
        assert_eq!(stake_for("chain_low"),5*D); assert_eq!(capital_for("chain_low"),300*D);
        assert_eq!(max_exposure_for("chain"),90*D); assert_eq!(max_exposure_for("chain_big"),18_000*D);
    }
    #[test] fn roster_returns_model_wallet_set() {
        let p=std::env::temp_dir().join("v6-roster-test.json");
        let now=now_ms();
        let v=json!({"updated_ms":now,"control":{"0x1111111111111111111111111111111111111111":{}},"model":{"0xAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA":{}}});
        fs::write(&p,v.to_string()).unwrap();
        let (wallets,models,_,_)=get_roster(&p,now).unwrap();
        assert!(wallets.contains("0x1111111111111111111111111111111111111111"));
        assert!(models.contains("0xaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"));
        assert!(!models.contains("0x1111111111111111111111111111111111111111"));
        let _=fs::remove_file(&p);
    }
    #[test] fn segments_and_state() {
        let m=json!({"conditionId":"c","sportsMarketType":"moneyline","slug":"epl-abc","tags":[{"slug":"soccer"}],"clobTokenIds":["1","2"],"outcomes":["A","B"],"events":[{"id":3,"slug":"epl-abc"}],"closed":false,"active":true,"acceptingOrders":true,"gameStartTime":"1970-01-01 00:10:00+00:00","feesEnabled":false});
        let i=parse_market(&m,"c","1",1000,false).unwrap(); assert_eq!(i.segment,"soccer:moneyline"); assert_eq!(i.fee,0);
        assert!(parse_market(&m,"c","3",1000,false).is_err());
        // v26: Gamma orderMinSize on the same response is the min size used for
        // a fresh WS book, so the warm path no longer needs REST /book.
        let mut m2=m.clone(); m2["orderMinSize"]=json!(5);
        let i2=parse_market(&m2,"c","1",1000,false).unwrap(); assert_eq!(i2.min_order_size,Some(5*D));
        assert_eq!(parse_market(&m,"c","1",1000,false).unwrap().min_order_size,None);
    }
}
