//! PolyQuant V6 public CLOB order-book collector (read-only).
//! Uses the official market channel and invalidates a book on sequence gaps.
use rusqlite::{params, Connection};
use serde_json::{json, Value};
use std::collections::{BTreeMap, BTreeSet};
use std::error::Error;
use std::net::TcpStream;
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};
use tungstenite::stream::MaybeTlsStream;
use tungstenite::{connect, Error as WsError, Message, WebSocket};

type R<T> = Result<T, Box<dyn Error>>;
const WS_URL: &str = "wss://ws-subscriptions-clob.polymarket.com/ws/market";
const READ_TIMEOUT_MS: u64 = 500;
const PING_EVERY_MS: i64 = 10_000;
const IDLE_RECONNECT_MS: i64 = 90_000;
const REFRESH_EVERY_MS: i64 = 1_000;

fn now_ms() -> i64 { SystemTime::now().duration_since(UNIX_EPOCH).unwrap().as_millis() as i64 }
fn scalar_i64(v:&Value)->Option<i64>{ v.as_i64().or_else(||v.as_str().and_then(|s|s.parse().ok())) }

fn price_units(v:&Value)->Option<i64>{
    let s=v.as_str()?;
    if s.len()>12||s.is_empty() || s.starts_with('.') || s.ends_with('.') || s.matches('.').count()>1 {return None;}
    if !s.bytes().all(|c|c.is_ascii_digit()||c==b'.'){return None;}
    let mut p=s.split('.'); let whole=p.next()?; let frac=p.next().unwrap_or("");
    let w:u64=if whole.is_empty(){0}else{whole.parse().ok()?}; if w>1{return None;}
    let mut f=0u64; let mut place=100_000_000u64;
    for c in frac.chars().take(9){f+=(c as u8-b'0') as u64*place;place/=10;}
    let out=(w*1_000_000_000) as i64+f as i64; if out<0||out>=1_000_000_000{return None;} Some(out)
}
fn size_ok(v:&Value)->bool{
    let Some(s)=v.as_str() else{return false}; if s.is_empty()||s.len()>60||s.starts_with('-')||s.starts_with('+'){return false;}
    if s.matches('.').count()>1 {return false;}
    if !s.bytes().all(|c|c.is_ascii_digit()||c==b'.') {return false;}
    match s.parse::<f64>(){Ok(x)=>x.is_finite()&&x>0.0,Err(_)=>false}
}
fn levels_ok(v:&Value)->bool{
    v.as_array().is_some_and(|a| a.iter().all(|x|price_units(&x["price"]).is_some()&&size_ok(&x["size"])))
}
fn init_db(c:&Connection)->rusqlite::Result<()>{
    c.execute_batch("PRAGMA journal_mode=WAL; PRAGMA busy_timeout=8000; PRAGMA synchronous=NORMAL;
    CREATE TABLE IF NOT EXISTS books(token TEXT PRIMARY KEY,condition TEXT NOT NULL,body TEXT NOT NULL,epoch TEXT NOT NULL,seq INTEGER NOT NULL,updated_ms INTEGER NOT NULL,exch_ms INTEGER NOT NULL,valid INTEGER NOT NULL DEFAULT 0,reason TEXT);
    CREATE TABLE IF NOT EXISTS meta(k TEXT PRIMARY KEY,v TEXT NOT NULL);
    ")?;Ok(())
}
fn meta(c:&Connection,k:&str)->Option<String>{c.query_row("SELECT v FROM meta WHERE k=?",[k],|r|r.get(0)).ok()}
fn meta_set(c:&Connection,k:&str,v:&str)->rusqlite::Result<()>{c.execute("INSERT INTO meta VALUES(?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v",params![k,v])?;Ok(())}

#[derive(Default)]
struct Stats{messages:u64,books:u64,deltas:u64,gaps:u64,bad_events:u64,connections:u64}
fn save_stats(db:&Connection,s:&Stats)->rusqlite::Result<()>{
    meta_set(db,"messages",&s.messages.to_string())?;meta_set(db,"books",&s.books.to_string())?;
    meta_set(db,"deltas",&s.deltas.to_string())?;meta_set(db,"gaps",&s.gaps.to_string())?;
    meta_set(db,"bad_events",&s.bad_events.to_string())?;meta_set(db,"connections",&s.connections.to_string())?;Ok(())
}
fn invalidate(db:&Connection,reason:&str){
    let _=db.execute("UPDATE books SET valid=0,reason=? WHERE valid=1",[reason]);
}
fn apply_changes(book:&mut Value,changes:&[Value])->bool{
    let Some(mut asks)=book["asks"].as_array().cloned() else{return false}; let Some(mut bids)=book["bids"].as_array().cloned() else{return false};
    for ch in changes {
        let Some(side)=ch["side"].as_str() else{return false}; let Some(p)=ch["price"].as_str() else{return false};
        if price_units(&ch["price"]).is_none()||!size_ok(&ch["size"])&&ch["size"].as_str()!=Some("0"){return false;}
        let zero=ch["size"].as_str()==Some("0"); let arr=if side=="BUY"{&mut bids}else if side=="SELL"{&mut asks}else{return false};
        if let Some(i)=arr.iter().position(|x|x["price"].as_str()==Some(p)){if zero{arr.remove(i);}else{arr[i]["size"]=ch["size"].clone();}}
        else if !zero{arr.push(json!({"price":p,"size":ch["size"]}));}
    }
    asks.sort_by_key(|x|price_units(&x["price"])); bids.sort_by_key(|x|price_units(&x["price"]));
    book["asks"]=json!(asks); book["bids"]=json!(bids);
    true
}
fn save_snapshot(db:&Connection,e:&Value,now:i64)->bool{
    let token=e["asset_id"].as_str().unwrap_or(""); let condition=e["market"].as_str().unwrap_or("");
    let epoch=e["epoch"].as_str().unwrap_or("").to_string();
    let seq=scalar_i64(&e["seq"]).unwrap_or(0); let exch=scalar_i64(&e["timestamp"]).unwrap_or(0);
    if token.is_empty()||condition.is_empty()||epoch.is_empty()||seq<=0||exch<=0||exch>now{return false;}
    if !levels_ok(&e["bids"])||!levels_ok(&e["asks"]){return false;}
    let body=json!({"event_type":"book","asset_id":token,"market":condition,"bids":e["bids"],"asks":e["asks"],"timestamp":exch.to_string(),"epoch":epoch,"seq":seq});
    db.execute("INSERT INTO books(token,condition,body,epoch,seq,updated_ms,exch_ms,valid,reason) VALUES(?,?,?,?,?,?,?,1,NULL) ON CONFLICT(token) DO UPDATE SET body=excluded.body,condition=excluded.condition,epoch=excluded.epoch,seq=excluded.seq,updated_ms=excluded.updated_ms,exch_ms=excluded.exch_ms,valid=1,reason=NULL",params![token,condition,body.to_string(),epoch,seq,now,exch]).is_ok()
}

fn read_assets(v5:&Connection,v6:&Connection,breadth:Option<&Connection>,now:i64)->Vec<String>{
    let mut out:BTreeSet<String>=BTreeSet::new();
    // Pre-warm every not-yet-started target in the V5 frame history, not only
    // the newest frame (which only holds a handful of tokens). Ordering by
    // nearest start keeps the subscription cap meaningful. A book that is
    // already sequence-valid before the signal arrives removes the
    // subscribe->snapshot startup wait from the attempt path.
    if let Ok(mut s)=v5.prepare("SELECT DISTINCT token FROM v5b_targets WHERE start>?1 ORDER BY start LIMIT 400") {
        if let Ok(rs)=s.query_map([now],|r|r.get::<_,String>(0)){for r in rs.flatten(){out.insert(r);}}
    }
    if let Ok(mut s)=v6.prepare("SELECT DISTINCT json_extract(body,'$.token') FROM orders WHERE status='pending'") {
        if let Ok(rs)=s.query_map([],|r|r.get::<_,Option<String>>(0)){for r in rs.flatten().flatten(){out.insert(r);}}
    }
    // Monitor registers signal tokens immediately (90s before a potential
    // fastest evaluation). Subscribe during the whole watch window so the
    // book is already sequence-valid when the delayed decision is made.
    if let Ok(mut s)=v6.prepare("SELECT token FROM ws_watch WHERE until_ms>?") {
        if let Ok(rs)=s.query_map([now],|r|r.get::<_,String>(0)){for r in rs.flatten(){out.insert(r);}}
    }
    if let Some(db)=breadth {
        if let Ok(mut s)=db.prepare("SELECT DISTINCT token FROM breadth_forward WHERE start>?1 ORDER BY start LIMIT 100") {
            if let Ok(rs)=s.query_map([now],|r|r.get::<_,String>(0)){for r in rs.flatten(){out.insert(r);}}
        }
    }
    out.into_iter().collect()
}

fn reconcile_targets(db:&Connection,desired:&BTreeSet<String>,bound:&mut BTreeSet<String>,ws:&mut WebSocket<MaybeTlsStream<TcpStream>>) -> Result<(),String>{
    let added:Vec<String>=desired.difference(bound).cloned().collect();
    let removed:Vec<String>=bound.difference(desired).cloned().collect();
    if !added.is_empty(){
        ws.send(Message::text(json!({"operation":"subscribe","assets_ids":added}).to_string())).map_err(|e|e.to_string())?;
        for t in &added {let _=db.execute("DELETE FROM books WHERE token=?",[t]);}
        eprintln!("added subscriptions={}",added.len());
    }
    if !removed.is_empty(){
        ws.send(Message::text(json!({"operation":"unsubscribe","assets_ids":removed}).to_string())).map_err(|e|e.to_string())?;
        for t in &removed {let _=db.execute("UPDATE books SET valid=0,reason='unsubscribed' WHERE token=?",[t]);}
        eprintln!("removed subscriptions={}",removed.len());
    }
    *bound=desired.clone();
    Ok(())
}
fn set_timeout(ws:&mut WebSocket<MaybeTlsStream<TcpStream>>)->Result<(),String>{
    let d=Some(Duration::from_millis(READ_TIMEOUT_MS));
    match ws.get_mut(){
        MaybeTlsStream::Plain(s)=>s.set_read_timeout(d).map_err(|e|e.to_string()),
        MaybeTlsStream::Rustls(s)=>s.sock.set_read_timeout(d).map_err(|e|e.to_string()),
        _=>Err("unsupported websocket transport".into()),
    }
}

fn session(ids:&BTreeSet<String>,v5:&Connection,v6:&Connection,db:&Connection,stats:&mut Stats,breadth:Option<&Connection>)->Result<bool,String>{
    let initial=now_ms(); invalidate(db,"session_start");
    let (mut ws,_)=connect(WS_URL).map_err(|e|format!("connect: {e}"))?;
    set_timeout(&mut ws)?;
    ws.send(Message::text(json!({"assets_ids":ids.iter().collect::<Vec<_>>(),"type":"market"}).to_string())).map_err(|e|e.to_string())?;
    let mut bound:BTreeSet<String>=ids.clone();
    meta_set(db,"connected_ms",&initial.to_string()).map_err(|e|e.to_string())?;
    meta_set(db,"subscriptions",&ids.len().to_string()).map_err(|e|e.to_string())?;
    meta_set(db,"last_message_ms","0").map_err(|e|e.to_string())?;
    meta_set(db,"last_error","").map_err(|e|e.to_string())?;
    save_stats(db,stats).map_err(|e|e.to_string())?;
    stats.connections+=1;
    eprintln!("connected subscriptions={} at {}",ids.len(),initial);
    let mut last_msg=Instant::now(); let mut last_ping=Instant::now(); let mut last_refresh=Instant::now();
    loop {
        if last_ping.elapsed()>=Duration::from_millis(PING_EVERY_MS as u64){ws.send(Message::text("PING")).map_err(|e|e.to_string())?;last_ping=Instant::now();}
        if last_refresh.elapsed()>=Duration::from_millis(REFRESH_EVERY_MS as u64){
            last_refresh=Instant::now();
            let desired:BTreeSet<String>=read_assets(v5,v6,breadth,now_ms()).into_iter().collect();
            if !desired.is_empty() {
                reconcile_targets(db,&desired,&mut bound,&mut ws)?;
                let _=meta_set(db,"subscriptions",&bound.len().to_string());
            }
        }
        let message=match ws.read(){
            Ok(m)=>m,
            Err(WsError::Io(e)) if matches!(e.kind(),std::io::ErrorKind::WouldBlock|std::io::ErrorKind::TimedOut)=>{continue;}
            Err(e)=>return Err(format!("read: {e}")),
        };
        match message {
            Message::Text(t)=>{let text=t.to_string();if text=="PONG"{continue;} if text=="PING"{ws.send(Message::text("PONG")).map_err(|e|e.to_string())?;continue;}
                let v:Value=match serde_json::from_str(&text){Ok(v)=>v,Err(_)=>{stats.bad_events+=1;continue;}};
                let now=now_ms(); stats.messages+=1; last_msg=Instant::now();
                let items=match v {Value::Array(a)=>a,x=>vec![x]};
                let mut reconnect=false;
                for e in items {
                    match e["event_type"].as_str().unwrap_or("") {
                        "book"=>{
                            if save_snapshot(db,&e,now){stats.books+=1;} else {stats.bad_events+=1;}
                        }
                        "price_change"=>{
                            let cond=e["market"].as_str().unwrap_or("").to_string(); let ts=scalar_i64(&e["timestamp"]).unwrap_or(0);
                            if cond.is_empty()||ts<=0||ts>now {stats.bad_events+=1;continue;}
                            let Some(changes)=e["price_changes"].as_array() else{stats.bad_events+=1;continue;};
                            let mut grouped:BTreeMap<(String,String,i64),Vec<Value>>=BTreeMap::new();
                            for ch in changes {let (Some(asset),Some(epoch),Some(seq))=(ch["asset_id"].as_str(),ch["epoch"].as_str(),scalar_i64(&ch["seq"])) else{stats.bad_events+=1;continue;};grouped.entry((asset.to_string(),epoch.to_string(),seq)).or_default().push(ch.clone());}
                            for ((asset,epoch,seq),changes) in grouped {
                                // `ids` is only the session-start subscription set. Newly
                                // subscribed tokens (ws_watch / pending / next V5 frame)
                                // arrive in `bound` after reconcile_targets; filtering them
                                // by the old set silently dropped every delta, leaving the
                                // fresh snapshot valid but stale within seconds.
                                if !bound.contains(&asset){continue;}
                                let row=db.query_row("SELECT condition,epoch,seq,body,valid FROM books WHERE token=?",[&asset],|r|Ok((r.get::<_,String>(0)?,r.get::<_,String>(1)?,r.get::<_,i64>(2)?,r.get::<_,String>(3)?,r.get::<_,i64>(4)?))).ok();
                                let Some((c,old_epoch,old_seq,body,valid))=row else{continue;};
                                if c!=cond||valid!=1 {continue;}
                                if old_epoch!=epoch||seq>old_seq+1 {stats.gaps+=1;let _=db.execute("UPDATE books SET valid=0,reason=? WHERE token=?",[if old_epoch!=epoch{"epoch_change"}else{"gap"},&asset]);reconnect=true;continue;}
                                if seq<=old_seq {continue;}
                                let mut b:Value=match serde_json::from_str(&body){Ok(v)=>v,Err(_)=>{stats.bad_events+=1;continue;}};
                                if !apply_changes(&mut b,&changes){stats.bad_events+=1;let _=db.execute("UPDATE books SET valid=0,reason='bad_delta' WHERE token=?",[&asset]);reconnect=true;continue;}
                                b["timestamp"]=json!(ts.to_string()); b["seq"]=json!(seq); b["epoch"]=json!(epoch);
                                let _=db.execute("UPDATE books SET body=?,seq=?,updated_ms=?,exch_ms=?,valid=1,reason=NULL WHERE token=?",params![b.to_string(),seq,now,ts,asset]); stats.deltas+=1;
                            }
                        }
                        _=>{}
                    }
                }
                let _=save_stats(db,stats); let _=meta_set(db,"last_message_ms",&now.to_string());
                if reconnect {return Ok(true);} // reconnect immediately to obtain fresh snapshots
            }
            Message::Binary(_)=>continue,
            Message::Ping(_)|Message::Pong(_)=>continue,
            Message::Close(_)=>return Err("server closed".into()),
            _=>continue,
        }
        if last_msg.elapsed()>=Duration::from_millis(IDLE_RECONNECT_MS as u64){return Ok(true);}
    }
}

fn main()->R<()> {
    let args:Vec<String>=std::env::args().collect();
    let mut db_path=String::new(); let mut v5_path=String::new(); let mut v6_path=String::new(); let mut breadth_path=String::new();
    let mut i=1; while i<args.len(){
        match args[i].as_str(){
            "--ws"=>{i+=1;db_path=args.get(i).cloned().ok_or("missing --ws")?;}
            "--v5"=>{i+=1;v5_path=args.get(i).cloned().ok_or("missing --v5")?;}
            "--v6"=>{i+=1;v6_path=args.get(i).cloned().ok_or("missing --v6")?;}
            "--breadth"=>{i+=1;breadth_path=args.get(i).cloned().ok_or("missing --breadth")?;}
            _=>return Err("usage: v6_ws --ws FILE --v5 FILE --v6 FILE [--breadth FILE]".into()),
        } i+=1;
    }
    if db_path.is_empty()||v5_path.is_empty()||v6_path.is_empty(){return Err("--ws, --v5, --v6 are required".into());}
    let db=Connection::open(&db_path)?; init_db(&db)?;
    let v5=Connection::open_with_flags(&v5_path,rusqlite::OpenFlags::SQLITE_OPEN_READ_ONLY)?;
    let v6=Connection::open_with_flags(&v6_path,rusqlite::OpenFlags::SQLITE_OPEN_READ_ONLY)?;
    let breadth=if breadth_path.is_empty(){None}else{Some(Connection::open_with_flags(&breadth_path,rusqlite::OpenFlags::SQLITE_OPEN_READ_ONLY)?)};
    let mut stats=Stats{messages:meta(&db,"messages").and_then(|s|s.parse().ok()).unwrap_or(0),books:meta(&db,"books").and_then(|s|s.parse().ok()).unwrap_or(0),deltas:meta(&db,"deltas").and_then(|s|s.parse().ok()).unwrap_or(0),gaps:meta(&db,"gaps").and_then(|s|s.parse().ok()).unwrap_or(0),bad_events:meta(&db,"bad_events").and_then(|s|s.parse().ok()).unwrap_or(0),connections:meta(&db,"connections").and_then(|s|s.parse().ok()).unwrap_or(0)};
    loop {
        let idsvec=read_assets(&v5,&v6,breadth.as_ref(),now_ms()); let ids:BTreeSet<String>=idsvec.iter().cloned().collect();
        if ids.is_empty(){eprintln!("no active assets; retry");thread_sleep(5_000);continue;}
        eprintln!("opening session with {} subscriptions",ids.len());
        let outcome=session(&ids,&v5,&v6,&db,&mut stats,breadth.as_ref());
        match outcome{Ok(reconnect)=>{if reconnect{eprintln!("reconnect requested") }},Err(e)=>{let _=meta_set(&db,"last_error",&e);eprintln!("session ended: {e}");}}
        let _=invalidate(&db,"disconnected");
        let _=meta_set(&db,"connected_ms","0");
        let _=save_stats(&db,&stats);
        thread_sleep(2_000);
    }
}

fn thread_sleep(ms:u64){std::thread::sleep(Duration::from_millis(ms));}

#[cfg(test)] mod tests {
    use super::*;
    #[test] fn delta_insert_delete_and_sort() {
        let mut book=json!({"bids":[{"price":"0.5","size":"2"}],"asks":[{"price":"0.6","size":"2"}]});
        assert!(apply_changes(&mut book,&[json!({"price":"0.55","size":"1","side":"BUY"}),json!({"price":"0.6","size":"0","side":"SELL"}),json!({"price":"0.51","size":"2","side":"SELL"})]));
        assert_eq!(book["bids"].as_array().unwrap().len(),2);
        assert_eq!(book["asks"][0]["price"],"0.51");
        assert!(price_units(&json!("0.51"))==Some(510_000_000));
        assert!(price_units(&json!("1.1")).is_none());
        assert!(!size_ok(&json!("0")));
    }
    #[test] fn rejects_malformed_delta() {
        let mut book=json!({"bids":[],"asks":[]});
        assert!(!apply_changes(&mut book,&[json!({"price":"0.5","size":"1","side":"BOTH"})]));
    }
    #[test] fn read_assets_includes_optional_breadth_candidates() {
        let v5=Connection::open_in_memory().unwrap(); let v6=Connection::open_in_memory().unwrap();
        v5.execute_batch("CREATE TABLE v5b_targets(frame INTEGER,condition TEXT,token TEXT,start INTEGER)").unwrap();
        v6.execute_batch("CREATE TABLE orders(body TEXT,status TEXT); CREATE TABLE ws_watch(token TEXT, until_ms INTEGER);").unwrap();
        let breadth=Connection::open_in_memory().unwrap();
        breadth.execute_batch("CREATE TABLE breadth_forward(event TEXT, token TEXT, start INTEGER)").unwrap();
        breadth.execute("INSERT INTO breadth_forward VALUES('future','btoken',5000)",[]).unwrap();
        breadth.execute("INSERT INTO breadth_forward VALUES('past','old',500)",[]).unwrap();
        assert_eq!(read_assets(&v5,&v6,None,1000),Vec::<String>::new());
        assert_eq!(read_assets(&v5,&v6,Some(&breadth),1000),vec!["btoken".to_string()]);
    }
    #[test] fn read_assets_includes_active_ws_watch_only() {
        let v5=Connection::open_in_memory().unwrap(); let v6=Connection::open_in_memory().unwrap();
        v5.execute_batch("CREATE TABLE v5b_targets(frame INTEGER,condition TEXT,token TEXT,start INTEGER)").unwrap();
        v6.execute_batch("CREATE TABLE orders(body TEXT,status TEXT); CREATE TABLE ws_watch(token TEXT, until_ms INTEGER);").unwrap();
        v6.execute("INSERT INTO ws_watch VALUES('watched',2000)",[]).unwrap();
        v6.execute("INSERT INTO ws_watch VALUES('expired',999)",[]).unwrap();
        assert_eq!(read_assets(&v5,&v6,None,1000),vec!["watched".to_string()]);
        assert_eq!(read_assets(&v5,&v6,None,2000),Vec::<String>::new());
        // v26: pre-warm every future target across V5 frames (not just the newest frame).
        v5.execute("INSERT INTO v5b_targets VALUES(1,'c','future',1500)",[]).unwrap();
        v5.execute("INSERT INTO v5b_targets VALUES(2,'c','later',5000)",[]).unwrap();
        v5.execute("INSERT INTO v5b_targets VALUES(2,'c','past',500)",[]).unwrap();
        assert_eq!(read_assets(&v5,&v6,None,1000),vec!["future".to_string(),"later".to_string(),"watched".to_string()]);
        assert_eq!(read_assets(&v5,&v6,None,2000),vec!["later".to_string()]);
    }
}
