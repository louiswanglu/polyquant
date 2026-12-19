use reqwest::blocking::Client;
use serde_json::{Value, json};
use std::{
    error::Error,
    fs::{self, File},
    io::Write,
    time::{Duration, SystemTime, UNIX_EPOCH},
};

type Result<T> = std::result::Result<T, Box<dyn Error>>;

fn now_ms() -> u128 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap()
        .as_millis()
}

fn capture(client: &Client, log: &mut File, kind: &str, url: &str) -> Result<Value> {
    let start = now_ms();
    let response = client.get(url).send()?.error_for_status()?.bytes()?;
    let received = now_ms();
    let payload: Value = serde_json::from_slice(&response)?;
    let record =
        json!({"kind": kind, "request_ms": start, "received_ms": received, "payload": payload});
    writeln!(log, "{record}")?;
    Ok(payload)
}

fn select_buy(page: &Value) -> Result<(usize, &Value)> {
    page["data"]
        .as_array()
        .ok_or("missing data array")?
        .iter()
        .enumerate()
        .find(|(_, row)| {
            row["side"] == "BUY"
                && row["timestamp"].is_u64()
                && row["proxy_wallet"].as_str().is_some_and(|s| !s.is_empty())
                && row["condition_id"].is_string()
                && row["token_id"]
                    .as_str()
                    .is_some_and(|s| !s.is_empty() && s.bytes().all(|c| c.is_ascii_digit()))
        })
        .ok_or_else(|| "no usable BUY in latest page".into())
}

fn main() -> Result<()> {
    let mut args = std::env::args().skip(1);
    let seconds: u64 = args.next().unwrap_or_else(|| "30".into()).parse()?;
    if !(1..=86400).contains(&seconds) || args.next().is_some() {
        return Err("usage: polyquant [hold_seconds: 1..86400]".into());
    }
    let client = Client::builder()
        .user_agent("polyquant/0.1")
        .timeout(Duration::from_secs(15))
        .build()?;
    fs::create_dir_all("data")?;
    let path = format!("data/{}-{}.jsonl", now_ms(), std::process::id());
    let mut log = File::create_new(&path)?;
    eprintln!("recording {path}");
    let page = capture(
        &client,
        &mut log,
        "trades",
        "https://data-api.polymarket.com/v2/trades?limit=50",
    )?;
    let (index, buy) = select_buy(&page)?;
    writeln!(
        log,
        "{}",
        json!({"kind":"signal", "index":index, "hold_seconds":seconds})
    )?;
    let token = buy["token_id"].as_str().unwrap();
    let url = format!("https://clob.polymarket.com/book?token_id={token}");
    for kind in ["entry", "exit"] {
        if kind == "exit" {
            std::thread::sleep(Duration::from_secs(seconds));
        }
        let book = capture(&client, &mut log, kind, &url)?;
        if book["asset_id"] != token || book["market"] != buy["condition_id"] {
            return Err("book does not match selected trade".into());
        }
    }
    println!("{path}");
    Ok(())
}

#[test]
fn selects_first_valid_buy_without_truncating_token() {
    let token = "999999999999999999999999999999999999999999999999999";
    let mut buy =
        json!({"side":"BUY","timestamp":1,"condition_id":"c","proxy_wallet":"w","token_id":token});
    let valid = buy.clone();
    buy["token_id"] = json!("1&other=2");
    assert_eq!(
        select_buy(&json!({"data":[{"side":"SELL"},buy,valid]})).unwrap(),
        (2, &valid)
    );
    assert!(select_buy(&json!([])).is_err());
}
