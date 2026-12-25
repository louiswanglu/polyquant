//! Current roster diagnostics. Retrospective scores are never used for ordering.
use super::*;
fn mask(w: &str) -> String {
    if w.len() == 42 && w.is_ascii() {
        format!("{}…{}", &w[..6], &w[38..])
    } else {
        "—".into()
    }
}
fn score(history: f64, lower: f64, capacity: f64, clv: f64) -> f64 {
    // Saturate extreme historical ROI and closing deviations. No Kelly sizing from this score.
    let unit = |x: f64| x.clamp(0., 1.);
    100. * (0.15 * unit(0.5 + history / 0.4)
        + 0.4 * lower
        + 0.2 * capacity
        + 0.25 * unit(0.5 + clv / 0.08))
}
pub fn summary(db: &Connection, selection: &Value, now: i64) -> Result<Value> {
    let updated = selection["updated_ms"].as_i64().unwrap_or(0);
    if updated <= 0 || updated > now || now - updated > 900000 {
        return Ok(json!({"state":"stale","rows":[]}));
    }
    let mut rows = vec![];
    let mut stmt=db.prepare("SELECT count(*),count(s.won),coalesce(sum(s.won),0),
  avg(CASE WHEN json_extract(s.audit,'$.tiers.\"500\".cost_u')>=? THEN 1.0 ELSE 0 END),
  count(m.bid),avg((m.bid+m.ask)*0.5-json_extract(s.audit,'$.best_u'))
  FROM samples s LEFT JOIN v7_marks m ON s.event=m.event AND m.horizon='pre60s' AND m.captured_ms<=?
  WHERE s.wallet=? AND s.segment=? AND s.at>=? AND s.at<=? AND (s.resolved IS NULL OR s.resolved<=?)")?;
    if let Some(models) = selection["model"].as_object() {
        for (w, entry) in models {
            let Some(segments) = entry["segments"].as_object() else {
                continue;
            };
            for (seg, model) in segments {
                let hist = model["holdout_roi"].as_f64();
                let trimmed = model["trimmed_roi"].as_f64();
                let cutoff = model["observed_ms"].as_i64().unwrap_or(0);
                let from =
                    (now - 180 * 86400000i64).max(entry["admitted_ms"].as_i64().unwrap_or(now));
                let (n, done, wins, cap, marks, delta): (
                    i64,
                    i64,
                    i64,
                    Option<f64>,
                    i64,
                    Option<f64>,
                ) = stmt.query_row(
                    params![
                        500 * D - D / 100,
                        now,
                        w.to_lowercase(),
                        seg,
                        from,
                        now,
                        now
                    ],
                    |r| {
                        Ok((
                            r.get(0)?,
                            r.get(1)?,
                            r.get(2)?,
                            r.get(3)?,
                            r.get(4)?,
                            r.get(5)?,
                        ))
                    },
                )?;
                let low = strategy::lower(done, wins) as f64 / D as f64;
                let clv = delta.map(|v| v / D as f64);
                let ready = done >= 100
                    && marks >= 50
                    && marks * 5 >= n * 3
                    && cutoff > 0
                    && cutoff <= updated
                    && updated - cutoff <= 2 * 86400000;
                let rank = match (hist, trimmed, cap, clv) {
                    (Some(h), Some(t), Some(c), Some(a)) if ready => {
                        Some(score(h.min(t), low, c, a))
                    }
                    _ => None,
                };
                rows.push(json!({"wallet":mask(w),"segment":seg,"history":hist,"trimmed":trimmed,"historical_n":model["n"],
 "observations":n,"settled":done,"win_rate":(done>=100).then(||wins as f64/done as f64),"lower":(done>=100).then_some(low),
 "full_500":cap,"marks":marks,"clv_cents":clv.map(|v|v*100.),"score":rank}));
            }
        }
    }
    rows.sort_by(|a, b| {
        b["score"]
            .as_f64()
            .unwrap_or(-1.)
            .total_cmp(&a["score"].as_f64().unwrap_or(-1.))
            .then_with(|| b["settled"].as_i64().cmp(&a["settled"].as_i64()))
    });
    Ok(json!({"state":"ok","rows":rows}))
}
#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn rank_only_when_evidence_is_complete() -> Result<()> {
        let db = Connection::open_in_memory()?;
        strategy::init(&db, 100000 * D)?;
        let t = now_ms();
        let s = json!({"updated_ms":t,"model":{"w":{"admitted_ms":t-1000,"segments":{"s":{"holdout_roi":0.11,"trimmed_roi":0.06,"observed_ms":t-1,"n":200}}}}});
        assert!(summary(&db, &s, t)?["rows"][0]["score"].is_null());
        for i in 0..100 {
            let e = i.to_string();
            db.execute("INSERT INTO samples(event,market,token,wallet,segment,band,at,start,won,resolved,reason,cost,shares,audit) VALUES(?,'m','t','w','s',14,?,?,1,?,'cold_start',0,0,?)",params![e,t-400,t-100,t-1,json!({"best_u":700000000,"tiers":{"500":{"cost_u":500*D}}}).to_string()])?;
            db.execute(
                "INSERT INTO v7_marks VALUES(?,'pre60s',710000000,730000000,1,1,?,'ws')",
                params![e, t - 150],
            )?;
        }
        let r = &summary(&db, &s, t)?["rows"][0];
        assert_eq!(r["full_500"], 1.0);
        assert_eq!(r["clv_cents"], 2.0);
        assert!(r["score"].as_f64().unwrap() > 70.);
        assert_eq!(summary(&db, &s, t + 900001)?["state"], "stale");
        Ok(())
    }
}
