//! Single read-only public market WebSocket probe. No DB, orders, wallet or HTTP APIs.
use std::collections::{BTreeMap, HashMap};
use std::io::Read;
use std::net::TcpStream;
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};
use serde_json::{json, Value};
use tungstenite::{connect, stream::MaybeTlsStream, Message, WebSocket};
use ring::digest::{digest, SHA256};

const URL: &str = "wss://ws-subscriptions-clob.polymarket.com/ws/market";
const SNAPSHOT_WAIT_MS: u64 = 10_000;
const READ_TIMEOUT_MS: u64 = 200;
const PING_EVERY_MS: u64 = 10_000;
const FULL_ROSTER_SHA256: &str = "9d78872960c5a1b0fb6afd51c6d1f0e71b82b2b440a61d859ccb9ab4cbb63899";
const SUBSET_ROSTER_SHA256: &str = "774b338b7e63551d4abf6432788498e9d0c4139a83fabd1ebd7def2ac02edf4c";

fn hex(data: &[u8]) -> String {
    data.iter().map(|b| format!("{b:02x}")).collect()
}

/// Input tokens are frozen, sorted, and their hashes are equal to the already reviewed rosters.
fn verify_frozen_roster(tokens: &[String], full_tokens: &[String]) -> Result<(), String> {
    if tokens.len() != 20 || full_tokens.len() != 80 { return Err("roster sizes".to_string()); }
    let unique = |v: &[String]| {
        let mut s = v.to_vec(); s.sort(); s.dedup(); s.len() == v.len()
    };
    if !unique(tokens) || !unique(full_tokens) || !tokens.iter().all(|t| full_tokens.contains(t)) {
        return Err("roster membership".to_string());
    }
    let mut one = full_tokens.to_vec(); one.sort();
    if hex(digest(&SHA256, one.join("\n").as_bytes()).as_ref()) != FULL_ROSTER_SHA256 { return Err("full roster hash".to_string()); }
    let mut two = tokens.to_vec(); two.sort();
    if hex(digest(&SHA256, two.join("\n").as_bytes()).as_ref()) != SUBSET_ROSTER_SHA256 { return Err("subset roster hash".to_string()); }
    Ok(())
}

fn wall_ms() -> i64 { SystemTime::now().duration_since(UNIX_EPOCH).unwrap_or_default().as_millis() as i64 }

fn parse_ts(v: &Value) -> Option<i64> {
    let ts = match v {
        Value::String(s) if !s.is_empty() && s.len() <= 16 && s.bytes().all(|b| b.is_ascii_digit()) => s.parse::<i64>().ok()?,
        Value::Number(n) => n.as_i64()?,
        _ => return None,
    };
    // Millisecond epoch in [2025-01-01, 2030-01-01); reject seconds/microseconds/garbage.
    if !(1_735_689_600_000..1_893_456_000_000).contains(&ts) { return None; }
    Some(ts)
}

fn opt_i64(v: Option<&Value>) -> Option<i64> {
    match v {
        Some(Value::Number(n)) => n.as_i64(),
        Some(Value::String(s)) if !s.is_empty() && s.len() <= 24 && s.bytes().all(|b| b.is_ascii_digit()) => s.parse().ok(),
        _ => None,
    }
}

fn opt_str(v: Option<&Value>) -> Option<String> {
    v.and_then(Value::as_str).filter(|s| !s.is_empty() && s.len() <= 256).map(str::to_string)
}

#[derive(Default)]
struct Last {
    timestamp: Option<i64>,
    seq: Option<i64>,
    epoch: Option<String>,
    hash: Option<String>,
    book: Option<(Value, Value)>,
}

struct Probe {
    indices: HashMap<String, usize>,
    state: Vec<Last>,
    records: Vec<Value>,
    limit: usize,
    limit_hit: bool,
    limit_exceeded: bool,
    books: usize,
    price_changes: usize,
    unknown: usize,
}

impl Probe {
    fn new(tokens: &[String], limit: usize) -> Self {
        let indices = tokens.iter().enumerate().map(|(i, t)| (t.clone(), i)).collect();
        Self { indices, state: (0..tokens.len()).map(|_| Last::default()).collect(),
               records: Vec::new(), limit, limit_hit: false, limit_exceeded: false, books: 0, price_changes: 0, unknown: 0 }
    }

