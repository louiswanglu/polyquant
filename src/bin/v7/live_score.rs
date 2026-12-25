//! Public scoreboard only. No account, subscription or order messages.
use super::*;
use std::sync::{Arc, Mutex};
use tungstenite::{Message, connect, stream::MaybeTlsStream};
pub type Shared = Arc<Mutex<Board>>;
#[derive(Default)]
pub struct Board {
    connected: bool,
    beat: i64,
    total: u64,
    bad: u64,
    unstamped: u64,
    items: HashMap<String, State>,
}
#[derive(Clone, Debug)]
pub struct State {
    pub at: i64,
    pub updated: i64,
    pub score: String,
    pub period: String,
    pub clock: String,
    pub game: Option<i64>,
    pub generation: u64,
}
fn number_pair(s: &str, separator: char) -> Option<(u16, u16)> {
    let (a, b) = s.split_once(separator)?;
    if a.is_empty()
        || b.is_empty()
        || a.len() > 3
        || b.len() > 3
        || !a.bytes().chain(b.bytes()).all(|x| x.is_ascii_digit())
    {
        return None;
    }
    Some((a.parse().ok()?, b.parse().ok()?))
}
fn parse(v: &Value, t: i64) -> Option<State> {
    if v["live"] != true
        || v["ended"] != false
        || !v["finished_timestamp"].is_null()
        || !v["finishedTimestamp"].is_null()
    {
        return None;
    }
    let score = v["score"].as_str()?;
    number_pair(score, '-')?;
    let period = v["period"].as_str()?;
    if !matches!(
        period,
        "Q1" | "Q2" | "Q3" | "Q4" | "1H" | "2H" | "P1" | "P2" | "P3"
    ) {
        return None;
    }
    let clock = v["elapsed"].as_str()?;
    let (m, s) = number_pair(clock, ':')?;
    if s >= 60 || m > 130 || m + s == 0 {
        return None;
    }
    let stamp = v.get("last_update").or_else(|| v.get("lastUpdate"));
    let updated = if let Some(raw) = stamp {
        let s = raw.as_str()?;
        if s.len() > 40 || !s.is_ascii() || !s.ends_with('Z') || s.as_bytes().get(4) != Some(&b'-')
        {
            return None;
        }
        let ms = feed::parse_iso_ms(s)?;
        if ms <= 0 || ms > t || t - ms > 5000 {
            return None;
        }
        ms
    } else {
        0
    };
    Some(State {
        at: t,
        updated,
        score: score.into(),
        period: period.into(),
        clock: clock.into(),
        game: v["gameId"].as_i64(),
        generation: 0,
    })
}
impl Board {
    fn update(&mut self, v: &Value, t: i64) {
        self.total += 1;
        self.beat = t;
        let mut keys = vec![];
        if let Some(slug) = v["slug"]
            .as_str()
            .filter(|s| !s.is_empty() && s.len() <= 240)
        {
            keys.push(slug.to_string())
        }
        if let (Some(id), Some(league)) = (
            v["gameId"].as_i64().filter(|n| *n > 0),
            v["leagueAbbreviation"].as_str().filter(|s| s.len() < 40),
        ) {
            keys.push(format!("{league}:{id}"))
        }
        let next = parse(v, t);
        if keys.is_empty() || next.is_none() {
            self.bad += 1;
            for k in keys {
                self.items.remove(&k);
            }
            return;
        }
        let state = next.unwrap();
        if state.updated == 0 {
            self.unstamped += 1
        }
        if self.items.len() >= 512 {
            self.items.retain(|_, x| t - x.at < 5000)
        }
        for k in keys {
            let mut next = state.clone();
            next.generation = self.total;
            if let Some(old) = self.items.remove(&k) {
                if old.updated > next.updated && next.updated != 0 {
                    continue;
                }
                if old.score == next.score
                    && old.period == next.period
                    && old.game == next.game
                    && (old.updated == 0) == (next.updated == 0)
                {
                    next.generation = old.generation
                }
            }
            if self.items.len() < 512 {
                self.items.insert(k, next);
            }
        }
    }
    pub fn state(&self, key: &str, now: i64) -> Option<State> {
        self.items
            .get(key)
            .filter(|x| {
                self.connected
                    && x.at <= now
                    && now - x.at <= 5000
                    && (x.updated == 0 || now - x.updated <= 5000)
            })
            .cloned()
    }
    pub fn status(&self) -> Value {
        let t = now_ms();
        let age = (self.beat > 0).then_some(t - self.beat);
        let connected = self.connected && age.is_some_and(|x| (0..15000).contains(&x));
        json!({"connected":connected,"age_ms":age,"messages":self.total,"unusable":self.bad,"unstamped":self.unstamped,"active":if connected{self.items.values().filter(|x|x.updated>0&&t-x.updated<=5000).count()}else{0}})
    }
}
fn session(board: &Shared) -> Result<()> {
    let (mut socket, _) = connect("wss://sports-api.polymarket.com/ws")?;
    let timeout = Some(Duration::from_secs(15));
    match socket.get_mut() {
        MaybeTlsStream::Plain(s) => s.set_read_timeout(timeout)?,
        MaybeTlsStream::Rustls(s) => s.sock.set_read_timeout(timeout)?,
        _ => return Err("unsupported transport".into()),
    }
    {
        let mut b = board.lock().unwrap();
        b.connected = true;
        b.beat = now_ms();
    }
    loop {
        match socket.read()? {
            Message::Text(t) if t.as_str() == "ping" => {
                socket.send(Message::text("pong"))?;
                board.lock().unwrap().beat = now_ms();
            }
            Message::Text(t) => {
                let at = now_ms();
                let v: Value = serde_json::from_str(t.as_str())?;
                let mut b = board.lock().unwrap();
                if let Some(rows) = v.as_array() {
                    for row in rows {
                        b.update(row, at)
                    }
                } else {
                    b.update(&v, at)
                }
            }
            Message::Ping(_) => {
                socket.flush()?;
                board.lock().unwrap().beat = now_ms();
            }
            Message::Close(_) => break,
            _ => {}
        }
    }
    Ok(())
}
pub fn start() -> Shared {
    let shared = Shared::default();
    let board = shared.clone();
    thread::spawn(move || {
        loop {
            if session(&board).is_err() {
                eprintln!("sports stream disconnected; no in-play pricing until reconnected")
            }
            {
                let mut b = board.lock().unwrap();
                b.connected = false;
                b.items.clear();
            }
            thread::sleep(Duration::from_secs(10));
        }
    });
    shared
}
#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn provider_game_id_and_missing_timestamp() {
        let mut b = Board {
            connected: true,
            ..Board::default()
        };
        let mut v = json!({"gameId":42,"leagueAbbreviation":"nba","score":"30-31","period":"Q2","elapsed":"01:01","live":true,"ended":false});
        b.update(&v, 10000);
        let x = b.state("nba:42", 10001).unwrap();
        assert_eq!(x.updated, 0);
        assert!(b.state("nba:42", 15001).is_none());
        v["elapsed"] = json!("");
        b.update(&v, 10002);
        assert!(b.state("nba:42", 10002).is_none());
    }
    #[test]
    fn no_stale_clock_or_gap() {
        let mut board = Board {
            connected: true,
            ..Board::default()
        };
        let mut v = json!({"live":true,"ended":false,"slug":"game","score":"11-20","period":"Q3","elapsed":"10:05","last_update":"2026-01-01T00:00:00Z"});
        let t = feed::parse_iso_ms("2026-01-01T00:00:00Z").unwrap();
        board.update(&v, t);
        assert!(board.state("game", t + 5001).is_none());
        let g = board.state("game", t).unwrap().generation;
        v["score"] = json!("13-20");
        board.update(&v, t + 200);
        assert_ne!(board.state("game", t + 201).unwrap().generation, g);
        v["ended"] = json!(true);
        board.update(&v, t + 300);
        assert!(board.state("game", t + 300).is_none());
    }
}
