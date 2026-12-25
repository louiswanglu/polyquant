"""V7-paper-8 供给上限。使用调用方已验证的同一只读事务，不输出身份。"""


def _intent(db, start, end):
    # 多笔成交和无索引回退合并为一个键；并列首位一并归入高频组。
    keys, wallets, tokens, top, leaders, matched, from_top = db.execute("""
        WITH buys AS (
            SELECT wallet, token, tx, min(seen) first_seen FROM intent_buys
            WHERE seen>=?1 AND seen<?2 GROUP BY wallet, token, tx
        ), totals AS (
            SELECT wallet, count(*) n FROM buys GROUP BY wallet
        ), leaders AS (
            SELECT wallet FROM totals WHERE n=(SELECT max(n) FROM totals)
        ), paired AS (
            SELECT b.wallet FROM samples s JOIN buys b ON b.wallet=lower(s.wallet)
              AND b.token=s.token AND b.tx=lower(json_extract(s.audit,'$.tx'))
            WHERE s.at>=?1 AND s.at<?2 AND b.first_seen<=s.at
        )
        SELECT count(*), (SELECT count(*) FROM totals), count(DISTINCT token),
               (SELECT max(n) FROM totals), (SELECT count(*) FROM leaders),
               (SELECT count(*) FROM paired),
               (SELECT count(*) FROM paired JOIN leaders USING(wallet))
        FROM buys
    """, (start, end)).fetchone()
    return dict(keys=keys, wallets=wallets, tokens=tokens, top_wallet_keys=top,
                tied_leaders=leaders, matched_events=matched, matched_from_leaders=from_top)


def _recent(db, start, end):
    # 决策时证据只读冻结的 n，不拿今天的结算回填昨天。
    events, wallets, segments, known, largest, cold, invalid = db.execute("""
        WITH recent AS (
            SELECT wallet, segment, reason, json_extract(audit,'$.n') n,
                   json_type(audit,'$.n') kind FROM samples WHERE at>=? AND at<?
        )
        SELECT count(*), count(DISTINCT wallet), count(DISTINCT segment), count(n),
               max(n), count(CASE WHEN reason='cold_start' THEN 1 END),
               count(CASE WHEN n IS NOT NULL AND (kind<>'integer' OR n<0 OR
                     (n<100)<>(reason='cold_start')) THEN 1 END)
        FROM recent
    """, (start, end)).fetchone()
    if invalid:
        raise ValueError("inconsistent frozen count")
    outside, extra = db.execute("""
        SELECT count(*), count(CASE WHEN NOT EXISTS (
            SELECT 1 FROM samples s WHERE s.event=q.event AND s.at<?
        ) THEN 1 END) FROM lab_quotes q
        WHERE origin='outside' AND at>=? AND at<?
    """, (end, start, end)).fetchone()
    return dict(start_ms=start, intent=_intent(db, start, end), main_events=events,
                wallets=wallets, segments=segments, cold_start=cold,
                frozen_max_n=largest, missing_n=events-known,
                outside_quotes=outside, outside_only=extra)


def _cohorts(db, start, end):
    # 此处覆盖实验 epoch 前仍可用于建仓的观察，不是验收窗口。
    groups = events = settled = ready = possible = largest = best = 0
    by_wallet_segment, by_segment_band = {}, {}
    rows = db.execute("""
        SELECT wallet, segment, band, count(*),
               count(CASE WHEN resolved<? AND won IN (0,1) AND resolved>at THEN 1 END),
               count(CASE WHEN (resolved IS NULL)<>(won IS NULL) OR
                     resolved<=at OR won NOT IN (0,1) THEN 1 END)
        FROM samples WHERE at>=? AND at<? GROUP BY wallet, segment, band
    """, (end, start, end))
    for wallet, segment, band, count, done, invalid in rows:
        if invalid or not wallet or not segment or type(band) is not int:
            raise ValueError("inconsistent cohort")
        groups += 1
        events += count
        settled += done
        ready += done >= 100
        possible += count >= 100
        largest = max(largest, count)
        best = max(best, done)
        for totals, key in ((by_wallet_segment, (wallet, segment)),
                            (by_segment_band, (segment, band))):
            totals[key] = totals.get(key, 0) + count
    return dict(start_ms=start, groups=groups, events=events, settled=settled,
                max_settled=best, max_events=largest, groups_at_100=ready,
                groups_with_100_even_if_pending_settle=possible,
                min_new_even_if_pending_settle=max(0, 100-largest),
                max_events_without_band=max(by_wallet_segment.values(), default=0),
                max_events_without_wallet=max(by_segment_band.values(), default=0))


def summarize(db, snapshot, epoch, end, day):
    if snapshot["engine"]["version"] != "v7-paper-8" or snapshot["min_cohort"] != 100:
        raise ValueError("unknown cohort protocol")
    return dict(recent=_recent(db, max(epoch, end-day), end),
                rolling_180d=_cohorts(db, end-180*day, end),
                note="意向键非赛事，旁路不计仓；组上限假设待定全结算且不滚出，仅衡量供给。")
