use serde_json::{json, Value};
use std::error::Error;
use std::time::{SystemTime, UNIX_EPOCH};
use tungstenite::{connect, Message};

fn now_ms() -> i64 { SystemTime::now().duration_since(UNIX_EPOCH).unwrap().as_millis() as i64 }

fn main() -> Result<(), Box<dyn Error>> {
    let token = std::env::args().nth(1).ok_or("token required")?;
    let (mut ws, _) = connect("wss://ws-subscriptions-clob.polymarket.com/ws/market")?;
    let _ = ws.get_mut();
    eprintln!("connected at {}", now_ms());
    ws.send(Message::text(json!({"assets_ids":[token],"type":"market"}).to_string()))?;
    let start=now_ms();
    let mut messages=0;
    let mut last_ping=now_ms();
    while now_ms()-start < 20_000 {
        if now_ms()-last_ping > 10_000 { ws.send(Message::text("PING"))?; last_ping=now_ms(); }
        match ws.read() {
            Ok(m) => {
                let text=if let Message::Text(t)=m { t.to_string() } else { format!("{:?}", m) };
                if text=="PONG" { println!("PONG"); continue; }
                messages+=1;
                let v:Value=match serde_json::from_str(&text) { Ok(v)=>v,Err(_)=>{println!("RAW {}", &text[..text.len().min(500)]);continue;} };
                if v.is_array() { let a=v.as_array().unwrap(); let e=&a[0]; println!("ARRAY {} keys={} endpoint={} event_type={} seq={} timestamp={} epoch={} min_order_size={} hash={}",a.len(),e.as_object().map(|o|o.keys().cloned().collect::<Vec<_>>().join(",")).unwrap_or_default(),e.get("asset_id").unwrap_or(&Value::Null),e.get("event_type").unwrap_or(&Value::Null),e.get("seq").or(e.get("sequence")).unwrap_or(&Value::Null),e.get("timestamp").unwrap_or(&Value::Null),e.get("epoch").unwrap_or(&Value::Null),e.get("min_order_size").unwrap_or(&Value::Null),e.get("hash").unwrap_or(&Value::Null)); }
                else { println!("OBJECT {}",v.to_string().chars().take(2000).collect::<String>()); }
                if messages>20 {break;}
            }
            Err(e)=> { println!("ERR {e}"); break; }
        }
    }
    eprintln!("messages={messages}");
    Ok(())
}
