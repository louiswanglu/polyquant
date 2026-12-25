use super::*;
fn setup() -> Result<(Connection, FeedObs, MarketInfo, Quote)> {
    let db = Connection::open_in_memory()?;
    strategy::init(&db, 100000 * D)?;
    let t = now_ms();
    let o = FeedObs {
        id: 1,
        source: "chain".into(),
        stamp: t,
        body: Value::Null,
        wallet: "w".into(),
        condition: "c".into(),
        token: "a".into(),
        side: "BUY".into(),
        tx: "tx".into(),
        price: "0.7".into(),
        size: "1".into(),
        ts_ms: t - 100,
        seen_ms: t,
    };
    let m = MarketInfo {
        event_id: "1".into(),
        event_slug: "game".into(),
        segment: "cs2:series".into(),
        outcome: "A".into(),
        start_ms: t + 120000,
        fee: D / 20,
        token_idx: 0,
        min_order_size: Some(5 * D),
    };
    db.execute_batch("CREATE TABLE books(token,condition,body,epoch,seq,updated_ms,valid)")?;
    let body =
        json!({"asset_id":"a","market":"c","timestamp":t,"asks":[{"price":"0.7","size":"10000"}]});
    db.execute(
        "INSERT INTO books VALUES(?,?,?,?,?,?,1)",
        params!["a", "c", body.to_string(), "epoch", 1, t],
    )?;
    let q = feed::quote_from_ws(&db, "a", "c", t, t, 1500)?;
    Ok((db, o, m, q))
}
fn seed(db: &Connection, n: i64, w: i64, t: i64) -> Result<()> {
    for i in 0..n {
        db.execute("INSERT INTO samples(event,market,token,wallet,segment,band,at,start,won,resolved,reason,cost,shares,audit) VALUES(?,'c','a','w','cs2:series',14,?,?,?,?,'cold_start',0,0,'{}')",params![i.to_string(),t-100000,t-99999,(i<w) as i64,t])?;
    }
    Ok(())
}
fn decision(db: &Connection) -> Result<(String, i64)> {
    Ok(db.query_row(
        "SELECT reason,cost FROM samples WHERE event='game'",
        [],
        |r| Ok((r.get(0)?, r.get(1)?)),
    )?)
}
#[test]
fn forward_only_and_dedup() -> Result<()> {
    let (db, o, mut m, q) = setup()?;
    seed(&db, 100, 100, o.seen_ms + 1)?;
    strategy::record(&db, &o, &m, &q)?;
    assert_eq!(decision(&db)?, ("cold_start".into(), 0));
    m.event_slug.push_str("-more-markets");
    assert_eq!(strategy::record(&db, &o, &m, &q)?, "duplicate_event");
    Ok(())
}
#[test]
fn confidence_edge_and_risk() -> Result<()> {
    for (wins, expected) in [(80, "confidence"), (96, "paper")] {
        let (db, o, mut m, q) = setup()?;
        seed(&db, 100, wins, o.seen_ms - 100)?;
        strategy::record(&db, &o, &m, &q)?;
        let (reason, cost) = decision(&db)?;
        assert_eq!(reason, expected);
        if wins == 96 {
            assert!((499 * D..=500 * D).contains(&cost));
            for i in 1..=4 {
                m.event_slug = format!("match-{i}");
                strategy::record(&db, &o, &m, &q)?;
            }
            let total: i64 = db.query_row("SELECT sum(cost) FROM samples", [], |r| r.get(0))?;
            assert!(total <= 2000 * D && total > 1999 * D);
        }
    }
    Ok(())
}
#[test]
fn expensive_favorite_rejected() -> Result<()> {
    let (db, mut o, m, mut q) = setup()?;
    seed(&db, 100, 96, o.seen_ms - 1)?;
    db.execute("UPDATE samples SET band=18", [])?;
    q.book["asks"][0]["price"] = json!("0.93");
    o.price = "0.93".into();
    strategy::record(&db, &o, &m, &q)?;
    assert_eq!(decision(&db)?.0, "insufficient_edge");
    Ok(())
}
#[test]
fn stale_input_and_report() -> Result<()> {
    let (db, mut o, m, q) = setup()?;
    o.ts_ms -= 20000;
    assert_eq!(strategy::record(&db, &o, &m, &q)?, "expired");
    o.ts_ms += 20000;
    strategy::record(&db, &o, &m, &q)?;
    assert!(strategy::init(&db, 1000 * D).is_err());
    let s = report::snapshot(&db)?;
    assert_eq!(s["recent"][0]["reason"], "cold_start");
    assert_eq!(s["orders"], json!([]));
    assert_eq!(s["unresolved"], 1);
    report::show(&db)
}
#[test]
fn settlement_requires_identity_and_finality() {
    let mut v = json!({"closed":true,"events":[{"id":"1","slug":"match"}],"conditionId":"c","clobTokenIds":["a","b"],"outcomes":["A","B"],"outcomePrices":["1","0"]});
    assert_eq!(strategy::outcome(&v, "c", "a", "1"), None);
    v["umaResolutionStatus"] = json!("resolved");
    assert_eq!(strategy::outcome(&v, "c", "a", "1"), Some(1));
    assert_eq!(strategy::outcome(&v, "c", "b", "1"), Some(0));
    assert_eq!(strategy::outcome(&v, "c", "a", "2"), None);
}
#[test]
fn loss_stop_and_stale_book() -> Result<()> {
    let (db, o, m, mut q) = setup()?;
    seed(&db, 100, 96, o.seen_ms - 1)?;
    db.execute("UPDATE samples SET cost=? WHERE won=0", [500 * D])?;
    q.exchange_ms = o.ts_ms - 1;
    assert_eq!(strategy::record(&db, &o, &m, &q)?, "expired");
    q.exchange_ms = o.ts_ms;
    strategy::record(&db, &o, &m, &q)?;
    assert_eq!(decision(&db)?, ("risk".into(), 0));
    Ok(())
}
#[test]
fn cohort_isolation_and_physical_capacity() -> Result<()> {
    let (db, mut o, m, q) = setup()?;
    seed(&db, 100, 96, o.seen_ms - 1)?;
    o.wallet = "other".into();
    strategy::record(&db, &o, &m, &q)?;
    assert_eq!(decision(&db)?, ("cold_start".into(), 0));
    let a: String = db.query_row("SELECT audit FROM samples WHERE event='game'", [], |r| {
        r.get(0)
    })?;
    let a: Value = serde_json::from_str(&a)?;
    assert!(a["eligible"].is_null());
    assert_eq!(a["tiers"].as_object().unwrap().len(), 10);
    assert!(a["tiers"]["5000"]["cost_u"].as_i64().unwrap() < 5000 * D);
    Ok(())
}
#[test]
fn reasons_and_reopen_keep_baseline() -> Result<()> {
    let (db, mut o, m, q) = setup()?;
    let at = o.seen_ms;
    assert_eq!(reject(&o, at + 4001), Some("seen_ttl"));
    o.ts_ms = at - 12001;
    assert_eq!(reject(&o, at), Some("late_source"));
    o.ts_ms = at - 100;
    strategy::record(&db, &o, &m, &q)?;
    let initial = report::snapshot(&db)?;
    strategy::init(&db, 100000 * D)?;
    let next = report::snapshot(&db)?;
    assert_eq!(initial["enrolled_ms"], next["enrolled_ms"]);
    assert_eq!(
        initial["research"]["shadow"]["since"],
        next["research"]["shadow"]["since"]
    );
    assert_eq!(next["decisions_all"]["cold_start"], 1);
    assert_eq!(next["research"]["model"]["n"], 0);
    assert_eq!(next["last_30d_or_less"]["portfolio"]["settled"], 0);
    Ok(())
}
#[test]
fn delayed_pressure_queue_preserves_frozen_confidence() -> Result<()> {
    let (mut db, o, m, q) = setup()?;
    strategy::record(&db, &o, &m, &q)?;
    let before = stress::summary(&db)?;
    assert_eq!(before["queued"], 1);
    db.execute("UPDATE samples SET won=1,resolved=at+1", [])?;
    strategy::init(&db, 100000 * D)?;
    assert!(stress::drain_one(&mut db)?);
    assert!(!stress::drain_one(&mut db)?);
    let s = stress::summary(&db)?;
    assert_eq!(s["queued"], 0);
    assert_eq!(s["rows"][0]["orders"], 1);
    assert_eq!(s["rows"][1]["orders"], 0);
    assert_eq!(decision(&db)?.1, 0);
    Ok(())
}
#[test]
fn report_works_before_pressure_migration() -> Result<()> {
    let (db, _, _, _) = setup()?;
    db.execute_batch("DROP TABLE stress_epoch")?;
    let s = report::snapshot(&db)?;
    assert!(s["stress"].is_null());
    assert_eq!(s["capital_usd"], 100000.0);
    strategy::init(&db, 100000 * D)?;
    assert_eq!(
        report::snapshot(&db)?["stress"]["rows"]
            .as_array()
            .unwrap()
            .len(),
        8
    );
    Ok(())
}
#[test]
#[ignore]
fn hot_path_profile() -> Result<()> {
    let (db, o, mut m, q) = setup()?;
    seed(&db, 100, 96, o.seen_ms - 1)?;
    let mut times = vec![];
    for i in 0..500 {
        m.event_slug = format!("bench{i}");
        let start = Instant::now();
        assert_eq!(strategy::record(&db, &o, &m, &q)?, "recorded");
        times.push(start.elapsed().as_micros());
    }
    times.sort_unstable();
    println!(
        "500 in-memory decisions us p50={} p95={} p99={}",
        times[249], times[474], times[494]
    );
    Ok(())
}
