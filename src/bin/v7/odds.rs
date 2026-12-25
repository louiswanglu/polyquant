//! Research only. Supplier must verify source ownership and exact binary rules upstream.
//! Inputs are decimal odds for the named token and its exhaustive complement, not 1X2.
use super::*;

const MIN_N: i64 = 100;
fn label(value: &Value) -> Option<&str> {
    value.as_str().filter(|x| {
        !x.is_empty()
            && x.len() <= 64
            && x.as_bytes()[0].is_ascii_alphanumeric()
            && x.bytes()
                .all(|b| b.is_ascii_lowercase() || b.is_ascii_digit() || matches!(b, b'_' | b'-'))
    })
}

fn provider(value: &Value) -> Option<String> {
    let id = label(value)?.replace(['-', '_'], "");
    if id.contains("polymarket")
        || matches!(
            id.as_str(),
            "pm" | "clob" | "unknown" | "self" | "market" | "internal" | "synthetic" | "wallet"
        )
    {
        return None;
    }
    Some(id)
}

fn decimal(value: &Value) -> Option<i128> {
    let text = value.as_number()?.to_string();
    if text
        .split_once('.')
        .is_some_and(|(_, digits)| digits.len() > 9)
    {
        return None;
    }
    parse_units(&text)
        .filter(|v| *v > D && *v <= 1000 * D)
        .map(i128::from)
}

/// Never select a favorable subset of inconsistent, stale or ambiguous providers.
pub fn evaluate(
    v: &Value,
    condition: &str,
    token: &str,
    event_id: &str,
    start: i64,
    seen: i64,
    best: i64,
) -> Value {
    let reject = |status: &str, n: usize| json!({"version":1,"status":status,"n":n});
    if v.is_null() {
        return reject("missing", 0);
    }
    let Some(rows) = v.as_array() else {
        return reject("invalid_input", 0);
    };
    let n = rows.len();
    if n == 0 {
        return reject("missing", 0);
    }
    if n > 32
        || !(1..D).contains(&best)
        || seen <= 0
        || start <= seen
        || [condition, token, event_id]
            .iter()
            .any(|x| x.is_empty() || *x != x.trim())
    {
        return reject("invalid_input", n);
    }
    let mut ids = HashSet::new();
    let mut sources = vec![];
    let mut rule = None;
    let mut probabilities = Vec::with_capacity(n);
    let (mut oldest, mut latest) = (seen, 0);
    for q in rows {
        if q["condition"].as_str() != Some(condition)
            || q["token"].as_str() != Some(token)
            || q["event_id"].as_str() != Some(event_id)
            || q["start_ms"].as_i64() != Some(start)
        {
            return reject("mismatch", n);
        }
        let Some(r) = label(&q["rule_id"]) else {
            return reject("rules", n);
        };
        if q["binary_exact"] != true || rule.replace(r).is_some_and(|prev| prev != r) {
            return reject("rules", n);
        }
        let (Some(source), Some(group)) = (provider(&q["source"]), provider(&q["group"])) else {
            return reject("source", n);
        };
        if ids.contains(&source) || ids.contains(&group) {
            return reject("duplicate", n);
        }
        ids.insert(source);
        ids.insert(group);
        let (Some(ts), Some(recv)) = (q["quote_ms"].as_i64(), q["received_ms"].as_i64()) else {
            return reject("time", n);
        };
        if ts <= 0 || ts > recv || recv > seen || seen - ts > 60000 {
            return reject("time", n);
        }
        oldest = oldest.min(ts);
        latest = latest.max(ts);
        let (Some(a), Some(b)) = (decimal(&q["odds_for"]), decimal(&q["odds_against"])) else {
            return reject("odds", n);
        };
        // 1 <= 1/a + 1/b <= 1.2, then proportional no-vig probability b/(a+b).
        let sum = (a + b) * D as i128;
        if sum < a * b || 5 * sum > 6 * a * b {
            return reject("margin", n);
        }
        let p = (b * D as i128 / (a + b)) as i64;
        probabilities.push(p);
        sources.push(
            json!({"source":q["source"],"group":q["group"],"quote_ms":ts,"received_ms":recv,
            "odds_for_u":a as i64,"odds_against_u":b as i64,"p_u":p}),
        );
    }
    if n < 2 {
        return reject("insufficient_sources", n);
    }
    if latest - oldest > 30000 {
        return reject("time", n);
    }
    probabilities.sort_unstable();
    let spread = probabilities[n - 1] - probabilities[0];
    if spread > D / 20 {
        return reject("disagreement", n);
    }
    let p = (probabilities[(n - 1) / 2] + probabilities[n / 2]) / 2;
    json!({"version":1,"status":"ok","n":n,"p_u":p,"market_u":best,"spread_u":spread,
        "edge_u":p-best,"rule_id":rule,"sources":sources})
}

