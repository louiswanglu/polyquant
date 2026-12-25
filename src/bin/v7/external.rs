//! Local, optional odds adapter. Never trust provider-supplied local receipt times.
use super::*;
#[derive(Default)]
pub struct Cache {
    state: &'static str,
    at: i64,
    by_key: HashMap<(String, String), Value>,
}
impl Cache {
    fn parse(raw: &[u8], at: i64) -> Result<Self> {
        let data: Value = serde_json::from_slice(raw)?;
        let quotes = data
            .as_array()
            .filter(|a| !a.is_empty() && a.len() <= 4096)
            .ok_or("invalid snapshot")?;
        let mut entries = HashMap::<(String, String), Value>::new();
        for item in quotes {
            let field = |key: &str| {
                item[key]
                    .as_str()
                    .filter(|v| !v.is_empty() && v.len() <= 100)
                    .map(str::to_string)
                    .ok_or("missing key")
            };
            let key = (field("condition")?, field("token")?);
            let mut q = item.clone();
            q["received_ms"] = json!(at);
            if !q["quote_ms"]
                .as_i64()
                .is_some_and(|ms| ms > 0 && ms <= at && at - ms <= 60000)
            {
                return Err("invalid timestamp".into());
            }
            let arr = entries
                .entry(key)
                .or_insert_with(|| json!([]))
                .as_array_mut()
                .ok_or("invalid array")?;
            if arr.len() >= 32 {
                return Err("too many providers".into());
            }
            arr.push(q);
        }
        Ok(Self {
            state: "loaded",
            at,
            by_key: entries,
        })
    }
    pub fn status(&self) -> &'static str {
        match self.state {
            "loaded" if !(0..=60000).contains(&(now_ms() - self.at)) => "stale",
            "" => "missing",
            s => s,
        }
    }
    pub fn get(&self, o: &FeedObs) -> &Value {
        self.by_key
            .get(&(o.condition.clone(), o.token.clone()))
            .unwrap_or(&Value::Null)
    }
}
pub fn watcher(path: PathBuf) -> mpsc::Receiver<Cache> {
    let (tx, rx) = mpsc::sync_channel(1);
    thread::spawn(move || {
        let mut last = None;
        loop {
            let data = match std::fs::symlink_metadata(&path) {
                Ok(m) if m.is_file() && m.len() <= 2_000_000 => std::fs::read(&path).ok(),
                Err(e) if e.kind() == std::io::ErrorKind::NotFound => None,
                _ => Some(vec![]),
            };
            if data != last {
                let current = match &data {
                    None => Cache::default(),
                    Some(raw) => Cache::parse(raw, now_ms()).unwrap_or(Cache {
                        state: "invalid",
                        ..Cache::default()
                    }),
                };
                if tx.send(current).is_err() {
                    return;
                }
                last = data;
            }
            thread::sleep(Duration::from_millis(500));
        }
    });
    rx
}
#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn timestamp_never_backdated() -> Result<()> {
        let q = json!([{"condition":"c","token":"t","quote_ms":1000,"received_ms":1}]);
        let raw = serde_json::to_vec(&q)?;
        let c = Cache::parse(&raw, 1100)?;
        let entry = &c.by_key[&("c".into(), "t".into())];
        assert_eq!(entry[0]["received_ms"], 1100);
        assert!(Cache::parse(&raw, 990).is_err());
        assert!(Cache::parse(&raw, 65000).is_err());
        assert!(Cache::parse(b"[]", 1100).is_err());
        Ok(())
    }
}
