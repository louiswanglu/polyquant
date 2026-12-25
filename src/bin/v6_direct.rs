use reqwest::blocking::Client;
use rusqlite::{params, Connection};
use serde_json::{json, Value};
use std::collections::HashSet;
use std::fs;
use std::path::Path;
use std::thread;
use std::time::{Duration, SystemTime, UNIX_EPOCH};

type R<T> = Result<T, Box<dyn std::error::Error>>;
const RPC: &str = "https://polygon-bor-rpc.publicnode.com";
const EXCHANGE: &str = "0xe3333700ca9d93003f00f0f71f8515005f6c00aa";
const MATCH: &str = "0x174b3811690657c217184f89418266767c87e4805d09680c39fc9c031c0cab7c";
const D: i64 = 1_000_000_000;

fn now_ms() -> i64 { SystemTime::now().duration_since(UNIX_EPOCH).unwrap().as_millis() as i64 }
fn hex_u63(s: &str) -> Option<u64> { u64::from_str_radix(s.trim_start_matches("0x"), 16).ok() }
fn topic_wallet(v: &str) -> Option<String> { let x = v.trim_start_matches("0x").to_lowercase(); if x.len() != 64 { return None; } Some(format!("0x{}", &x[24..])) }
fn word_u128(s: &str) -> Option<u128> { u128::from_str_radix(s.trim_start_matches("0x"), 16).ok() }
fn hex_u256_dec(s: &str) -> Option<String> {
    if s.len()!=64 || !s.bytes().all(|c| c.is_ascii_hexdigit()) { return None; }
    let mut digits: Vec<u8>=vec![0];
    for c in s.bytes() {
        let v=(c as char).to_digit(16)? as u8;
        let mut carry=v as u16;
        for d in digits.iter_mut() { let x=(*d as u16)*16+carry; *d=(x%10) as u8; carry=x/10; }
        while carry>0 { digits.push((carry%10) as u8); carry/=10; }
    }
    while digits.len()>1 && *digits.last().unwrap()==0 { digits.pop(); }
    Some(digits.iter().rev().map(|d| char::from(b'0'+d)).collect())
}
fn dec_fmt(num: u128, den: u128) -> Option<String> {
    if den == 0 { return None; }
    let mut whole = num / den;
    let mut rem = num % den;
    let mut out = String::new();
    for _ in 0..18 { rem *= 10; out.push(char::from_digit((rem / den) as u32, 10)?); rem %= den; }
    Some(if out.trim_end_matches('0').is_empty() { format!("{}", whole) } else { format!("{}.{}", whole, out.trim_end_matches('0')) })
}
fn rpc(client: &Client, id: u64, method: &str, params: Value) -> Result<Value, String> {
    let body = json!({"jsonrpc":"2.0","id":id,"method":method,"params":params});
    let response = client.post(RPC).header("content-type","application/json").body(body.to_string()).send().map_err(|e| e.to_string())?.error_for_status().map_err(|e| e.to_string())?;
    let v: Value = serde_json::from_str(&response.text().map_err(|e| e.to_string())?).map_err(|e| e.to_string())?;
    if v.get("error").is_some() || v["id"] != json!(id) { return Err(format!("rpc error {method}")); }
    v.get("result").cloned().ok_or_else(|| format!("missing result {method}"))
}

// One JSON-RPC batch replaces one HTTP round-trip per block header. The
// public endpoint accepts batched eth_getBlockByNumber, and the returned
// headers still get the same parent-hash, timestamp and checkpoint checks.
fn parse_batch(v: &Value, start: u64, end: u64) -> Result<Vec<(u64,String,String,i64)>,String> {
    let arr = v.as_array().ok_or("batch not array")?;
    if arr.len() != (end-start+1) as usize { return Err("batch size mismatch".into()); }
    let mut headers = Vec::new();
    for h in start..=end {
        let r = arr.iter().find(|x| x["id"] == json!(h)).ok_or("batch item missing")?;
        if r.get("error").is_some() { return Err(format!("rpc error header {h}")); }
        let b = &r["result"];
        let hash = b["hash"].as_str().ok_or("block hash")?.to_string();
        let parent = b["parentHash"].as_str().unwrap_or("").to_string();
        let ts = hex_u63(b["timestamp"].as_str().ok_or("timestamp")?).ok_or("timestamp")? as i64;
        if ts <= 0 { return Err("bad block timestamp".into()); }
        headers.push((h,hash,parent,ts));
    }
    Ok(headers)
}

