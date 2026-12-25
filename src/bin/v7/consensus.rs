//! Research only: votes are BUY observations, not independent owners or orders.
use super::*;

const DAY: i64 = 86_400_000;
const WINDOW: i64 = 60_000;
const SYNC: i64 = 5_000;
const MIN_HISTORY: usize = 5;
const MIN_SYNC: usize = 3;

#[derive(Default)]
struct Evidence {
    shared_tx: usize,
    sync_tokens: usize,
}

fn root(parent: &[usize], mut i: usize) -> usize {
    while parent[i] != i {
        i = parent[i];
    }
    i
}

fn merge(parent: &mut [usize], a: usize, b: usize) {
    let (x, y) = (root(parent, a), root(parent, b));
    parent[x.max(y)] = x.min(y);
}

fn mask(s: &str) -> String {
    if s.len() == 42 && s.is_ascii() {
        format!("{}…{}", &s[..6], &s[38..])
    } else {
        "—".into()
    }
}

pub fn summary(db: &Connection) -> Result<Value> {
    at(db, now_ms())
}

fn at(db: &Connection, now: i64) -> Result<Value> {
    // One vote per wallet and token. First visibility, not the final split-fill
    // timestamp, makes later repeats or indexed copies unable to move a window.
    let mut stmt = db.prepare(
        "SELECT min(seen),token,lower(wallet),lower(tx) FROM intent_buys
        WHERE seen BETWEEN ? AND ? AND token<>'' AND wallet<>'' AND tx<>'' AND amount>0
        GROUP BY token,lower(wallet),lower(tx) ORDER BY 1,2,3,4",
    )?;
    let mut rows = stmt.query(params![now - DAY, now])?;
    let mut ids = HashMap::new();
    let mut names = Vec::new();
    let mut stream = Vec::new();
    while let Some(row) = rows.next()? {
        let name = row.get::<_, String>(2)?;
        let id = *ids.entry(name.clone()).or_insert_with(|| {
            names.push(name);
            names.len() - 1
        });
        stream.push((
            row.get::<_, i64>(0)?,
            row.get::<_, String>(1)?,
            id,
            row.get::<_, String>(3)?,
        ));
    }
    let mut windows = Vec::new();
    let mut groups = HashMap::new();
    for (t, token, id, tx) in &stream {
        let idx = *groups.entry(token).or_insert_with(|| {
            windows.push((*t, Vec::new()));
            windows.len() - 1
        });
        let (start, votes) = &mut windows[idx];
        if *t - *start <= WINDOW {
            votes.push((*id, tx));
        }
    }
    let mut history = vec![0usize; names.len()];
    let mut parent: Vec<usize> = (0..names.len()).collect();
    let mut evidence: HashMap<(usize, usize), Evidence> = HashMap::new();
    let mut transactions: HashMap<&String, HashSet<usize>> = HashMap::new();
    let mut arrivals: HashMap<&String, HashMap<usize, i64>> = HashMap::new();
    let (mut cursor, mut mature, mut raw, mut adjusted, mut insufficient, mut collapsed) =
        (0, 0, 0, 0, 0, 0);
    for (start, votes) in &windows {
        if *start > now - WINDOW {
            break;
        }
        mature += 1;
        // Strictly earlier evidence only, including indirect links via non-voters.
        while cursor < stream.len() && stream[cursor].0 < *start {
            let (t, token, id, tx) = &stream[cursor];
            cursor += 1;
            let owners = transactions.entry(tx).or_default();
            if owners.insert(*id) {
                for &other in owners.iter().filter(|w| **w != *id) {
                    let e = evidence
                        .entry((other.min(*id), other.max(*id)))
                        .or_default();
                    e.shared_tx += 1;
                    merge(&mut parent, other, *id);
                }
            }
            let first = arrivals.entry(token).or_default();
            if first.contains_key(id) {
                continue;
            }
            for (&other, &seen) in first.iter() {
                if *t - seen <= SYNC {
                    let e = evidence
                        .entry((other.min(*id), other.max(*id)))
                        .or_default();
                    e.sync_tokens += 1;
                    if e.sync_tokens >= MIN_SYNC {
                        merge(&mut parent, other, *id);
                    }
                }
            }
            first.insert(*id, *t);
            history[*id] += 1;
        }
        let voters: HashSet<usize> = votes.iter().map(|x| x.0).collect();
        if voters.len() < 2 {
            continue;
        }
        raw += 1;
        // Same transaction within this window is one vote; it must not teach
        // the historical graph until its observation is in a later window’s past.
        let mut local = parent.clone();
        let mut shared = HashMap::new();
        for &(id, tx) in votes {
            if let Some(other) = shared.insert(tx, id) {
                merge(&mut local, id, other);
            }
        }
        let clusters = |min| {
            voters
                .iter()
                .filter(|w| history[**w] >= min)
                .map(|&w| root(&local, w))
                .collect::<HashSet<_>>()
                .len()
        };
        if clusters(0) < 2 {
            collapsed += 1;
        } else if clusters(MIN_HISTORY) < 2 {
            insufficient += 1;
        } else {
            adjusted += 1;
        }
    }
    let mut links: Vec<_> = evidence
        .into_iter()
        .filter(|(_, e)| e.shared_tx > 0 || e.sync_tokens >= MIN_SYNC)
        .collect();
    links.sort_by_key(|(pair, e)| (std::cmp::Reverse((e.shared_tx, e.sync_tokens)), *pair));
    let pairs:Vec<_>=links.iter().take(10).map(|&((a,b),ref e)|json!({
        "a":mask(&names[a]),"b":mask(&names[b]),"shared_tx":e.shared_tx,"sync_tokens":e.sync_tokens
    })).collect();
    Ok(
        json!({"lookback_ms":DAY,"window_ms":WINDOW,"sync_ms":SYNC,"min_history":MIN_HISTORY,
        "min_sync":MIN_SYNC,"windows":mature,"pending":windows.len()-mature,"raw_multi":raw,
        "adjusted_multi":adjusted,"insufficient":insufficient,"collapsed":collapsed,
        "linked_pairs":links.len(),"pairs":pairs}),
    )
}