    fn keep(&mut self, rec: Value) {
        if self.records.len() < self.limit {
            self.records.push(rec);
            self.limit_hit = self.records.len() >= self.limit;
        } else {
            self.limit_exceeded = true;
        }
    }

    fn observe(&mut self, value: &Value, elapsed_ms: u64, received_ms: i64) -> Result<(), String> {
        match value {
            Value::Array(items) => {
                for item in items {
                    if self.limit_hit { self.limit_exceeded = true; break; }
                    self.observe(item, elapsed_ms, received_ms)?;
                }
                Ok(())
            }
            Value::Object(_) => {
                let et = value.get("event_type").and_then(Value::as_str).unwrap_or("");
                match et {
                    "book" => self.book(value, elapsed_ms, received_ms),
                    "price_change" => self.price_change(value, elapsed_ms, received_ms),
                    _ => { self.unknown += 1; Ok(()) }
                }
            }
            _ => Err("message is not object or array".to_string()),
        }
    }

    fn book(&mut self, v: &Value, elapsed_ms: u64, received_ms: i64) -> Result<(), String> {
        let id = v.get("asset_id").and_then(Value::as_str).ok_or("book asset_id")?;
        let ix = *self.indices.get(id).ok_or("book unknown asset")?;
        let ts = parse_ts(v.get("timestamp").ok_or("book timestamp")?).ok_or("book timestamp")?;
        let bids = v.get("bids").filter(|x| x.is_array()).ok_or("book bids")?;
        let asks = v.get("asks").filter(|x| x.is_array()).ok_or("book asks")?;
        let seq = opt_i64(v.get("seq"));
        let epoch = opt_str(v.get("epoch"));
        let hash = opt_str(v.get("hash"));
        let old = &mut self.state[ix];
        let timestamp_changed = old.timestamp.map(|t| t != ts);
        let seq_changed = match (old.seq, seq) { (Some(a), Some(b)) => Some(a != b), _ => None };
        let epoch_changed = match (old.epoch.as_deref(), epoch.as_deref()) { (Some(a), Some(b)) => Some(a != b), _ => None };
        let hash_changed = match (old.hash.as_deref(), hash.as_deref()) { (Some(a), Some(b)) => Some(a != b), _ => None };
        let content_changed = old.book.as_ref().map(|(b, a)| b != bids || a != asks);
        let is_first_book = old.book.is_none();
        old.timestamp = Some(ts);
        if seq.is_some() { old.seq = seq; }
        if epoch.is_some() { old.epoch = epoch; }
        if hash.is_some() { old.hash = hash; }
        old.book = Some((bids.clone(), asks.clone()));
        self.books += 1;
        self.keep(json!({"index": ix, "type": "book", "elapsed_ms": elapsed_ms,
            "received_ms": received_ms, "timestamp": ts, "lag_ms": received_ms - ts,
            "has_seq": seq.is_some(), "seq": seq, "timestamp_changed": timestamp_changed,
            "seq_changed": seq_changed, "epoch_changed": epoch_changed,
            "hash_changed": hash_changed, "book_changed_since_prev_book": content_changed,
            "is_first_book": is_first_book}));
        Ok(())
    }

    fn price_change(&mut self, v: &Value, elapsed_ms: u64, received_ms: i64) -> Result<(), String> {
        let ts = parse_ts(v.get("timestamp").ok_or("price timestamp")?).ok_or("price timestamp")?;
        let changes = v.get("price_changes").filter(|x| x.is_array()).ok_or("price changes")?;
        let changes = changes.as_array().unwrap();
        if changes.is_empty() { return Err("price changes empty".to_string()); }
        let mut groups: BTreeMap<usize, Vec<&Value>> = BTreeMap::new();
        for item in changes {
            let id = item.get("asset_id").and_then(Value::as_str).ok_or("price asset_id")?;
            let ix = *self.indices.get(id).ok_or("price unknown asset")?;
            groups.entry(ix).or_default().push(item);
        }
        self.price_changes += 1;
        for (ix, items) in groups {
            let seqs: Vec<i64> = items.iter().filter_map(|x| opt_i64(x.get("seq"))).collect();
            let seq = seqs.first().copied();
            let seq_last = seqs.last().copied();
            let any_epoch = items.iter().any(|x| opt_str(x.get("epoch")).is_some());
            let old = &mut self.state[ix];
            let timestamp_changed = old.timestamp.map(|t| t != ts);
            let seq_changed = match (old.seq, seq_last) { (Some(a), Some(b)) => Some(a != b), _ => None };
            let epoch_changed = match (old.epoch.as_deref(), items.iter().find_map(|x| opt_str(x.get("epoch"))).as_deref()) {
                (Some(a), Some(b)) => Some(a != b), _ => None };
            old.timestamp = Some(ts);
            if seq_last.is_some() { old.seq = seq_last; }
            if let Some(e) = items.iter().find_map(|x| opt_str(x.get("epoch"))) { old.epoch = Some(e); }
            self.keep(json!({"index": ix, "type": "price_change", "elapsed_ms": elapsed_ms,
                "received_ms": received_ms, "timestamp": ts, "lag_ms": received_ms - ts,
                "has_seq": !seqs.is_empty(), "seq": seq, "seq_last": seq_last,
                "price_change_items": items.len(), "has_epoch": any_epoch,
                "timestamp_changed": timestamp_changed, "seq_changed": seq_changed,
                "epoch_changed": epoch_changed}));
            if self.limit_hit { break; }
        }
        Ok(())
    }
}

