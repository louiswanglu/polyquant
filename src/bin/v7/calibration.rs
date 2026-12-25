//! Forward research only: never authorize an order or re-fit an old prediction.
use super::*;

const MIN_N: i64 = 100;
const HISTORY_MS: i64 = 180 * 86_400_000;

pub fn forecast(
    db: &Connection,
    wallet: &str,
    segment: &str,
    best: i64,
    seen: i64,
) -> Result<Value> {
    if !(1..D).contains(&best) || seen <= 0 {
        return Err("invalid calibration inputs".into());
    }
    // Every event contributes once, to its most specific matching tier.
    let mut stmt = db.prepare(
        "SELECT CASE WHEN segment<>? THEN 0 WHEN wallet<>? THEN 1 ELSE 2 END,
                count(*),sum(won) FROM samples
         WHERE band=? AND resolved<? AND at>=? AND resolved>at AND won IN (0,1)
         GROUP BY 1",
    )?;
    let mut rows = stmt.query(params![
        segment,
        wallet,
        best / (D / 20),
        seen,
        seen - HISTORY_MS
    ])?;
    let mut groups = [(0i64, 0i64); 3];
    while let Some(row) = rows.next()? {
        groups[row.get::<_, i64>(0)? as usize] = (row.get(1)?, row.get(2)?);
    }
    // Fixed pseudo-counts, not tuned on the evaluation window. Empty tiers pass through.
    let mut p = i128::from(best);
    for ((n, w), strength) in groups.into_iter().zip([100i128, 60, 40]) {
        p = (p * strength + i128::from(w) * i128::from(D)) / (strength + i128::from(n));
    }
    Ok(json!({"version":1,"market_u":best,"p_u":p as i64,
        "band_n":groups[0].0,"segment_n":groups[1].0,"wallet_n":groups[2].0}))
}

pub fn summary(db: &Connection) -> Result<Value> {
    // Paired comparison against the same best ask known at decision time.
    let mut stmt = db.prepare(
        "SELECT won,json_extract(audit,'$.forecast.p_u'),json_extract(audit,'$.forecast.market_u')
         FROM samples WHERE won IN (0,1) AND resolved>at AND resolved<=?
         AND json_extract(audit,'$.forecast.version')=1",
    )?;
    let mut rows = stmt.query([now_ms()])?;
    let mut bins = [(0i64, 0i64, 0f64); 10];
    let (mut n, mut high_n, mut high_wins) = (0i64, 0i64, 0i64);
    let (mut loss, mut baseline) = (0., 0.);
    while let Some(row) = rows.next()? {
        let y: i64 = row.get(0)?;
        let (Some(p), Some(m)) = (row.get::<_, Option<i64>>(1)?, row.get::<_, Option<i64>>(2)?)
        else {
            continue;
        };
        if !(0..=D).contains(&p) || !(1..D).contains(&m) {
            continue;
        }
        let bin = &mut bins[(p * 10 / D).min(9) as usize];
        if p >= 3 * D / 4 {
            high_n += 1;
            high_wins += y;
        }
        let prob = p as f64 / D as f64;
        bin.0 += 1;
        bin.1 += y;
        bin.2 += prob;
        n += 1;
        loss += (prob - y as f64).powi(2);
        baseline += (m as f64 / D as f64 - y as f64).powi(2);
    }
    let mut abs_error = 0.;
    let mut calibration = Vec::new();
    for (i, (count, wins, sum)) in bins.into_iter().enumerate() {
        abs_error += (sum - wins as f64).abs();
        calibration.push(json!({"from":i as f64/10.,"n":count,
            "mean_p":(count>=20).then(||sum/count as f64),
            "win_rate":(count>=20).then(||wins as f64/count as f64)}));
    }
    let mean = |total: f64| (n >= MIN_N).then(|| total / n as f64);
    Ok(
        json!({"n":n,"min_n":MIN_N,"ready":n>=MIN_N,"brier":mean(loss),
        "market_brier":mean(baseline),"brier_gain":mean(baseline-loss),
        "ece":mean(abs_error),"bins":calibration,"high_n":high_n,"high_wins":high_wins,
        "high_win_rate":(high_n>=MIN_N).then(||high_wins as f64/high_n as f64)}),
    )
}

#[cfg(test)]
mod tests {
    use super::*;

    fn db() -> Result<Connection> {
        let db = Connection::open_in_memory()?;
        db.execute_batch("CREATE TABLE samples(wallet,segment,band,at,resolved,won,audit)")?;
        Ok(db)
    }

    #[test]
    fn strictly_past_disjoint_layers() -> Result<()> {
        let db = db()?;
        let seen = HISTORY_MS + 20;
        let predict = || forecast(&db, "w", "s", D / 2, seen);
        assert_eq!(predict()?["p_u"], D / 2);
        for (w, s, band, at, t) in [
            ("w", "s", 10, 30, seen),
            ("w", "s", 10, 30, seen + 1),
            ("w", "s", 10, 10, 40),
            ("w", "s", 11, 30, 40),
            ("w", "s", 10, 30, 40),
            ("w", "other", 10, 30, 40),
            ("other", "s", 10, 30, 40),
        ] {
            db.execute(
                "INSERT INTO samples VALUES(?,?,?,?,?,1,'{}')",
                params![w, s, band, at, t],
            )?;
        }
        let f = predict()?;
        for key in ["band_n", "segment_n", "wallet_n"] {
            assert_eq!(f[key], 1);
        }
        assert!(f["p_u"].as_i64().unwrap() > D / 2);
        assert_eq!(summary(&db)?["n"], 0);
        Ok(())
    }

    #[test]
    fn paired_scores_and_suppression() -> Result<()> {
        let db = db()?;
        let a = json!({"forecast":{"version":1,"market_u":D/2,"p_u":3*D/4}}).to_string();
        for i in 0..100 {
            db.execute(
                "INSERT INTO samples VALUES('w','s',10,30,40,?,?)",
                params![i % 4 != 0, a],
            )?;
            if i == 98 {
                let s = summary(&db)?;
                assert!(s["high_win_rate"].is_null() && s["brier"].is_null());
            }
        }
        let s = summary(&db)?;
        assert_eq!(s["high_win_rate"], 0.75);
        assert_eq!(s["brier"], 0.1875);
        assert_eq!(s["brier_gain"], 0.0625);
        assert_eq!(s["ece"], 0.0);
        assert_eq!(s["bins"][7]["n"], 100);
        Ok(())
    }
}
