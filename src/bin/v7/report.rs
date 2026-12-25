use super::*;
fn counts(db: &Connection, sql: &str) -> Result<Value> {
    let mut v = json!({});
    let mut stmt = db.prepare(sql)?;
    let mut rows = stmt.query([])?;
    while let Some(r) = rows.next()? {
        v[r.get::<_, String>(0)?] = json!(r.get::<_, i64>(1)?)
    }
    Ok(v)
}
fn pct(mut v: Vec<i64>) -> Value {
    v.sort_unstable();
    if v.is_empty() {
        return Value::Null;
    }
    let p = |n: usize| v[(n * v.len()).div_ceil(100) - 1];
    json!({"p50":p(50),"p95":p(95),"p99":p(99)})
}
pub fn snapshot(db: &Connection) -> Result<Value> {
    let (capital, enrolled): (i64, i64) =
        db.query_row("SELECT capital,enrolled FROM account", [], |r| {
            Ok((r.get(0)?, r.get(1)?))
        })?;
    let now = now_ms();
    let since = now - 30 * 86400000;
    let mut stmt=db.prepare("SELECT cost,shares,won,audit,at,resolved FROM samples WHERE at>=? OR resolved>=? OR (won IS NULL AND cost>0)")?;
    let mut rows = stmt.query(params![since, since])?;
    let mut stats = [[0i128; 4]; strategy::TIERS.len()];
    let mut eligible = 0i128;
    let (mut source, mut seen, mut compute) = (vec![], vec![], vec![]);
    let (mut turnover, mut open, mut pnl, mut wins, mut settled, mut settled_cost) =
        (0i128, 0i128, 0i128, 0, 0, 0i128);
    while let Some(r) = rows.next()? {
        let cost = r.get::<_, i64>(0)? as i128;
        let shares = r.get::<_, i64>(1)? as i128;
        let won = r.get::<_, Option<i64>>(2)?;
        if cost > 0 {
            match won {
                None => open += cost,
                Some(w) if r.get::<_, i64>(5)? >= since => {
                    settled += 1;
                    wins += w;
                    settled_cost += cost;
                    pnl += w as i128 * shares - cost
                }
                _ => {}
            }
        }
        if r.get::<_, i64>(4)? < since {
            continue;
        }
        turnover += cost;
        let a: Value = serde_json::from_str(&r.get::<_, String>(3)?)?;
        eligible += a["eligible"]["cost_u"].as_i64().unwrap_or_default() as i128;
        source.push(a["source_ms"].as_i64().ok_or("missing latency")?);
        seen.push(a["seen_ms"].as_i64().ok_or("missing latency")?);
        compute.push(a["compute_us"].as_i64().ok_or("missing latency")?);
        for (i, b) in strategy::TIERS.iter().enumerate() {
            let f = &a["tiers"][b.to_string()];
            if let Some(c) = f["cost_u"].as_i64() {
                let s = &mut stats[i];
                s[0] += 1;
                s[1] += i128::from(c >= b * D - D / 100);
                s[2] += c as i128;
                if let Some(w) = won {
                    s[3] += (w * f["shares_u"].as_i64().ok_or("missing tier shares")? - c) as i128
                }
            }
        }
    }
    let usd = |u: i128| u as f64 / D as f64;
    let mut tiers = json!({});
    for (b, s) in strategy::TIERS.iter().zip(stats) {
        tiers[b.to_string()] = json!({"partial_or_full":s[0] as i64,"full":s[1] as i64,"turnover_usd":usd(s[2]),"settled_net_usd":usd(s[3])})
    }
    let total = source.len();
    let max_cohort:i64=db.query_row("SELECT coalesce(max(n),0) FROM (SELECT count(*) n FROM samples WHERE won IS NOT NULL AND at>=? GROUP BY wallet,segment,band)",[now-180i64*86400000],|r|r.get(0))?;
    let ratio = |a: f64, b: f64| if b > 0.0 { Some(a / b) } else { None };
    let (pending,unresolved,net):(i64,i64,i64)=db.query_row("SELECT count(*) FILTER(WHERE cost>0 AND won IS NULL), count(*) FILTER(WHERE won IS NULL), coalesce(sum(won*shares-cost),0) FROM samples",[],|r|Ok((r.get(0)?,r.get(1)?,r.get(2)?)))?;
    let research = (|| -> Result<Value> {
        Ok(
            json!({"shadow":shadow::summary(db)?,"intent":intent::summary(db)?,
        "marks":marks::summary(db)?,"model":calibration::summary(db)?}),
        )
    })();
    let research = research.unwrap_or_else(|e| {
        eprintln!("research snapshot: {e}");
        json!({"unavailable":true})
    });
    // Read-only reports must not initialize a new experiment in an old ledger.
    let migrated: bool = db.query_row(
        "SELECT EXISTS(SELECT 1 FROM sqlite_master WHERE type='table' AND name='stress_epoch')",
        [],
        |r| r.get(0),
    )?;
    let pressure = if migrated {
        stress::summary(db)?
    } else {
        Value::Null
    };
    let summary = json!({
        "targets":scorecard::evaluate(db,now,capital)?,
        "stress":pressure,"odds":odds::summary(db)?,"consensus":consensus::summary(db)?,
        "quote_pairs":pair_probe::summary(db,now)?,
        "inplay":inplay::summary(db)?,
        "pending_count":pending,"unresolved":unresolved,"all_net":usd(net.into()),
        "research":research,
        "recent":details(db,false)?,"orders":details(db,true)?,
        "paper_only":true, "capital_usd":usd(capital.into()), "enrolled_ms":enrolled,
        "asof_ms":now, "age_days":(now-enrolled) as f64/86400000.,
        "largest_settled_cohort":max_cohort, "min_cohort":100,
        "eligible_capacity_30d_before_risk_usd":usd(eligible),
        "skips_all":counts(db,"SELECT reason,n FROM skips")?,
        "decisions_all":counts(db,"SELECT reason,count(*) FROM samples GROUP BY reason")?,
        "last_30d_or_less":{
            "events":total, "physical_only_not_trades":tiers, "source_ms":pct(source),
            "seen_to_decision_ms":pct(seen), "compute_us":pct(compute),
            "portfolio":{
                "turnover_usd":usd(turnover), "pending_usd":usd(open),
                "settled_cost_usd":usd(settled_cost), "settled":settled, "wins":wins,
                "win_rate":ratio(wins as f64,settled as f64),
                "settled_roi":ratio(usd(pnl),usd(settled_cost)), "realized_usd":usd(pnl)
            }
        },
        "required_30d_turnover_at_assumed_3pct_net_roi":{"10000":10000./0.03,"100000":100000./0.03}
    });
    Ok(summary)
}
fn details(db: &Connection, orders: bool) -> Result<Vec<Value>> {
    let mut stmt=db.prepare("SELECT at,event,segment,wallet,reason,cost,shares,won,audit,start FROM samples WHERE (?=0 OR cost>0) ORDER BY at DESC,rowid DESC LIMIT 40")?;
    let mut rows = stmt.query([orders])?;
    let mut items = Vec::new();
    while let Some(r) = rows.next()? {
        let a: Value = serde_json::from_str(&r.get::<_, String>(8)?)?;
        let cost = r.get::<_, i64>(5)?;
        let shares = r.get::<_, i64>(6)?;
        let won = r.get::<_, Option<i64>>(7)?;
        let w = r.get::<_, String>(3)?;
        let wallet = if w.len() == 42 && w.is_ascii() {
            format!("{}…{}", &w[..6], &w[38..])
        } else {
            "—".into()
        };
        items.push(json!({"at":r.get::<_,i64>(0)?,"event":r.get::<_,String>(1)?,"segment":r.get::<_,String>(2)?,"wallet":wallet,
 "reason":r.get::<_,String>(4)?,"cost":cost as f64/D as f64,"won":won,"net":won.map(|x|(x*shares-cost) as f64/D as f64),
 "n":a["n"],"lower":a["lower_u"],"price":a["best_u"],"book":a["book"],"start":r.get::<_,i64>(9)?,"latency":a["seen_ms"]}));
    }
    Ok(items)
}
pub fn show(db: &Connection) -> Result<()> {
    println!("{}", serde_json::to_string_pretty(&snapshot(db)?)?);
    Ok(())
}
pub fn publish(
    path: PathBuf,
    selection: PathBuf,
    board: live_score::Shared,
    rx: mpsc::Receiver<(i64, [i64; 2], usize, &'static str)>,
) {
    let dest = path.with_extension("status.json");
    let tmp = path.with_extension("status.tmp");
    for (pulse, cursors, wallets, odds_state) in rx {
        let result = (|| -> Result<()> {
            let cohort: Value = std::fs::read(&selection)
                .ok()
                .and_then(|b| serde_json::from_slice(&b).ok())
                .unwrap_or(Value::Null);
            let mut db = ro(&path)?;
            let tx = db.transaction()?;
            let mut s = snapshot(&tx)?;
            s["ranking"] = ranking::summary(&tx, &cohort, now_ms())?;
            tx.commit()?;
            s["sports_feed"] = board.lock().unwrap().status();
            s["engine"] = json!({"heartbeat_ms":pulse,"direct":cursors[0],"v5":cursors[1],"wallets":wallets,"version":"v7-paper-8","odds_state":odds_state});
            std::fs::write(&tmp, serde_json::to_vec(&s)?)?;
            std::fs::rename(&tmp, &dest)?;
            Ok(())
        })();
        if let Err(e) = result {
            eprintln!("dashboard snapshot: {e}")
        }
    }
}