fn set_timeout(ws: &mut WebSocket<MaybeTlsStream<TcpStream>>) -> Result<(), String> {
    let d = Some(Duration::from_millis(READ_TIMEOUT_MS));
    match ws.get_mut() {
        MaybeTlsStream::Plain(s) => s.set_read_timeout(d).map_err(|_| "plain timeout".to_string()),
        MaybeTlsStream::Rustls(s) => s.sock.set_read_timeout(d).map_err(|_| "tls timeout".to_string()),
        _ => Err("unsupported transport".to_string()),
    }
}

fn run_probe(tokens: Vec<String>, seconds: u64, max_events: usize) -> Value {
    let mut result = json!({"protocol": "ladder-ws-v1", "tokens": tokens.len(),
        "seconds": seconds, "max_events": max_events, "connected": false, "subscribed": false});
    let (mut ws, _) = match connect(URL) {
        Ok(x) => x,
        Err(_) => { result["error"] = json!("connect failed"); return result; }
    };
    result["connected"] = json!(true);
    if set_timeout(&mut ws).is_err() { result["error"] = json!("unsupported transport"); return result; }
    let subscribe = json!({"assets_ids": tokens, "type": "market", "initial_dump": true, "level": 2, "custom_feature_enabled": false});
    if ws.send(Message::text(subscribe.to_string())).is_err() { result["error"] = json!("subscribe send failed"); return result; }
    let start = Instant::now(); let start_wall = wall_ms();
    result["started_ms"] = json!(start_wall);
    result["subscribed"] = json!(true);
    let mut probe = Probe::new(&tokens, max_events);
    let mut ws_pings = 0u64; let mut ws_pongs = 0u64; let mut text_heartbeats = 0u64; let mut pongs_sent = 0u64;
    let mut last_ping = Instant::now();
    let mut ended = "duration"; let mut error: Option<String> = None;
    let deadline = start + Duration::from_secs(seconds);
    let snapshot_deadline = start + Duration::from_millis(SNAPSHOT_WAIT_MS);
    loop {
        if Instant::now() >= deadline { break; }
        if probe.books == 0 && Instant::now() >= snapshot_deadline {
            ended = "snapshot_timeout"; error = Some("no_book_within_10s".to_string()); break;
        }
        if last_ping.elapsed() >= Duration::from_millis(PING_EVERY_MS) {
            if ws.send(Message::text("PING")).is_err() || ws.flush().is_err() { ended = "error"; error = Some("ping send failed".to_string()); break; }
            last_ping = Instant::now();
        }
        let message = match ws.read() {
            Ok(m) => m,
            Err(tungstenite::Error::Io(e)) if matches!(e.kind(), std::io::ErrorKind::WouldBlock | std::io::ErrorKind::TimedOut) => continue,
            Err(_) => { ended = "error"; error = Some("websocket read failed".to_string()); break; }
        };
        match message {
            Message::Text(t) => {
                let s = t.as_str().trim();
                if s == "PING" { if ws.send(Message::text("PONG")).is_err() { ended = "error"; error = Some("pong send failed".to_string()); break; } pongs_sent += 1; continue; }
                if s == "PONG" { text_heartbeats += 1; continue; }
                let received = wall_ms();
                let v: Value = match serde_json::from_str(s) { Ok(v) => v, Err(_) => { ended = "error"; error = Some("invalid json event".to_string()); break; } };
                if let Err(_) = probe.observe(&v, start.elapsed().as_millis() as u64, received) { ended = "error"; error = Some("invalid event envelope".to_string()); break; }
                if probe.limit_hit { ended = "record_limit"; break; }
            }
            Message::Ping(p) => { if ws.send(Message::Pong(p)).is_err() { ended = "error"; error = Some("ws pong send failed".to_string()); break; } ws_pings += 1; }
            Message::Pong(_) => ws_pongs += 1,
            Message::Close(_) => { ended = "error"; error = Some("server closed connection".to_string()); break; }
            _ => {}
        }
    }
    let _ = ws.close(None); let _ = ws.flush();
    result["ended_by"] = json!(ended);
    if let Some(e) = error { result["error"] = json!(e); }
    result["completed_ms"] = json!(wall_ms());
    result["duration_ms"] = json!(start.elapsed().as_millis() as u64);
    result["books"] = json!(probe.books); result["price_change_messages"] = json!(probe.price_changes);
    result["unknown_events"] = json!(probe.unknown);
    result["ws_pings"] = json!(ws_pings); result["ws_pongs"] = json!(ws_pongs);
    result["text_heartbeats"] = json!(text_heartbeats); result["pongs_sent"] = json!(pongs_sent);
    result["records"] = json!(probe.records);
    result
}

