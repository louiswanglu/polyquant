//! Forward checks for actual paper orders. Never consumes lab_quotes or capacity tiers.
use super::*;
const DAY: i64 = 86_400_000;
const MONTH: i64 = 30 * DAY;
pub fn init(db: &Connection) -> Result<()> {
    db.execute_batch("CREATE TABLE IF NOT EXISTS lab_pulses(slot INTEGER PRIMARY KEY);")?;
    Ok(())
}
pub fn beat(db: &Connection, at: i64) -> Result<()> {
    db.execute("INSERT OR IGNORE INTO lab_pulses VALUES(?)", [at / 300000])?;
    Ok(())
}
pub fn evaluate(db: &Connection, now: i64, capital: i64) -> Result<Value> {
    let since = db.query_row("SELECT at FROM lab_epoch WHERE id=1", [], |r| {
        r.get::<_, i64>(0)
    })?;
    let mut stages = vec![];
    for (months, goal, min_samples, min_rate) in [(3, 10000, 500, 0.75), (6, 100000, 2000, 0.80)] {
        let start = now - months * MONTH;
        let from = start.max(since);
        let covered: i64 = db.query_row(
            "SELECT count(*) FROM lab_pulses WHERE slot>=? AND slot<?",
            params![(from + 299999) / 300000, now / 300000],
            |r| r.get(0),
        )?;
        let slots = now / 300000 - (from + 299999) / 300000;
        let coverage = (slots > 0).then(|| covered as f64 / slots as f64);
        let mut monthly = vec![0i128; months as usize];
        let mut slow_profit = vec![0i128; months as usize];
        let mut equity = capital as i128;
        let mut peak = equity;
        let mut dd = 0.0f64;
        let (mut wins, mut cost, mut total) = (0i64, 0i128, 0i64);
        let mut delays = vec![];
        let mut stmt=db.prepare("SELECT won,cost,shares,resolved,json_extract(audit,'$.seen_ms') FROM samples WHERE cost>0 AND at>=? AND resolved>=? AND resolved<? AND won IN (0,1) ORDER BY resolved,rowid")?;
        let mut rows = stmt.query(params![from, from, now])?;
        while let Some(r) = rows.next()? {
            let w: i64 = r.get(0)?;
            let c = r.get::<_, i64>(1)? as i128;
            let net = r.get::<_, i64>(2)? as i128 * w as i128 - c;
            let period = ((r.get::<_, i64>(3)? - start) / MONTH) as usize;
            monthly[period] += net;
            if !r
                .get::<_, Option<i64>>(4)?
                .is_some_and(|ms| (0..300).contains(&ms))
            {
                slow_profit[period] += net.max(0);
            }
            equity += net;
            peak = peak.max(equity);
            dd = dd.max((peak - equity) as f64 / peak as f64);
            wins += w;
            cost += c;
            total += 1;
            if let Some(ms) = r.get::<_, Option<i64>>(4)?.filter(|ms| *ms >= 0) {
                delays.push(ms)
            }
        }
        delays.sort_unstable();
        let p95 = (!delays.is_empty()).then(|| delays[(delays.len() * 95).div_ceil(100) - 1]);
        let rate = (total > 0).then(|| wins as f64 / total as f64);
        let roi = (cost > 0).then(|| monthly.iter().sum::<i128>() as f64 / cost as f64);
        let completed = ((now - since).max(0) / MONTH).min(months);
        let passed_periods = monthly
            .iter()
            .rev()
            .take(completed as usize)
            .filter(|&&n| n >= goal as i128 * D as i128)
            .count();
        // Remove gains on slow decisions but retain their losses. Never use fast-only PnL.
        let robust = monthly
            .iter()
            .zip(&slow_profit)
            .rev()
            .take(completed as usize)
            .filter(|(p, s)| **p - **s >= goal as i128 * D as i128)
            .count();
        let conservative = (total >= 100).then(|| strategy::lower(total, wins) as f64 / D as f64);
        let qualified = since <= start
            && robust == months as usize
            && conservative.is_some_and(|p| p >= min_rate)
            && coverage.is_some_and(|c| c >= 0.99)
            && total >= min_samples
            && rate.is_some_and(|p| p >= min_rate)
            && roi.is_some_and(|r| r >= 0.03)
            && dd < 0.10
            && passed_periods == months as usize
            && delays.len() == total as usize
            && p95.is_some_and(|ms| ms < 300);
        stages.push(json!({"robust_periods":robust,"lower":conservative,"slow_profit":slow_profit.iter().sum::<i128>() as f64/D as f64,"goal":goal,"days":months*30,"coverage":coverage,"completed":((now-since).max(0)/MONTH).min(months),"periods":months,"passed_periods":passed_periods,
 "settled":total,"minimum":min_samples,"rate":rate,"required_rate":min_rate,"roi":roi,"drawdown":(total>0).then_some(dd),"p95":p95,"qualified":qualified}));
    }
    Ok(json!(stages))
}
#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn late_winners_do_not_fund_target() -> Result<()> {
        let db = Connection::open_in_memory()?;
        strategy::init(&db, 100000 * D)?;
        let now = now_ms();
        db.execute("UPDATE lab_epoch SET at=?", [now - 91 * DAY])?;
        for (i, ms) in [Some(299), Some(300), None].into_iter().enumerate() {
            let t = now - (1 + i as i64 * 30) * DAY;
            db.execute("INSERT INTO samples(event,market,token,wallet,segment,band,at,start,won,resolved,reason,cost,shares,audit) VALUES(?,'c','a','w','s',14,?,?,1,?,'paper',?,?,?)",params![i.to_string(),t-500,t-100,t,100*D,10100*D,json!({"seen_ms":ms}).to_string()])?;
        }
        let r = &evaluate(&db, now, 100000 * D)?[0];
        assert_eq!(r["passed_periods"], 3);
        assert_eq!(r["robust_periods"], 1);
        assert_eq!(r["slow_profit"], 20000.0);
        assert_eq!(r["qualified"], false);
        Ok(())
    }
    #[test]
    fn lab_and_missing_time_never_qualify() -> Result<()> {
        let db = Connection::open_in_memory()?;
        strategy::init(&db, 100000 * D)?;
        let now = now_ms();
        beat(&db, now)?;
        beat(&db, now)?;
        db.execute("INSERT INTO lab_quotes(event,market,token,identity,segment,origin,at,start,cost,shares,won) VALUES('e','m','t','i','s','outside',1,2,10,20,1)",[])?;
        let s = evaluate(&db, now, 100000 * D)?;
        assert_eq!(s[0]["settled"], 0);
        assert_eq!(s[0]["qualified"], false);
        assert!(s[1]["roi"].is_null());
        Ok(())
    }
    #[test]
    fn loss_drawdown_and_time_bounds() -> Result<()> {
        let db = Connection::open_in_memory()?;
        strategy::init(&db, 10000 * D)?;
        let now = now_ms();
        db.execute("UPDATE lab_epoch SET at=?", [now - 200 * DAY])?;
        for (i, delta) in [91 * DAY, DAY, 0].into_iter().enumerate() {
            db.execute("INSERT INTO samples(event,market,token,wallet,segment,band,at,start,won,resolved,reason,cost,shares,audit) VALUES(?,'c','a','w','s',14,?,?,0,?,'paper',?,?,'{}')",params![i.to_string(),now-delta-500,now-delta-100,now-delta,50*D,60*D])?;
        }
        let s = evaluate(&db, now, 10000 * D)?;
        assert_eq!(s[0]["settled"], 1);
        assert_eq!(s[1]["settled"], 2);
        assert_eq!(s[0]["drawdown"], json!(0.005));
        assert_eq!(s[0]["roi"], json!(-1.));
        Ok(())
    }
}