fn batch_headers(client: &Client, start: u64, end: u64) -> Result<Vec<(u64,String,String,i64)>,String> {
    let mut reqs = Vec::new();
    for h in start..=end { reqs.push(json!({"jsonrpc":"2.0","id":h,"method":"eth_getBlockByNumber","params":[format!("0x{:x}",h),false]})); }
    let response = client.post(RPC).header("content-type","application/json").body(Value::Array(reqs).to_string())
        .send().map_err(|e| e.to_string())?.error_for_status().map_err(|e| e.to_string())?;
    let v: Value = serde_json::from_str(&response.text().map_err(|e| e.to_string())?).map_err(|e| e.to_string())?;
    parse_batch(&v, start, end)
}

// Confirmation depth for the direct feed. Was 3 blocks (~4.5s at 1.5s/block).
// v26 uses 1 block: the parent-hash chain and the persisted checkpoint are
// still checked exactly as before, so a reorg is refused (fail-closed, never
// guessed). The trade-off is that a depth-1 reorg now has to be reconciled.
const CONFIRM_BLOCKS: u64 = 1;
fn safe_tip(latest: u64) -> u64 { latest.saturating_sub(CONFIRM_BLOCKS) }

fn init(db: &Connection) -> rusqlite::Result<()> {
    db.execute_batch("PRAGMA journal_mode=WAL; CREATE TABLE IF NOT EXISTS observations(id INTEGER PRIMARY KEY AUTOINCREMENT, source TEXT, channel TEXT, stamp INTEGER, body TEXT); CREATE INDEX IF NOT EXISTS obs_stamp ON observations(stamp); CREATE TABLE IF NOT EXISTS meta(k TEXT PRIMARY KEY, v TEXT NOT NULL);")?;
    db.execute_batch("CREATE TABLE IF NOT EXISTS timing_only(tx TEXT,idx INTEGER,stamp INTEGER,body TEXT NOT NULL,PRIMARY KEY(tx,idx));
        CREATE INDEX IF NOT EXISTS timing_stamp ON timing_only(stamp);")?;
    db.execute("INSERT OR IGNORE INTO meta(k,v) VALUES('timing_start',?)",[now_ms().to_string()])?;
    Ok(())
}
fn meta_get(db: &Connection, k: &str) -> Option<String> { db.query_row("SELECT v FROM meta WHERE k=?", [k], |r| r.get(0)).ok() }
fn meta_set(db: &Connection, k: &str, v: &str) -> rusqlite::Result<()> { db.execute("INSERT INTO meta VALUES(?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v", params![k,v])?; Ok(()) }

fn roster(path: &Path, now: i64) -> Result<HashSet<String>, String> {
    let v: Value = serde_json::from_str(&fs::read_to_string(path).map_err(|e| e.to_string())?).map_err(|e| e.to_string())?;
    let updated=v["updated_ms"].as_i64().ok_or("missing roster time")?;
    if now-updated > 900_000 || v["stale"].as_bool()==Some(true) { return Err("stale roster".into()); }
    let mut s=HashSet::new();
    for k in ["control","model"] { if let Some(m)=v[k].as_object() { for w in m.keys() { let w=w.to_lowercase(); if w.len()==42 && w.starts_with("0x") { s.insert(w); } } } }
    if s.is_empty() { return Err("empty roster".into()); }
    Ok(s)
}

// Only the original pre-warmed route may publish observations. A cached match is timing-only.
fn map_token(db:&Connection,token:&str,ts:i64)->Option<(String,Option<i64>)>{
    let mut st=db.prepare_cached("SELECT DISTINCT condition FROM v5b_targets WHERE token=? LIMIT 2").ok()?;
    let mut rows=st.query([token]).ok()?;
    if let Some(row)=rows.next().ok()?{
        let condition:String=row.get(0).ok()?;
        if rows.next().ok()?.is_some(){return None}
        return Some((condition,None))
    }
    let (id,resolved):(String,i64)=db.query_row("SELECT condition,resolved FROM unresolved WHERE token=? AND resolved BETWEEN ? AND ?",
        params![token,ts-86_400_000,ts-1],|r|Ok((r.get(0)?,r.get(1)?))).ok()?;
    if id.len()!=66 || !id.starts_with("0x") || !id[2..].bytes().all(|c|c.is_ascii_hexdigit()){return None}
    Some((id.to_ascii_lowercase(),Some(resolved)))
}

fn store_timing(db:&Connection,row:&Value)->rusqlite::Result<usize>{
    let (Some(tx),Some(idx),Some(stamp))=(row["tx"].as_str(),row["idx"].as_i64(),row["seen_ms"].as_i64()) else{return Ok(0)};
    if tx.is_empty()||idx<0||row["side"]!="BUY"{return Ok(0)}
    let written=db.execute("INSERT OR IGNORE INTO timing_only(tx,idx,stamp,body) VALUES(?,?,?,?)",params![tx.to_ascii_lowercase(),idx,stamp,row.to_string()])?;
    db.execute("DELETE FROM timing_only WHERE stamp<?",[stamp-24*3600000])?;
    Ok(written)
}

fn decode_log(log: &Value, block_hash: &str, block_ts: i64, db: &Connection) -> Option<Value> {
    let topics=log["topics"].as_array()?; if topics.len()!=3 { return None; }
    if topics[0].as_str()? != MATCH { return None; }
    let wallet=topic_wallet(topics[2].as_str()?)?;
    let data=log["data"].as_str()?;
    if !data.starts_with("0x") || data.len()!=258 { return None; }
    let side=u32::from_str_radix(&data[2..66],16).ok()?;
    if side>1 { return None; }
    let token=hex_u256_dec(&data[66..130])?;
    let maker=u128::from_str_radix(&data[130..194],16).ok()?;
    let taker=u128::from_str_radix(&data[194..258],16).ok()?;
    if token=="0" || maker==0 || taker==0 { return None; }
    let (cash,qty)=if side==0 {(maker,taker)} else {(taker,maker)};
    if cash>qty { return None; }
    let price=dec_fmt(cash,qty)?; let size=dec_fmt(qty,1_000_000)?;
    let tx=log["transactionHash"].as_str()?.to_string();
    let ts=block_ts.checked_mul(1000)?;
    let (condition,cached)=map_token(db,&token,ts)?;
    let mut row=json!({"wallet":wallet,"condition":condition,"token":token,"side":if side==0 {"BUY"} else {"SELL"},"price":price,"size":size,"tx":tx,"idx":log["logIndex"].as_str().and_then(hex_u63),"ts_ms":ts,"seen_ms":now_ms(),"block_hash":block_hash,"height":log["blockNumber"].as_str().and_then(hex_u63),"source":"v6-direct"});
    if let Some(resolved)=cached {row["timing_resolved_ms"]=json!(resolved);}
    Some(row)
}

fn one_batch(client: &Client, db: &Connection, roster: &HashSet<String>, markets: &Connection) -> Result<(usize,usize,usize),String> {
    let latest=hex_u63(rpc(client,1,"eth_blockNumber",json!([]))?.as_str().ok_or("block number")?).ok_or("block number")?;
    if latest<2 { return Ok((0,0,0)); }
    let safe=safe_tip(latest);
    let prev=meta_get(db,"height").and_then(|s|s.parse::<u64>().ok());
    let start=match prev { Some(h)=>h+1, None=>safe.saturating_sub(3).max(1) };
    if start>safe { return Ok((0,0,0)); }
    let end=safe.min(start+3);
    let mut inserted=0;
    let mut scanned=0usize;
    let headers=batch_headers(client,start,end)?;
    for i in 1..headers.len() { if headers[i].2 != headers[i-1].1 { return Err("broken block chain".into()); } }
    if let Some(prevhash)=meta_get(db,"hash") { if headers[0].2 != prevhash { return Err("checkpoint mismatch".into()); } }
    let logs=rpc(client, 77,"eth_getLogs",json!([{"address":EXCHANGE,"topics":[MATCH],"fromBlock":format!("0x{:x}",start),"toBlock":format!("0x{:x}",end)}]))?;
    let logs=logs.as_array().ok_or("logs not array")?;
    let log_count=logs.len();
    for log in logs {
        let bh=log["blockHash"].as_str().unwrap_or(""); let bn=log["blockNumber"].as_str().and_then(hex_u63).unwrap_or(0);
        let Some(h)=headers.iter().find(|x|x.0==bn) else { continue; };
        if h.1.to_lowercase()!=bh.to_lowercase() { return Err("log block mismatch".into()); }
        if log["removed"].as_bool()==Some(true) { continue; }
        // Reject unrelated wallets before any metadata lookup.
        let Some(owner)=log["topics"][2].as_str().and_then(topic_wallet) else {continue};
        if !roster.contains(&owner){continue}
        let decoded=decode_log(log,&h.1,h.3,markets);
        let Some(row)=decoded else { continue; };
        scanned+=1;
        if row.get("timing_resolved_ms").is_some(){
            if let Err(e)=store_timing(db,&row){eprintln!("timing only: {e}");}
            continue
        }
        let stamp=row["seen_ms"].as_i64().unwrap_or(now_ms());
        let n=db.execute("INSERT INTO observations(source,channel,stamp,body) VALUES(?,?,?,?)",params!["chain","rows",stamp,row.to_string()]).map_err(|e|e.to_string())?;
        inserted+=n;
    }
    // Only advance checkpoint after every fetched block and its matching log was checked.
    let tx=db.unchecked_transaction().map_err(|e|e.to_string())?;
    tx.execute("INSERT INTO meta VALUES('height',?) ON CONFLICT(k) DO UPDATE SET v=excluded.v",[end.to_string()]).map_err(|e|e.to_string())?;
    tx.execute("INSERT INTO meta VALUES('hash',?) ON CONFLICT(k) DO UPDATE SET v=excluded.v",[headers.last().unwrap().1.clone()]).map_err(|e|e.to_string())?;
    tx.commit().map_err(|e|e.to_string())?;
    Ok((inserted,scanned,log_count))
}

fn main()->Result<(),Box<dyn std::error::Error>> {
    let mut args=std::env::args().skip(1);
    let command=args.next().unwrap_or_else(||"collect".into());
    if command!="collect" { return Err("usage: v6_direct collect [--root DIR] [--selection FILE] [--v5 FILE]".into()); }
    let mut root=std::path::PathBuf::from("data"); let mut selection=std::path::PathBuf::from("../v4/data/selection.json"); let mut v5=std::path::PathBuf::from("../v5/data/forward.sqlite");
    while let Some(a)=args.next() { match a.as_str() { "--root"=>root=args.next().ok_or("missing root")?.into(), "--selection"=>selection=args.next().ok_or("missing selection")?.into(), "--v5"=>v5=args.next().ok_or("missing v5")?.into(), _=>return Err("unknown argument".into()) } }
    fs::create_dir_all(&root)?;
    let db=Connection::open(root.join("direct.sqlite"))?; init(&db)?;
    let v5c=Connection::open_with_flags(&v5, rusqlite::OpenFlags::SQLITE_OPEN_READ_ONLY)?;
    let client=Client::builder().user_agent("polyquant/v6-direct").timeout(Duration::from_secs(15)).build()?;
    let mut last_roster=0; let mut roster_set=HashSet::new();
    loop {
        let now=now_ms();
        if roster_set.is_empty() || now-last_roster>60_000 { match roster(&selection,now) { Ok(r)=>roster_set=r, Err(e)=>eprintln!("roster: {e}") }; last_roster=now; }
        if !roster_set.is_empty() { match one_batch(&client,&db,&roster_set,&v5c) { Ok((n,scanned,logs))=>println!("direct inserted {n} decoded {scanned} logs {logs} at {}",now_ms()), Err(e)=>eprintln!("direct: {e}") } }
        if fs::metadata(root.join("STOP")).is_ok() { break; }
        thread::sleep(Duration::from_millis(200));
    }
    Ok(())
}

#[cfg(test)] mod tests {
    use super::*;
    #[test] fn decimal(){assert_eq!(dec_fmt(1,2).as_deref(),Some("0.5")); assert_eq!(dec_fmt(15_000_000,1_000_000).as_deref(),Some("15"));}
    #[test] fn parse(){assert_eq!(hex_u63("0x10"),Some(16)); assert_eq!(topic_wallet(&format!("0x{}{}","0".repeat(24),"ab".repeat(20))).as_deref(),Some("0xabababababababababababababababababababab"));}
    #[test] fn confirm_depth_and_batch_parse(){
        assert_eq!(safe_tip(100),99); assert_eq!(safe_tip(1),0); assert_eq!(CONFIRM_BLOCKS,1);
        let good=json!([{"jsonrpc":"2.0","id":2,"result":{"hash":"0xbb","parentHash":"0xaa","timestamp":"0x10"}},
                        {"jsonrpc":"2.0","id":1,"result":{"hash":"0xaa","parentHash":"0x00","timestamp":"0x0f"}}]);
        let h=parse_batch(&good,1,2).unwrap();
        assert_eq!(h[0],(1,"0xaa".into(),"0x00".into(),15));
        assert_eq!(h[1],(2,"0xbb".into(),"0xaa".into(),16));
        assert!(parse_batch(&good,1,1).is_err());
        let err=json!([{"jsonrpc":"2.0","id":1,"error":{"code":-1}},{"jsonrpc":"2.0","id":2,"result":{"hash":"0xbb","parentHash":"0xaa","timestamp":"0x10"}}]);
        assert!(parse_batch(&err,1,2).is_err());
    }
    #[test] fn historical_identity_isolated(){
        let d=Connection::open_in_memory().unwrap();init(&d).unwrap();
        d.execute_batch("CREATE TABLE v5b_targets(token TEXT,condition TEXT);CREATE TABLE unresolved(token TEXT PRIMARY KEY,condition TEXT,resolved INTEGER);").unwrap();
        let cid=format!("0x{}","ab".repeat(32));
        d.execute("INSERT INTO unresolved VALUES('123',?,1000)",[&cid]).unwrap();
        assert_eq!(map_token(&d,"123",1000),None);
        assert_eq!(map_token(&d,"123",1001),Some((cid,Some(1000))));
        assert_eq!(map_token(&d,"123",86401001),None);
        d.execute_batch("INSERT INTO v5b_targets VALUES('123','old');").unwrap();
        assert_eq!(map_token(&d,"123",1001),Some(("old".into(),None)));
        d.execute_batch("INSERT INTO v5b_targets VALUES('123','other');").unwrap();
        assert_eq!(map_token(&d,"123",1001),None);
        let row=json!({"tx":"t","idx":1,"side":"BUY","seen_ms":1010});
        assert_eq!(store_timing(&d,&row).unwrap(),1);assert_eq!(store_timing(&d,&row).unwrap(),0);
        assert_eq!(d.query_row("SELECT count(*) FROM observations",[],|r|r.get::<_,i64>(0)).unwrap(),0);
    }
    #[test] fn decode_real_layout(){
        let token_hex=format!("{:064x}",123u128);
        let data=format!("0x{:064x}{}{:064x}{:064x}",1u128,token_hex,200u128,10u128);
        let log=json!({"topics":[MATCH,format!("0x{:064x}",1),format!("0x{:064x}",123)],"data":data,"transactionHash":"0x1234","blockNumber":"0x1"});
        let db=Connection::open_in_memory().unwrap();
        db.execute_batch("CREATE TABLE v5b_targets(token TEXT,condition TEXT); INSERT INTO v5b_targets VALUES('123','c');").unwrap();
        let row=decode_log(&log,"h",100,&db).unwrap();
        assert_eq!(row["price"],"0.05"); assert_eq!(row["side"],"SELL");
    }
}