fn main() {
    let mut text = String::new();
    if std::io::stdin().read_to_string(&mut text).is_err() { std::process::exit(2); }
    let input: Value = match serde_json::from_str(&text) { Ok(x) => x, Err(_) => std::process::exit(2) };
    fn string_list(input: &Value, key: &str, n: usize) -> Vec<String> {
        let a = match input.get(key).and_then(Value::as_array) { Some(a) => a, None => std::process::exit(2) };
        if a.len() != n || !a.iter().all(Value::is_string) { std::process::exit(2); }
        a.iter().map(|x| x.as_str().unwrap().to_string()).collect()
    }
    let tokens = string_list(&input, "tokens", 20);
    let full_tokens = string_list(&input, "full_tokens", 80);
    if verify_frozen_roster(&tokens, &full_tokens).is_err() { std::process::exit(2); }
    let seconds = input.get("seconds").and_then(Value::as_u64).unwrap_or(60).min(60);
    let max_events = input.get("max_events").and_then(Value::as_u64).unwrap_or(1000).min(1000) as usize;
    println!("{}", run_probe(tokens, seconds, max_events));
}

#[cfg(test)]
mod tests {
    use super::*;

    fn ts() -> String { "1800000000000".to_string() }
    fn tokens() -> Vec<String> { (0..20).map(|i| format!("tok{i}")).collect() }

    fn book_msg(t: &str, stamp: &str, hash: &str) -> Value {
        json!({"event_type":"book","asset_id":t,"market":"m","timestamp":stamp,"seq":4,"epoch":"e1",
              "hash":hash,"bids":[{"price":"0.4","size":"10"}],"asks":[{"price":"0.6","size":"10"}]})
    }

    #[test]
    fn book_tracks_timestamp_seq_and_content_between_observations() {
        let mut p = Probe::new(&tokens(), 100);
        p.observe(&book_msg("tok0", &ts(), "h1"), 10, 1800000000100).unwrap();
        assert_eq!(p.records[0]["timestamp_changed"], Value::Null);
        assert_eq!(p.records[0]["lag_ms"], 100);
        p.observe(&book_msg("tok0", &ts(), "h1"), 20, 1800000000200).unwrap();
        assert_eq!(p.records[1]["timestamp_changed"], json!(false));
        assert_eq!(p.records[1]["book_changed_since_prev_book"], json!(false));
        let changed = json!({"event_type":"book","asset_id":"tok0","market":"m","timestamp":"1800000000500",
            "seq":5,"epoch":"e1","hash":"h2","bids":[{"price":"0.4","size":"20"}],"asks":[]});
        p.observe(&changed, 30, 1800000000700).unwrap();
        assert_eq!(p.records[2]["timestamp_changed"], json!(true));
        assert_eq!(p.records[2]["seq_changed"], json!(true));
        assert_eq!(p.records[2]["book_changed_since_prev_book"], json!(true));
    }