/// Score frozen paired forecasts only; no retroactive quotes or platform fallbacks.
pub fn summary(db: &Connection) -> Result<Value> {
    let mut stmt=db.prepare("SELECT won,resolved,at,json_extract(audit,'$.external.status'),
        json_extract(audit,'$.external.p_u'),json_extract(audit,'$.external.market_u'),
        json_extract(audit,'$.best_u') FROM samples WHERE json_extract(audit,'$.external.version')=1")?;
    let mut rows = stmt.query([])?;
    let now = now_ms();
    let (mut total, mut matched, mut settled) = (0i64, 0i64, 0i64);
    let (mut loss, mut baseline) = (0., 0.);
    let mut reasons = HashMap::<String, i64>::new();
    while let Some(row) = rows.next()? {
        total += 1;
        let status = row
            .get::<_, Option<String>>(3)?
            .unwrap_or_else(|| "invalid_input".into());
        if status != "ok" {
            *reasons.entry(status).or_default() += 1;
            continue;
        }
        let (p, m) = (
            row.get::<_, Option<i64>>(4)?.unwrap_or(0),
            row.get::<_, Option<i64>>(5)?.unwrap_or(0),
        );
        if !(1..D).contains(&p) || !(1..D).contains(&m) || row.get::<_, Option<i64>>(6)? != Some(m)
        {
            *reasons.entry("invalid_input".into()).or_default() += 1;
            continue;
        }
        matched += 1;
        let (Some(y), Some(t)) = (row.get::<_, Option<i64>>(0)?, row.get::<_, Option<i64>>(1)?)
        else {
            continue;
        };
        if !(0..=1).contains(&y) || t <= row.get::<_, i64>(2)? || t > now {
            continue;
        }
        loss += (p as f64 / D as f64 - y as f64).powi(2);
        baseline += (m as f64 / D as f64 - y as f64).powi(2);
        settled += 1;
    }
    let mean = |s: f64| (settled >= MIN_N).then(|| s / settled as f64);
    Ok(
        json!({"total":total,"matched":matched,"settled":settled,"min_n":MIN_N,"reasons":reasons,
        "coverage":(total>0).then(||matched as f64/total as f64),"brier":mean(loss),
        "market_brier":mean(baseline),"brier_gain":mean(baseline-loss)}),
    )
}

#[cfg(test)]
mod tests {
    use super::*;
    fn quote(id: &str) -> Value {
        json!({"condition":"c","token":"t","event_id":"e","start_ms":200000,
        "source":id,"group":id,"binary_exact":true,"rule_id":"regulation","quote_ms":90000,
        "received_ms":95000,"odds_for":1.25,"odds_against":3.75})
    }
    fn run(v: Value) -> Value {
        evaluate(&v, "c", "t", "e", 200000, 100000, D / 2)
    }
    #[test]
    fn fair_binary_and_rejections() {
        let a = quote("a");
        let b = quote("b");
        assert_eq!(run(json!([a, b]))["p_u"], 3 * D / 4);
        assert_eq!(run(Value::Null)["status"], "missing");
        assert_eq!(run(json!([a]))["status"], "insufficient_sources");
        for (key, value, why) in [
            ("group", json!("a"), "duplicate"),
            ("source", json!("poly-market"), "source"),
            ("received_ms", json!(100001), "time"),
            ("quote_ms", json!(39999), "time"),
            ("quote_ms", json!(50000), "time"),
            ("rule_id", json!("overtime"), "rules"),
            ("binary_exact", json!(false), "rules"),
            ("token", json!("other"), "mismatch"),
            ("start_ms", json!(200001), "mismatch"),
            ("odds_for", json!(1), "odds"),
            ("odds_for", json!(3), "margin"),
        ] {
            let mut bad = b.clone();
            bad[key] = value;
            let result = run(json!([a, bad]));
            assert_eq!(result["status"], why);
            assert!(result["p_u"].is_null());
        }
        let mut c = quote("c");
        c["odds_for"] = json!(2);
        c["odds_against"] = json!(2);
        assert_eq!(run(json!([a, b, c]))["status"], "disagreement");
    }
    #[test]
    fn scores_only_matched_settled() -> Result<()> {
        let db = Connection::open_in_memory()?;
        db.execute_batch("CREATE TABLE samples(won,resolved,at,audit)")?;
        let evidence = run(json!([quote("a"), quote("b")]));
        let a = json!({"best_u":D/2,"external":evidence}).to_string();
        db.execute("INSERT INTO samples VALUES(NULL,NULL,1,?)", [&a])?;
        db.execute(
            "INSERT INTO samples VALUES(1,3,1,?)",
            [json!({"external":run(Value::Null)}).to_string()],
        )?;
        for i in 0..100 {
            db.execute(
                "INSERT INTO samples VALUES(?,3,1,?)",
                params![i % 4 != 0, a],
            )?;
            if i == 98 {
                assert!(summary(&db)?["brier"].is_null())
            }
        }
        let s = summary(&db)?;
        assert_eq!(s["total"], 102);
        assert_eq!(s["matched"], 101);
        assert_eq!(s["settled"], 100);
        assert_eq!(s["brier_gain"], json!(0.0625));
        Ok(())
    }
}