#[cfg(test)]
mod tests {
    use super::*;
    const T: i64 = 2 * DAY;
    fn setup() -> Result<Connection> {
        let db = Connection::open_in_memory()?;
        intent::init(&db)?;
        Ok(db)
    }
    fn buy(db: &Connection, t: i64, token: &str, wallet: &str, tx: &str) -> Result<()> {
        db.execute(
            "INSERT INTO intent_buys VALUES(?,?,?,-1,?,1)",
            params![token, wallet, tx, T + t],
        )?;
        Ok(())
    }
    #[test]
    fn maturity_and_duplicates() -> Result<()> {
        let db = setup()?;
        buy(&db, 0, "x", "a", "tx")?;
        buy(&db, 5, "x", "a", "repeat")?;
        buy(&db, WINDOW, "x", "b", "TX")?;
        buy(&db, WINDOW + 1, "x", "c", "third")?;
        assert_eq!(at(&db, T + WINDOW - 1)?["pending"], 1);
        let s = at(&db, T + 2 * WINDOW)?;
        assert_eq!(s["windows"], 1);
        assert_eq!(s["collapsed"], 1);
        assert_eq!(s["linked_pairs"], 0);
        assert_eq!(at(&db, T + DAY + WINDOW + 2)?["windows"], 0);
        Ok(())
    }
    #[test]
    fn no_retroactive_linkage() -> Result<()> {
        let db = setup()?;
        for w in ["a", "b"] {
            for i in 0..5 {
                let key = format!("{w}{i}");
                buy(&db, i, &key, w, &key)?;
            }
        }
        buy(&db, 10, "first", "a", "one")?;
        buy(&db, 11, "first", "b", "two")?;
        buy(&db, 12, "bridge", "a", "ab")?;
        buy(&db, 13, "bridge", "c", "ab")?;
        buy(&db, 14, "bridge", "b", "bc")?;
        buy(&db, 15, "bridge", "c", "bc")?;
        buy(&db, 16, "later", "a", "three")?;
        buy(&db, 17, "later", "b", "four")?;
        let s = at(&db, T + WINDOW + 20)?;
        assert_eq!(s["raw_multi"], 3);
        assert_eq!(s["adjusted_multi"], 1);
        assert_eq!(s["collapsed"], 2);
        assert_eq!(s["linked_pairs"], 2);
        Ok(())
    }
    #[test]
    fn distinct_sync_tokens_and_insufficient_evidence() -> Result<()> {
        let db = setup()?;
        for i in 0..4 {
            let key = i.to_string();
            buy(&db, i * 10000, &key, "a", &format!("a{i}"))?;
            buy(&db, i * 10000 + SYNC, &key, "b", &format!("b{i}"))?;
            buy(&db, i * 10000 + SYNC + 1, &key, "a", &format!("repeat{i}"))?;
        }
        let s = at(&db, T + 2 * WINDOW)?;
        assert_eq!(s["raw_multi"], 4);
        assert_eq!(s["insufficient"], 3);
        assert_eq!(s["collapsed"], 1);
        assert_eq!(s["pairs"][0]["sync_tokens"], 3);
        assert_eq!(s["adjusted_multi"], 0);
        Ok(())
    }
}