    #[test]
    fn price_change_is_counted_per_asset_without_storing_quotes() {
        let mut p = Probe::new(&tokens(), 100);
        p.observe(&book_msg("tok1", &ts(), "h"), 1, 1800000000100).unwrap();
        let ev = json!({"event_type":"price_change","market":"m","timestamp":"1800000000200",
            "price_changes":[{"asset_id":"tok1","price":"0.5","size":"3","side":"BUY","hash":"x","seq":8},
                             {"asset_id":"tok1","price":"0.5","size":"3","side":"SELL","hash":"x","seq":9}]});
        p.observe(&ev, 20, 1800000000250).unwrap();
        assert_eq!(p.records.len(), 2); assert_eq!(p.records[1]["price_change_items"], 2);
        assert_eq!(p.records[1]["seq"], 8); assert_eq!(p.records[1]["seq_last"], 9);
        assert_eq!(p.records[1]["timestamp_changed"], json!(true));
        assert!(!p.records[1].to_string().contains("0.5"));
        assert_eq!(p.records[1]["index"], 1);
    }

    #[test]
    fn arrays_unknown_events_and_record_limit_are_bounded() {
        let mut p = Probe::new(&tokens(), 2);
        p.observe(&json!([book_msg("tok0", &ts(), "h"), book_msg("tok1", &ts(), "h"), {"event_type":"tick_size_change"}]), 5, 1800000000100).unwrap();
        assert_eq!(p.records.len(), 2); assert!(p.limit_hit); assert!(p.limit_exceeded);
        // The array stops at the record cap; following items are not inspected.
        assert_eq!(p.unknown, 0);
        let mut exact = Probe::new(&tokens(), 1);
        exact.observe(&book_msg("tok0", &ts(), "h"), 5, 1800000000100).unwrap();
        assert!(exact.limit_hit); assert!(!exact.limit_exceeded);
        assert_eq!(p.records[0]["type"], "book");
        let mut q = Probe::new(&tokens(), 10);
        q.observe(&json!([{"event_type":"some_other"}, book_msg("tok0", &ts(), "h")]), 5, 1800000000100).unwrap();
        assert_eq!(q.unknown, 1); assert_eq!(q.books, 1); assert_eq!(q.records.len(), 1);
    }

    #[test]
    fn roster_hash_gate_rejects_any_other_tokens_before_connection() {
        let mut full: Vec<String> = (0..80).map(|i| format!("tok{i}")).collect();
        let sub: Vec<String> = full[..20].to_vec();
        let h = |xs: &Vec<String>| { let mut v = xs.clone(); v.sort(); hex(digest(&SHA256, v.join("\n").as_bytes()).as_ref()) };
        // Synthetic expected constants prove no arbitrary list is accepted; real
        // frozen-hash equality is tested by the execution wrapper with real roster.
        assert_eq!(verify_frozen_roster(&sub, &full).is_err(), true);
        let wrong: Vec<String> = full[1..21].to_vec();
        assert!(verify_frozen_roster(&wrong, &full).is_err());
        assert!(verify_frozen_roster(&sub, &full[..79]).is_err());
        assert_eq!(h(&sub).len(), 64);
    }

    #[test]
    fn malformed_and_out_of_roster_events_are_rejected() {
        let mut p = Probe::new(&tokens(), 100);
        assert!(p.observe(&json!({"event_type":"book","asset_id":"tok0"}), 1, 1).is_err());
        assert!(p.observe(&json!({"event_type":"book","asset_id":"not-ours","timestamp":"1800000000000","bids":[],"asks":[]}), 1, 1).is_err());
        assert!(p.observe(&json!({"event_type":"price_change","timestamp":"1800000000000","price_changes":[]}), 1, 1).is_err());
    }

    #[test]
    fn same_timestamp_on_price_change_is_not_marked_changed() {
        let mut p = Probe::new(&tokens(), 100);
        p.observe(&book_msg("tok0", &ts(), "h"), 1, 1800000000100).unwrap();
        let ev = json!({"event_type":"price_change","timestamp":&ts(),"price_changes":[
             {"asset_id":"tok0","price":"0.5","size":"3","side":"BUY","hash":"x","seq":8}]});
        p.observe(&ev, 2, 1800000000300).unwrap();
        assert_eq!(p.records[1]["timestamp_changed"], json!(false));
    }
}
