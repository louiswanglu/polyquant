"""Read-only V6 paper execution dashboard. Loopback only; no trading controls."""

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from html import escape
from datetime import datetime, timezone, timedelta
import gzip
import hashlib
import json
import re
import threading
import time
from pathlib import Path

from dashboard_nav import CSS as NAV_CSS, ICON_LINK, ICON_SVG, version_bar


def fmt_ts(ms, tz_offset_hours=8):
    try:
        tz = timezone(timedelta(hours=tz_offset_hours))
        return datetime.fromtimestamp(int(ms) / 1000, tz).strftime("%m-%d %H:%M:%S")
    except (TypeError, ValueError, OverflowError, OSError):
        return "—"


STATUS = {"pending": "待结算", "won": "获胜", "lost": "亏损", "rejected": "拒绝"}

# Plain-language labels for the rejection gate that fired.
REASON_ZH = {
    "source_usd_below_min": "源批次金额低于门槛（聪明钱包这一笔买得太小）",
    "unsupported_or_inactive": "非目标市场或市场不可交易",
    "duplicate_event": "同一事件已有订单",
    "duplicate": "重复信号",
    "price_chase": "盘口已追不上源价（超过 0.02 追价上限）",
    "common_price_or_size": "价格或数量超过公共边界（如 ≥ $0.90）",
    "stale_signal": "信号超过 60 秒",
    "stale_exchange_book": "交易所盘口时间超过 5 秒",
    "not_prematch": "比赛已开始/已收盘前不可下单",
    "wallet_limit": "同钱包未结算订单已达上限",
    "sport_limit": "同 segment 未结算订单已达上限",
    "budget": "预算/敞口不足",
    "day_stop": "当日止损",
    "drawdown_stop": "回撤止损",
    "insufficient_depth": "盘口深度不足，无法填满订单",
    "below_minimum": "成交份额低于市场最小订单量",
    "invalid_book": "盘口数据无效",
    "book_fetch_error": "盘口获取失败",
    "market_mismatch": "市场身份不匹配",
    "no_open_market": "无开放市场",
    "not_found": "未找到市场",
    "interrupted": "进程中断（processing 订单被恢复时拒绝）",
    "source_gate_error": "源批次计算错误",
    "fastest_source_missing": "fastest 15 秒窗口内未找到同源",
    "fastest_source_error": "fastest 源仲裁错误",
    "clock_error": "时钟异常",
    "premature_request": "请求早于延迟窗口",
    "meta_fetch_error": "市场元数据获取失败",
    "market_fetch_error": "市场获取失败",
    "book_fetch_error": "盘口获取失败",
    "invalid_source": "源价格/数量无效",
    "invalid_source_batch": "源批次数据无效",
}


def fmt_age(ms):
    try:
        s = int(ms) / 1000
    except (TypeError, ValueError):
        return "—"
    if s < 60: return f"{int(s)} 秒"
    if s < 3600: return f"{s/60:.1f} 分钟"
    if s < 86400: return f"{s/3600:.1f} 小时"
    return f"{s/86400:.1f} 天"


GATE_DETAIL_ZH = {
    "market_closed": "市场已关闭",
    "market_inactive": "市场未激活",
    "not_accepting_orders": "市场不接受订单",
    "segment_not_target": "不属于目标 segment",
    "source_price_at_or_above_boundary": "源批次价 ≥ $0.90 上限",
    "fill_vwap_at_or_above_boundary": "模拟成交均价 ≥ $0.90 上限",
    "other": "其他",
}


def zh_detail(k):
    return GATE_DETAIL_ZH.get(k, t(k))


def zh_reason(k):
    label = REASON_ZH.get(k)
    return f"{label}（{k}）" if label else t(k)



def t(v):
    return "—" if v is None or v == "" else escape(str(v))


def fmt_num(v, digits=4):
    """Compact decimal display: round to `digits`, trim trailing zeros."""
    if v is None or v == "":
        return "—"
    try:
        x = float(v)
    except (TypeError, ValueError):
        return t(v)
    s = f"{x:.{digits}f}"
    if "." in s:
        s = s.rstrip("0").rstrip(".")
    return t(s)


def money(v, digits=2):
    """USD display: 2 decimals with thousands separators; dash when missing."""
    if v is None or v == "":
        return "—"
    try:
        x = float(v)
    except (TypeError, ValueError):
        return t(v)
    return f"{x:,.{digits}f}"


def pct(v, digits=1):
    if v is None or v == "":
        return "—"
    try:
        return f"{float(v):.{digits}f}%"
    except (TypeError, ValueError):
        return t(v) + "%"



def wallet_quality_data(selection_path="../v4/data/selection.json", research_path="../v4/data/research.sqlite"):
    """Read-only V4 wallet quality research: selection model stats + latest research report."""
    out = {"available": False, "error": None, "updated_ms": None, "model": [], "control": [],
           "research_stamp_ms": None}
    try:
        sel = json.loads(Path(selection_path).read_text())
    except Exception as e:  # noqa: BLE001
        out["error"] = str(e)
        return out
    out["available"] = True
    out["updated_ms"] = sel.get("updated_ms")
    wallets = {}
    for cohort in ("model", "control"):
        for w, info in (sel.get(cohort) or {}).items():
            addr = w.lower()
            row = {"wallet": addr, "cohort": cohort, "admitted_ms": info.get("admitted_ms"), "segments": []}
            for seg, st in (info.get("segments") or {}).items():
                d = {k: st.get(k) for k in (
                    "n", "train_n", "holdout_n", "win_rate", "holdout_win_rate",
                    "train_roi", "holdout_roi", "trimmed_roi")}
                d["segment"] = seg
                row["segments"].append(d)
            wallets[addr] = row
            out[cohort].append(row)
    # Latest V4 research report per roster wallet (read-only sqlite).
    try:
        import sqlite3
        conn = sqlite3.connect("file:" + str(Path(research_path).resolve()) + "?mode=ro", uri=True)
        for addr, row in wallets.items():
            r = conn.execute("SELECT stamp, report FROM history WHERE wallet=? ORDER BY stamp DESC LIMIT 1", (addr,)).fetchone()
            if not r:
                continue
            stamp, report = r[0], json.loads(r[1])
            b = report.get("behavior") or {}
            row["research"] = {"stamp": stamp, "complete": report.get("complete"),
                "trade_count": report.get("trade_count"), "coverage": report.get("coverage"),
                "events": b.get("events"), "resolved_events": b.get("resolved_events"),
                "gross_roi": b.get("gross_roi"), "trimmed_gross_roi": b.get("trimmed_gross_roi"),
                "history_verified": b.get("history_verified"), "reasons": b.get("reasons") or [],
                "segments": []}
            for seg, sv in (report.get("segments") or {}).items():
                p = sv.get("profile") or {}
                row["research"]["segments"].append({"segment": seg, "events": p.get("events"),
                    "resolved_events": p.get("resolved_events"), "gross_roi": p.get("gross_roi"),
                    "trimmed_gross_roi": p.get("trimmed_gross_roi"), "reasons": p.get("reasons") or []})
        conn.close()
    except Exception as e:  # noqa: BLE001
        out["error"] = "research: " + str(e)
    return out


def wallet_quality_html(wq, s=None):
    if not wq:
        return ""
    if not wq.get("available"):
        return f'<section><h2>钱包历史质量</h2><p>V4 数据不可用：{t(wq.get("error"))}</p></section>'
    def roi(v):
        if v is None:
            return "—"
        try:
            return f"{float(v) * 100:.1f}%"
        except (TypeError, ValueError):
            return t(v)
    rows = ""
    for x in (wq.get("model") or []):
        res = x.get("research") or {}
        rows += (f'<tr><td>{t(x.get("wallet"))}</td><td>{t(res.get("events"))}</td><td>{t(res.get("resolved_events"))}</td>'
                 f'<td>{roi(res.get("gross_roi"))}</td><td>{roi(res.get("trimmed_gross_roi"))}</td>'
                 f'<td>{t("、".join(res.get("reasons") or [])) or "—"}</td><td>{t(res.get("stamp"))}</td></tr>')
    model_table = ('<div class="scroll"><table><thead><tr><th>model 钱包</th><th>历史事件</th><th>已结算</th>'
                   '<th>gross ROI</th><th>trimmed ROI</th><th>V4 否选原因</th><th>报告 stamp</th></tr></thead><tbody>'
                   + (rows or '<tr><td colspan="7">暂无 model 钱包</td></tr>') + '</tbody></table></div>')
    seg_rows = ""
    for x in (wq.get("model") or []):
        for sg in (x.get("segments") or []):
            seg_rows += (f'<tr><td>{t(x.get("wallet"))}</td><td>{t(sg.get("segment"))}</td><td>{t(sg.get("n"))}</td>'
                         f'<td>{pct(None if sg.get("win_rate") is None else float(sg.get("win_rate")) * 100)}</td>'
                         f'<td>{pct(None if sg.get("holdout_win_rate") is None else float(sg.get("holdout_win_rate")) * 100)}</td>'
                         f'<td>{roi(sg.get("holdout_roi"))}</td><td>{roi(sg.get("trimmed_roi"))}</td></tr>')
    seg_table = ('<div class="scroll"><table><thead><tr><th>model 钱包</th><th>segment</th><th>历史事件</th>'
                 '<th>胜率</th><th>留出胜率</th><th>留出 ROI</th><th>trimmed ROI</th></tr></thead><tbody>'
                 + (seg_rows or '<tr><td colspan="7">暂无 model 历史分段</td></tr>') + '</tbody></table></div>')
    arm = ""
    for p in ((s or {}).get("pools") or []):
        if p.get("name") == "model":
            arm = (f'<p>V6 model 观察臂：已接受状态 {t(p.get("statuses"))} · 未结算成本 ${money(p.get("exposure_usd"))}'
                   f' · 已实现净损益 ${money(p.get("realized_net_usd"))} · 可用现金 ${money(p.get("cash_usd"))}</p>')
    return (f'<section><h2>钱包历史质量（V4 research，仅历史回测，不是前向证据）</h2>'
            f'<p>selection updated_ms {t(wq.get("updated_ms"))}。V4 的 model 候选钱包用 CS2 历史样本筛出；'
            f'高胜率 ≠ 高 ROI（高胜率常来自高价位低赔率）。</p>'
            f'<h3>model 钱包历史（按 selection 的 segment 统计）</h3>{seg_table}'
            f'<h3>model 钱包 V4 research 报告</h3>{model_table}{arm}</section>')


def pool_event_compare(s):
    """Pure presentation: per-pool event-level comparison from accepted_orders.
    Event = condition|outcome (or event_slug + outcome); a pool sees one row per event.
    """
    acc = s.get("accepted_orders") or []
    pools = ["api", "chain", "fastest", "direct"]
    stats = {p: {"pool": p, "events": 0, "settled": 0, "won": 0, "lost": 0, "pending": 0,
                 "net_usd": 0.0, "exposed_usd": 0.0, "vwap_sum": 0.0, "vwap_n": 0,
                 "lat_sum": 0.0, "lat_n": 0} for p in pools}
    seen = set()
    for x in acc:
        p = x.get("pool_actual") or x.get("pool")
        if p not in stats:
            continue
        key = (p, str(x.get("event_slug") or x.get("event")), str(x.get("outcome") or ""))
        if key in seen:
            continue
        seen.add(key)
        st = stats[p]
        st["events"] += 1
        status = x.get("status")
        if status == "won": st["won"] += 1; st["settled"] += 1
        elif status == "lost": st["lost"] += 1; st["settled"] += 1
        elif status == "pending": st["pending"] += 1
        try: st["net_usd"] += float(x.get("net_usd") or 0)
        except (TypeError, ValueError): pass
        try: st["exposed_usd"] += float(x.get("cost_usd") or 0) if status == "pending" else 0
        except (TypeError, ValueError): pass
        v = x.get("vwap_u")
        if v is None: v = x.get("price_vwap")
        try:
            vv = float(v); vv = vv / 1e9 if vv > 2 else vv
            st["vwap_sum"] += vv; st["vwap_n"] += 1
        except (TypeError, ValueError): pass
        try:
            ts = float(x.get("ts_ms") or 0); fill = float(x.get("fill_ms") or 0)
            if ts and fill: st["lat_sum"] += (fill - ts) / 1000.0; st["lat_n"] += 1
        except (TypeError, ValueError): pass
    rows = []
    for p in pools:
        st = stats[p]
        settle = st["settled"]
        rows.append({"pool": p, "events": st["events"], "settled": settle, "won": st["won"],
                     "lost": st["lost"], "pending": st["pending"], "net_usd": st["net_usd"],
                     "exposed_usd": st["exposed_usd"],
                     "win_rate_pct": (100.0*st["won"]/settle) if settle else None,
                     "avg_vwap": (st["vwap_sum"]/st["vwap_n"]) if st["vwap_n"] else None,
                     "avg_latency_s": (st["lat_sum"]/st["lat_n"]) if st["lat_n"] else None})
    return rows


def pool_event_compare_html(rows):
    tr = ""
    for r in rows:
        wr = "—" if r.get("win_rate_pct") is None else f'{r["win_rate_pct"]:.1f}%'
        tr += (f'<tr><td><b>{t(r["pool"])}</b></td><td>{t(r["events"])}</td><td>{t(r["settled"])}</td>'
               f'<td>{t(r["won"])}</td><td>{t(r["lost"])}</td><td>{t(r["pending"])}</td>'
               f'<td>{wr}</td><td>{money(r["net_usd"])}</td><td>{money(r["exposed_usd"])}</td>'
               f'<td>{fmt_num(r.get("avg_vwap"), 4)}</td><td>{fmt_num(r.get("avg_latency_s"), 1)}</td></tr>')
    return ('<section><h2>按池事件级对比（独立事件去重；最终判断看这个表）</h2>'
            '<p>每个池按 (事件, 结果) 去重；同一事件多池不算多份独立证据。净额与胜率只算已结算事件；'
            '胜率不含 pending；延迟=成交时刻−源信号时刻。</p>'
            '<div class="scroll"><table><thead><tr><th>池</th><th>事件</th><th>已结算</th><th>赢</th><th>输</th>'
            '<th>待结算</th><th>胜率</th><th>净额 USD</th><th>敞口 USD</th><th>平均 vwap</th><th>平均延迟 s</th>'
            '</tr></thead><tbody>' + tr + '</tbody></table></div></section>')


def _p50(vals):
    """Nearest-rank median of ints; None when empty."""
    if not vals:
        return None
    a = sorted(vals)
    return a[(len(a) - 1) // 2]


def latency_breakdown(s):
    """Per-pool median latency segments from accepted_orders (pure display).

    ts_ms -> seen_ms (V5 report) -> ingest_ms (V6 picked it up) -> meta_ms
    (Gamma market metadata) -> fill_ms (quote/WS book read). For fastest,
    ingest_ms is the moment the 15s arbitration window closed, so seen->ingest
    is the deliberate wait, not queue jitter.
    """
    acc = s.get("accepted_orders") or []
    segs = ["report", "ingest", "meta", "quote"]
    buckets = {}
    for x in acc:
        p = x.get("pool_actual") or x.get("pool") or "?"
        try:
            ts, seen, ing = int(x.get("ts_ms") or 0), int(x.get("seen_ms") or 0), int(x.get("ingest_ms") or 0)
            meta, fill = int(x.get("meta_ms") or 0), int(x.get("fill_ms") or 0)
        except (TypeError, ValueError):
            continue
        if not (ts and seen and ing and meta and fill):
            continue
        b = buckets.setdefault(p, {k: [] for k in segs + ["e2e"]})
        b["report"].append(max(0, seen - ts))
        b["ingest"].append(max(0, ing - seen))
        b["meta"].append(max(0, meta - ing))
        b["quote"].append(max(0, fill - meta))
        b["e2e"].append(max(0, fill - ts))
    rows = []
    for p, b in buckets.items():
        rows.append({"pool": p, "n": len(b["e2e"]), **{k: _p50(b[k]) for k in segs + ["e2e"]}})
    return rows


def latency_breakdown_html(rows):
    tr = "".join(
        f'<tr><td><b>{t(r["pool"])}</b></td><td>{t(r["n"])}</td><td>{t(r["report"])}</td>'
        f'<td>{t(r["ingest"])}</td><td>{t(r["meta"])}</td><td>{t(r["quote"])}</td>'
        f'<td>{t(r["e2e"])}</td></tr>' for r in rows
    ) or '<tr><td colspan="7">暂无已接受订单延迟样本</td></tr>'
    return ('<section><h2>延迟拆解（按池中位数，毫秒）</h2>'
            '<p>报告 = 观察到 V5 采样点；入队 = V6 开始处理；元数据 = Gamma 市场信息；'
            '盘口 = 盘口报价读取到成交时点；端到端 = 填充 − 源信号。'
            'fastest 的入队段包含 15 秒仲裁窗口的主动等待。</p>'
            '<div class="scroll"><table><thead><tr><th>池</th><th>n</th><th>报告 ms</th><th>入队 ms</th>'
            '<th>元数据 ms</th><th>盘口 ms</th><th>端到端 ms</th></tr></thead>'
            '<tbody>' + tr + '</tbody></table></div></section>')


def _version_num(version):
    """'v6-rust-paper-26' -> 26; None when the version is missing/unparseable."""
    m = re.search(r"paper-(\d+)$", str(version or ""))
    return int(m.group(1)) if m else None


def latency_version_compare(s):
    """v25-and-earlier baseline vs v26 (latency optimization) accepted orders.

    Per cohort: n accepted orders, WS quote share, and median ms for each
    latency segment. Empty cohorts are still returned so the table shows
    "waiting for the first v26 sample" instead of disappearing.
    """
    acc = s.get("accepted_orders") or []
    cohorts = [
        ("base", "v25 及以前（旧）", lambda n: n is not None and n <= 25),
        ("opt", "v26 及以后（延迟优化后）", lambda n: n is not None and n >= 26),
    ]
    segs = ["report", "ingest", "meta", "quote"]
    rows = []
    for key, label, pred in cohorts:
        xs = [x for x in acc if pred(_version_num(x.get("version")))]
        buckets = {k: [] for k in segs + ["e2e"]}
        for x in xs:
            try:
                ts, seen, ing = int(x.get("ts_ms") or 0), int(x.get("seen_ms") or 0), int(x.get("ingest_ms") or 0)
                meta, fill = int(x.get("meta_ms") or 0), int(x.get("fill_ms") or 0)
            except (TypeError, ValueError):
                continue
            if not (ts and seen and ing and meta and fill):
                continue
            buckets["report"].append(max(0, seen - ts))
            buckets["ingest"].append(max(0, ing - seen))
            buckets["meta"].append(max(0, meta - ing))
            buckets["quote"].append(max(0, fill - meta))
            buckets["e2e"].append(max(0, fill - ts))
        rows.append({"key": key, "label": label, "n": len(xs),
                     "ws": sum(1 for x in xs if x.get("quote_source") == "ws"),
                     "ws_pct": (100.0 * sum(1 for x in xs if x.get("quote_source") == "ws") / len(xs)) if xs else None,
                     **{k: _p50(buckets[k]) for k in segs + ["e2e"]}})
    return rows


def _ms_delta(opt, base):
    if opt is None or base is None:
        return "—"
    d = opt - base
    return ("+" if d > 0 else "") + f"{d}"


def latency_version_compare_html(rows):
    tr = ""
    for r in rows:
        ws = "—" if r.get("ws_pct") is None else f'{r["ws_pct"]:.1f}%'
        tr += (f'<tr><td><b>{t(r["label"])}</b></td><td>{t(r["n"])}</td><td>{ws}</td>'
               f'<td>{t(r["report"])}</td><td>{t(r["ingest"])}</td><td>{t(r["meta"])}</td>'
               f'<td>{t(r["quote"])}</td><td>{t(r["e2e"])}</td></tr>')
    by = {r["key"]: r for r in rows}
    opt, base = by.get("opt") or {}, by.get("base") or {}
    has_delta = bool(opt.get("n")) and bool(base.get("n"))
    delta = "".join(
        f'<td>{_ms_delta(opt.get(k), base.get(k)) if has_delta else "—"}</td>'
        for k in ("report", "ingest", "meta", "quote", "e2e"))
    note = ('<p>旧 = v25 及以前已接受订单（小样本、混合旧版本）；新 = v26 延迟优化后。'
            '每格为按池中位数毫秒（全池合并）；WS 占比 = quote_source=ws 的已接受订单比例。'
            '新版本尚无已接受订单时，该行 n=0，Δ 暂不显示；收到第一笔后自动出现对比。</p>')
    # With no v26 sample yet the Δ row is five dashes with no meaning: show one
    # explainer line instead of a table whose body is only "—" (looks broken).
    if has_delta:
        delta_block = ('<h3>Δ 新 − 旧（中位毫秒，负值 = 更快）</h3>'
                       '<div class="scroll"><table><thead><tr><th>报告</th><th>入队</th><th>元数据</th>'
                       '<th>盘口</th><th>端到端</th></tr></thead><tbody><tr>' + delta + '</tr>'
                       '</tbody></table></div>')
    else:
        delta_block = ('<p class="wait-note">Δ 新 − 旧 暂无：v26 及以后还没有已接受订单样本，'
                       '收到第一笔后此表自动出现。</p>')
    return ('<section><h2>延迟优化前后对比（v25 及以前 vs v26 及以后）</h2>' + note +
            '<div class="scroll"><table><thead><tr><th>队列</th><th>已接受 n</th><th>WS 占比</th>'
            '<th>报告 ms</th><th>入队 ms</th><th>元数据 ms</th><th>盘口 ms</th><th>端到端 ms</th></tr></thead>'
            '<tbody>' + tr + '</tbody></table></div>' + delta_block + '</section>')


LIVE_JS = r"""(function(){
  var $$=function(s){return document.querySelector(s);};
  function key(){var p=location.pathname.replace(/^\/+/, '').split('/')[0]; return p||'home';}
  function setChip(msg){var c=$$('#refresh-chip'); if(c) c.textContent=msg;}
  var cache={}, pending={}, busy=false, queued=null, last={};
  function fetchPage(p, fresh){
    var c=cache[p]; if(!fresh && c && Date.now()-c.t<8000) return Promise.resolve(c.d);
    if(pending[p]) return pending[p];
    pending[p]=fetch('/api/page/'+p,{headers:{'Accept':'application/json'}}).then(function(r){
      if(!r.ok) throw new Error('http '+r.status); return r.json();
    }).then(function(d){cache[p]={t:Date.now(),d:d}; delete pending[p]; return d;},
      function(e){delete pending[p]; throw e;});
    return pending[p];
  }
  function apply(d){
    if(!d||!d.ok) return;
    if(last.header!==d.header) $$('#pagehead').innerHTML=d.header;
    if(last.content!==d.content) $$('#content').innerHTML=d.content;
    last.header=d.header; last.content=d.content;
    document.title='PolyQuant V6 · '+d.title+' · Rust 纸面执行';
    var links=document.querySelectorAll('.nav a');
    for(var i=0;i<links.length;i++) links[i].classList.toggle('on', links[i].getAttribute('data-nav')===d.page);
  }
  function load(p, opt){
    opt=opt||{};
    if(busy){queued={p:p,opt:opt}; return;}
    busy=true; document.documentElement.classList.add('navigating');
    fetchPage(p, !!opt.fresh).then(function(d){
      if(opt.push && location.pathname.replace(/^\/+/, '').split('/')[0]!==d.page) history.pushState(null,'','/'+d.page);
      apply(d);
      if(opt.scroll) window.scrollTo(0,0);
      setChip('已更新 '+new Date().toLocaleTimeString('zh-CN',{hour12:false}));
    }).catch(function(){setChip('更新失败，保留上次数据');}).then(function(){
      document.documentElement.classList.remove('navigating'); busy=false;
      if(queued){var q=queued; queued=null; load(q.p,q.opt);}
    });
  }
  document.addEventListener('click',function(ev){
    var a=ev.target.closest?ev.target.closest('a[data-nav]'):null;
    if(a){
      if(ev.metaKey||ev.ctrlKey||ev.shiftKey||ev.altKey||ev.button!==0) return;
      ev.preventDefault(); var p=a.getAttribute('data-nav');
      if(p===key()){window.scrollTo(0,0);return;}
      load(p,{push:true,scroll:true}); return;
    }
    if(ev.target.id==='refresh-chip'){load(key(),{push:false,scroll:false,fresh:true});}
  });
  document.addEventListener('pointerover',function(ev){
    var a=ev.target.closest?ev.target.closest('a[data-nav]'):null;
    if(a){var p=a.getAttribute('data-nav'); if(p!==key()) fetchPage(p).catch(function(){});}
  });
  window.addEventListener('popstate',function(){load(key(),{push:false,scroll:false});});
  setInterval(function(){
    if(document.hidden||busy) return;
    if(window.getSelection && String(window.getSelection()||'').length>0) return;
    load(key(),{push:false,scroll:false,fresh:true});
  },15000);
  document.addEventListener('visibilitychange',function(){if(!document.hidden) load(key(),{push:false,scroll:false,fresh:true});});
})();"""


def render(s, page="all", fragment=False):
    pools = s.get("pools") or []
    cards = []
    for p in pools:
        if p.get("name") == "chain_big":
            exp = "　· 高名义实验臂（每笔 $" + str(p.get("stake_usd", "1000.000000")).replace(".000000", "") + "，本金 $" + str(p.get("capital_usd", "60000.000000")).replace(".000000", "") + "）"
        elif p.get("model_arm") or p.get("name") == "model":
            exp = "　· model 钱包观察臂（只跟 V4 model 候选钱包，每笔 $5，独立 $300 纸面账户）"
        elif p.get("experiment"):
            exp = "　· 低门槛实验臂（源门槛 $" + fmt_num(p.get("source_floor_usd", "5.000000"), 2) + "，每笔仍 $5）"
        else:
            exp = ""
        counts = "　".join(
            f'{label} {t((p.get("statuses") or {}).get(k, 0))}'
            for k, label in STATUS.items()
        )
        reasons = "　".join(
            f'{t(k)} {t(v)}' for k, v in (p.get("reject_reasons") or {}).items()
        ) or "—"
        lat = p.get("decision_latency") or {}
        mark = p.get("marks") or {}
        qs = p.get("quote_source") or {}
        qs_line = "　".join(f'{t(k)} {t(v)}' for k, v in qs.items()) or "—"
        mark_line = ""
        if mark and (mark.get("pending") or mark.get("valued")):
            mark_line = f'<p>真实盘口估值 {t(mark.get("valued"))} / {t(mark.get("pending"))} 笔 · 未实现盈亏 ${money(mark.get("unrealized_usd"))}（仅供诊断） · 更新 {t(mark.get("updated_ms"))}</p>'
        cards.append(
            f'''<section><small>独立模拟账户{exp}</small><h2>{t(p.get("name"))}</h2>
            <p>{counts}</p><p>可用现金 ${money(p.get("cash_usd"))} · 未结算成本 ${money(p.get("exposure_usd"))} · 已实现净损益 ${money(p.get("realized_net_usd"))}</p>
            <p>决策耗时 P50 {t(lat.get("p50_ms"))} ms · P95 {t(lat.get("p95_ms"))} ms · 最大 {t(lat.get("max_ms"))} ms</p>
            <p>成交盘口来源：{qs_line}</p>
            {mark_line}
            <p>拒绝原因：{reasons}</p></section>''')
    cards_html = "".join(cards) or "<p>暂无模拟账户</p>"

    ov = s.get("overview") or {}
    if ov:
        owin = "—" if ov.get("win_rate_pct") is None else (str(round(float(ov["win_rate_pct"]), 1)) + "%")
        ov_reasons = "　".join(
            f'{zh_reason(k)} {t(v)}' for k, v in (ov.get("reject_reasons") or {}).items()
        ) or "—"
        overview_html = (
            f'<section id="overview"><h2>总览（全部池合计，不合并账户资金）</h2>'
            f'<div class="metrics">'
            f'<div>订单尝试<strong>{t(ov.get("attempts"))}</strong></div>'
            f'<div>已接受订单<strong>{t(ov.get("accepted"))}</strong></div>'
            f'<div>待结算<strong>{t(ov.get("pending"))}</strong></div>'
            f'<div>获胜<strong class="won">{t(ov.get("won"))}</strong></div>'
            f'<div>亏损<strong class="lost">{t(ov.get("lost"))}</strong></div>'
            f'<div>已拒绝<strong>{t(ov.get("rejected"))}</strong></div>'
            f'<div>已结算胜率<strong>{owin}</strong></div>'
            f'<div>已结算成本<strong>${money(ov.get("settled_cost_usd"))}</strong></div>'
            f'<div>已实现净盈亏<strong>${money(ov.get("realized_net_usd"))}</strong></div>'
            f'<div>未结算敞口<strong>${money(ov.get("exposure_usd"))}</strong></div>'
            f'</div>'
            f'<p>以上为 V6 五个 $5 池 + chain_big + model 观察臂的尝试计数汇总（各池独立账户，资金不合并）。'
            f'已实现净盈亏只计 won/lost；未结算不计收益。拒绝原因合计：{ov_reasons}</p></section>'
        )
    else:
        overview_html = ""

    acc = s.get("accepted_orders") or []
    acc_rows = "".join(
        f'<tr><td>{t(x.get("event_slug"))}</td><td>{t(x.get("outcome"))}</td><td>{t(x.get("pool_actual"))}</td>'
        f'<td>{t(x.get("status"))}</td><td>{fmt_num(x.get("source_price"), 4)}</td><td>{fmt_num(x.get("price_vwap"), 4)}</td>'
        f'<td>{money(x.get("cost_usd"))}</td><td>{fmt_num(x.get("shares"), 4)}</td><td>{money(x.get("fee_usd"))}</td>'
        f'<td>{money(x.get("net_usd"))}</td></tr>'
        for x in acc
    ) or '<tr><td colspan="10">暂无已接受订单</td></tr>'
    accepted_html = (
        f'<section><h2>已接受订单（共 {t(ov.get("accepted"))} 笔）</h2>'
        f'<div class="scroll"><table><thead><tr><th>事件</th><th>结果</th><th>池</th><th>状态</th><th>源价</th>'
        f'<th>模拟均价</th><th>成本 USD</th><th>份额</th><th>费用 USD</th><th>净损益 USD</th></tr></thead>'
        f'<tbody>{acc_rows}</tbody></table></div></section>'
    )

    sf = s.get("signal_funnel") or {}
    fr_rows = "".join(
        f'<tr><td>{zh_reason(x.get("reason"))}</td><td>{t(x.get("signals"))}</td><td>{t(x.get("attempts"))}</td></tr>'
        for x in (s.get("funnel_reasons") or [])
    ) or '<tr><td colspan="3">暂无拒绝</td></tr>'
    funnel_html = (
        f'<section><h2>信号漏斗（按 ident 去重）</h2>'
        f'<p>独立源信号 {t(sf.get("signals"))} 个 → 通过源金额门槛 {t(sf.get("source_gate_passed"))} 个 → 已接受 {t(sf.get("accepted_signals"))} 个。'
        f'<b>源金额门槛淘汰了 {t(max(0, (sf.get("signals") or 0) - (sf.get("source_gate_passed") or 0)))} 个信号。</b>'
        f' 后续门槛/盘口/预算再拒 {t(max(0, (sf.get("source_gate_passed") or 0) - (sf.get("accepted_signals") or 0)))} 个。</p>'
        f'<div class="scroll"><table><thead><tr><th>拒绝原因</th><th>独立信号</th><th>尝试次数</th></tr></thead><tbody>{fr_rows}</tbody></table></div></section>'
    )

    dp = s.get("daily_pnl") or []
    dp_rows = "".join(
        f'<tr><td>{t(x.get("date_utc"))}</td><td>{t(x.get("settled"))}</td><td>{t(x.get("won"))}</td>'
        f'<td>{t(x.get("lost"))}</td><td>{money(x.get("net_usd"))}</td></tr>'
        for x in dp
    ) or '<tr><td colspan="5">暂无已结算盈亏</td></tr>'
    daily_html = (
        f'<section><h2>每日已实现盈亏（UTC 日期）</h2><div class="scroll"><table><thead><tr><th>日期</th><th>已结算</th>'
        f'<th>赢</th><th>输</th><th>净额 USD</th></tr></thead><tbody>{dp_rows}</tbody></table></div></section>'
    )

    ws_rows = "".join(
        f'<tr><td>{t(x.get("wallet"))}</td><td>{t(x.get("orders"))}</td><td>{t(x.get("won"))}</td><td>{t(x.get("lost"))}</td>'
        f'<td>{t(x.get("pending"))}</td><td>{money(x.get("net_usd"))}</td></tr>'
        for x in (s.get("wallet_stats") or [])
    ) or '<tr><td colspan="6">暂无已接受订单钱包</td></tr>'
    wallet_html = (
        f'<section><h2>按钱包汇总（已接受订单）</h2><div class="scroll"><table><thead><tr><th>钱包</th><th>订单</th><th>赢</th>'
        f'<th>输</th><th>待结算</th><th>净额 USD</th></tr></thead><tbody>{ws_rows}</tbody></table></div></section>'
    )

    sg_rows = "".join(
        f'<tr><td>{t(x.get("segment"))}</td><td>{t(x.get("orders"))}</td><td>{t(x.get("won"))}</td><td>{t(x.get("lost"))}</td>'
        f'<td>{t(x.get("pending"))}</td><td>{money(x.get("net_usd"))}</td></tr>'
        for x in (s.get("segment_stats") or [])
    ) or '<tr><td colspan="6">暂无已接受订单细分</td></tr>'
    segment_html = (
        f'<section><h2>按 segment 汇总（已接受订单）</h2><div class="scroll"><table><thead><tr><th>segment</th><th>订单</th>'
        f'<th>赢</th><th>输</th><th>待结算</th><th>净额 USD</th></tr></thead><tbody>{sg_rows}</tbody></table></div></section>'
    )

    bs = s.get("band_stats") or []
    bs_rows = "".join(
        f'<tr><td>{t(x.get("band"))}</td><td>{t(x.get("events"))}</td><td>{t(x.get("won"))}</td><td>{t(x.get("lost"))}</td>'
        f'<td>{t(x.get("pending"))}</td><td>{money(x.get("net_usd"))}</td></tr>'
        for x in bs
    ) or '<tr><td colspan="6">暂无按价格带事件</td></tr>'
    band_html = (
        f'<section><h2>按买入价格带分类（事件级去重）</h2><div class="scroll"><table><thead><tr><th>价格带</th><th>事件</th>'
        f'<th>赢</th><th>输</th><th>待结算</th><th>净额 USD</th></tr></thead><tbody>{bs_rows}</tbody></table></div></section>'
    )

    sbs = s.get("source_band_stats") or []
    sbs_rows = "".join(
        f'<tr><td>{t(x.get("band"))}</td><td>{t(x.get("events"))}</td><td>{t(x.get("won"))}</td><td>{t(x.get("lost"))}</td>'
        f'<td>{t(x.get("pending"))}</td><td>{money(x.get("net_usd"))}</td></tr>'
        for x in sbs
    ) or '<tr><td colspan="6">暂无按源金额带事件</td></tr>'
    source_band_html = (
        f'<section><h2>按源钱包批次金额带分类（事件级去重）</h2><div class="scroll"><table><thead><tr><th>源金额带</th><th>事件</th>'
        f'<th>赢</th><th>输</th><th>待结算</th><th>净额 USD</th></tr></thead><tbody>{sbs_rows}</tbody></table></div></section>'
    )

    def vp_rows(items, key):
        rows = "".join(
            f'<tr><td>{t(x.get(key))}</td><td>{t(x.get("events"))}</td><td>{t(x.get("won"))}</td><td>{t(x.get("lost"))}</td>'
            f'<td>{t(x.get("remaining"))}</td><td>{pct(x.get("progress_pct")) if x.get("progress_pct") is not None else "—"}</td>'
            f'<td>{pct(x.get("win_rate_pct")) if x.get("win_rate_pct") is not None else "—"}</td></tr>'
            for x in items
        ) or '<tr><td colspan="7">暂无已结算事件</td></tr>'
        return (f'<div class="scroll"><table><thead><tr><th>{key}</th><th>已结算事件</th><th>赢</th><th>输</th>'
                f'<th>还差</th><th>进度</th><th>胜率</th></tr></thead><tbody>{rows}</tbody></table></div>')

    class_validation_html = (
        '<section><h2>分类维度验证进度（每格目标 155 个独立已结算事件；不是排名）</h2>'
        '<p>每类单独看距 155 事件的进度；样本少时不要据此选类别。155 是粗估目标，不是统计保证。</p>'
        f'<h3>价格带</h3>{vp_rows(s.get("band_validation") or [], "band")}'
        f'<h3>源金额带</h3>{vp_rows(s.get("source_band_validation") or [], "band")}'
        f'<h3>钱包</h3>{vp_rows(s.get("wallet_validation") or [], "wallet")}'
        '</section>'
    )

    ecs = s.get("event_class_stats") or []
    ecs_rows = "".join(
        f'<tr><td>{t(x.get("segment"))}</td><td>{t(x.get("vwap_band"))}</td><td>{t(x.get("event_slug"))}</td>'
        f'<td>{t(x.get("pools"))}</td><td>{t(x.get("won"))}</td><td>{t(x.get("lost"))}</td><td>{t(x.get("pending"))}</td>'
        f'<td>{money(x.get("net_usd"))}</td></tr>'
        for x in ecs
    ) or '<tr><td colspan="8">暂无事件分类</td></tr>'
    class_html = (
        f'<section><h2>事件级分类明细（segment × 价格带）</h2><div class="scroll"><table><thead><tr><th>segment</th><th>价格带</th>'
        f'<th>事件</th><th>参与池</th><th>赢</th><th>输</th><th>待结算</th><th>净额 USD</th></tr></thead><tbody>{ecs_rows}</tbody></table></div></section>'
    )

    po = s.get("pending_orders") or []
    po_rows = "".join(
        f'<tr><td>{t(x.get("event_slug"))}</td><td>{t(x.get("outcome"))}</td><td>{t(x.get("pool_actual"))}</td>'
        f'<td>{fmt_num(x.get("price_vwap"), 4)}</td><td>{money(x.get("cost_usd"))}</td><td>{fmt_age(x.get("age_ms"))}{" ⚠ 逾期" if (x.get("age_ms") or 0) > 86400000 else ""}</td></tr>'
        for x in po
    ) or '<tr><td colspan="6">暂无待结算订单</td></tr>'
    pending_html = (
        f'<section><h2>待结算订单（按持仓年龄；超过 24 小时标 ⚠ 逾期）</h2><div class="scroll"><table><thead><tr><th>事件</th><th>结果</th><th>池</th>'
        f'<th>模拟均价</th><th>成本 USD</th><th>年龄 ms</th></tr></thead><tbody>{po_rows}</tbody></table></div></section>'
    )

    # Equity curve: compact inline SVG polyline, no script required.
    eq = s.get("equity_curve") or []
    eq_html = ""
    if eq:
        pts = [float(x.get("cumulative_u", 0)) / 1e9 for x in eq]
        lo, hi = min(pts), max(pts)
        span = (hi - lo) or 1.0
        w, h = 560, 90
        coords = []
        for i, v in enumerate(pts):
            x = 0 if len(pts) == 1 else i * w / (len(pts) - 1)
            y = h - (v - lo) / span * (h - 8) - 4
            coords.append(f"{x:.1f},{y:.1f}")
        last = pts[-1]
        color = "#6be0be" if last >= 0 else "#ff939a"
        eq_html = (
            f'<section><h2>已实现净盈亏累计曲线（按结算时间，UTC；仅纸面）</h2>'
            f'<svg viewBox="0 0 {w} {h}" width="100%" height="120" role="img">'
            f'<polyline fill="none" stroke="{color}" stroke-width="2" points="{" ".join(coords)}"/></svg>'
            f'<p>结算点 {len(pts)} 个 · 最低 ${money(lo)} · 最高 ${money(hi)} · 最新累计 ${money(last)}（未结算订单不计入）</p></section>'
        )
    pf = s.get("pool_funnels") or []
    pf_rows = "".join(
        f'<tr><td>{t(x.get("pool"))}</td><td>{t(x.get("signals"))}</td><td>{t(x.get("source_gate_passed"))}</td>'
        f'<td>{t(x.get("accepted_signals"))}</td></tr>'
        for x in pf
    ) or '<tr><td colspan="4">暂无按池漏斗</td></tr>'
    pf_html = (
        f'<section><h2>按池信号漏斗（各池内 ident 去重）</h2>'
        f'<div class="scroll"><table><thead><tr><th>池</th><th>信号</th><th>过源门槛</th><th>已接受信号</th></tr></thead>'
        f'<tbody>{pf_rows}</tbody></table></div></section>'
    )

    gds = s.get("gate_detail_stats") or []
    gds_rows = "".join(
        f'<tr><td>{t(x.get("pool"))}</td><td>{zh_reason(x.get("reason"))}</td><td>{zh_detail(x.get("gate_detail"))}</td><td>{t(x.get("signals"))}</td></tr>'
        for x in gds
    ) or '<tr><td colspan="4">暂无 gate_detail 细分样本（v14 起的新订单产生）</td></tr>'
    gds_html = (
        f'<section><h2>拒因细分子原因（v14 起）</h2><div class="scroll"><table><thead><tr><th>池</th><th>拒因</th>'
        f'<th>子原因</th><th>信号数</th></tr></thead><tbody>{gds_rows}</tbody></table></div></section>'
    )

    ppg = s.get("pool_post_gate") or []
    ppg_rows = "".join(
        f'<tr><td>{t(x.get("pool"))}</td><td>{zh_reason(x.get("reason"))}</td><td>{t(x.get("signals"))}</td></tr>'
        for x in ppg
    ) or '<tr><td colspan="3">暂无过源门槛后的拒绝</td></tr>'
    ppg_html = (
        f'<section><h2>按池 · 过源门槛后的拒因（各池 ident 去重）</h2>'
        f'<div class="scroll"><table><thead><tr><th>池</th><th>拒因</th><th>信号数</th></tr></thead>'
        f'<tbody>{ppg_rows}</tbody></table></div></section>'
    )

    pnl = s.get("pnl_breakdown") or {}
    def usd_or_dash(v):
        return "—" if v is None else "$" + money(v)
    pnl_html = ""
    if pnl:
        pnl_html = (
            f'<section><h2>盈亏分解（已结算）</h2><div class="metrics">'
            f'<div>获胜净额<strong class="won">{usd_or_dash(pnl.get("won_net_usd"))}</strong></div>'
            f'<div>亏损净额<strong class="lost">{usd_or_dash(pnl.get("lost_net_usd"))}</strong></div>'
            f'<div>平均盈利<strong>{usd_or_dash(pnl.get("avg_win_usd"))}</strong></div>'
            f'<div>平均亏损<strong>{usd_or_dash(pnl.get("avg_loss_usd"))}</strong></div>'
            f'<div>已结算本金<strong>{usd_or_dash(pnl.get("settled_principal_usd"))}</strong></div>'
            f'<div>已结算手续费<strong>{usd_or_dash(pnl.get("settled_fee_usd"))}</strong></div>'
            f'<div>手续费/成本<strong>{pct(pnl.get("fee_share_of_cost_pct"))}</strong></div>'
            f'<div>Profit factor<strong>{fmt_num(pnl.get("profit_factor"), 4)}</strong></div>'
            f'<div>盈亏平衡胜率<strong>{pct(pnl.get("breakeven_win_rate_pct"))}</strong></div>'
            f'</div><p>只统计已结算 won/lost；未结算不计入。</p></section>'
        )

    da = s.get("daily_activity") or []
    da_rows = "".join(
        f'<tr><td>{t(x.get("date_utc"))}</td><td>{t(x.get("attempts"))}</td><td>{t(x.get("signals"))}</td>'
        f'<td>{t(x.get("accepted"))}</td><td>{t(x.get("rejected"))}</td></tr>'
        for x in da
    ) or '<tr><td colspan="5">暂无每日活动</td></tr>'
    da_html = (
        f'<section><h2>每日活动趋势（按信号源时间 UTC）</h2><div class="scroll"><table><thead><tr><th>日期</th><th>尝试</th>'
        f'<th>独立信号</th><th>已接受</th><th>已拒绝</th></tr></thead><tbody>{da_rows}</tbody></table></div></section>'
    )

    ep = s.get("event_pnl") or []
    ep_rows = "".join(
        f'<tr><td>{t(x.get("event_slug"))}</td><td>{t(x.get("pools"))}</td><td>{t(x.get("orders"))}</td>'
        f'<td>{money(x.get("cost_usd"))}</td><td>{money(x.get("net_usd"))}</td><td>{money(x.get("cumulative_net_usd"))}</td></tr>'
        for x in ep
    ) or '<tr><td colspan="6">暂无已结算事件</td></tr>'
    es = s.get("event_pnl_summary") or {}
    es_line = (f'事件级汇总：{t(es.get("events"))} 个独立事件，赢 {t(es.get("won"))} / 输 {t(es.get("lost"))}，'
               f'胜率 {pct(es.get("win_rate_pct"))} · 成本 ${money(es.get("cost_usd"))} · 净额 ${money(es.get("net_usd"))}'
               f' · 平均每事件 ${money(es.get("avg_net_usd"))} · 平均赢 ${money(es.get("avg_win_net_usd"))}'
               f' · 平均亏 ${money(es.get("avg_loss_net_usd"))} · Profit factor {fmt_num(es.get("profit_factor"), 4)}'
               f' · 盈亏平衡胜率 {pct(es.get("breakeven_win_rate_pct"))}') if es else ''
    ep_html = (
        f'<section><h2>事件级已结算盈亏（同一 condition|outcome 跨池合并为 1 个事件）</h2>'
        f'<p>{es_line}</p><p>跨池重复订单不重复计为独立样本。</p>'
        f'<div class="scroll"><table><thead><tr><th>事件</th><th>参与池</th><th>订单</th><th>成本 USD</th><th>净额 USD</th>'
        f'<th>累计净额 USD</th></tr></thead><tbody>{ep_rows}</tbody></table></div></section>'
    )

    try:
        status_age = max(0, int(time.time() * 1000) - int(s.get("now_ms") or 0))
    except (TypeError, ValueError):
        status_age = None
    if status_age is None:
        status_age_html = ""
    elif status_age > 120000:
        status_age_html = f' · <b class="warn">⚠ 状态快照已 {fmt_age(status_age)} 未更新（超过 120 秒），请核实服务是否还在运行</b>'
    else:
        status_age_html = f' · 快照年龄 {fmt_age(status_age)}'

    vp = s.get("validation_progress") or {}
    vp_html = ""
    if vp:
        above = vp.get("above_breakeven")
        status = "—" if above is None else ("高于盈亏平衡" if above else "低于盈亏平衡")
        cls = "" if above is None else ("won" if above else "lost")
        vp_html = (
            f'<section><h2>验证进度（距离统计上可下结论还有多远）</h2><div class="metrics">'
            f'<div>已结算独立事件<strong>{t(vp.get("events"))}</strong></div>'
            f'<div>目标事件<strong>{t(vp.get("target"))}</strong></div>'
            f'<div>还差<strong>{t(vp.get("remaining"))}</strong></div>'
            f'<div>进度<strong>{pct(vp.get("progress_pct")) if vp.get("progress_pct") is not None else "—"}</strong></div>'
            f'<div>实际胜率<strong>{pct(vp.get("win_rate_pct")) if vp.get("win_rate_pct") is not None else "—"}</strong></div>'
            f'<div>盈亏平衡胜率<strong>{pct(vp.get("breakeven_win_rate_pct")) if vp.get("breakeven_win_rate_pct") is not None else "—"}</strong></div>'
            f'<div>结论<strong class="{cls}">{status}</strong></div></div>'
            f'<p>{t(vp.get("note"))}</p></section>'
        )

    alerts = s.get("alerts") or []
    alert_rows = "".join(
        f'<li class="{t(x.get("level"))}">[{t(x.get("level"))}] {t(x.get("message"))}</li>' for x in alerts
    ) or '<li>当前无告警</li>'
    alerts_html = f'<section><h2>运行告警</h2><ul>{alert_rows}</ul></section>'

    hh = s.get("health_history") or []
    hh_rows = "".join(
        f'<tr><td>{fmt_ts(x.get("ts_ms"))}</td><td>{t(x.get("attempts"))}</td><td>{t(x.get("accepted"))}</td>'
        f'<td>{t(x.get("pending"))}</td><td>{t(x.get("won"))}</td><td>{t(x.get("lost"))}</td>'
        f'<td>{t(x.get("gate_queue"))}</td><td>{t(x.get("ws_fresh"))}</td><td>{t(x.get("ws_gaps"))}</td>'
        f'<td>{t(x.get("ws_bad"))}</td></tr>'
        for x in hh
    ) or '<tr><td colspan="10">尚无健康采样（每分钟 1 次）</td></tr>'
    health_html = (
        f'<section><h2>状态时间序列（最近 {t(len(hh))} 分钟采样，北京时间）</h2>'
        f'<div class="scroll"><table><thead><tr><th>时间</th><th>尝试</th><th>已接受</th><th>待结算</th>'
        f'<th>赢</th><th>输</th><th>队列</th><th>WS 新鲜</th><th>WS 缺口</th><th>WS 坏事件</th></tr></thead>'
        f'<tbody>{hh_rows}</tbody></table></div></section>'
    )

    recent = []
    for r in s.get("recent") or []:
        reason = r.get("reason")
        recent.append(
            f'''<tr><td>{t(r.get("event_slug") or r.get("event"))}</td><td>{t(r.get("pool_actual"))}</td><td>{t(r.get("status"))}</td>
            <td>{zh_reason(reason) if reason else "—"}</td><td>{fmt_num(r.get("source_price"), 4)}</td><td>{fmt_num(r.get("price_vwap"), 4)}</td>
            <td>{money(r.get("cost_usd"))}</td><td>{t(r.get("mark_bid"))}</td><td>{money(r.get("unrealized_usd"))}</td><td>{money(r.get("net_usd"))}</td></tr>''')
    recent_html = "".join(recent) or '<tr><td colspan="10">暂无订单尝试。首次观察只建立基线，不回补历史成交。</td></tr>'
    errors = "".join(
        f'<p>{t(e.get("stamp"))}　{t(e.get("message"))}</p>' for e in (s.get("errors") or [])
    ) or "<p>暂无错误记录</p>"
    compare = s.get("comparison") or {}
    ws = s.get("ws_books") or {}
    ws_html = ""
    if ws and ws.get("available") is not False:
        ws_html = f'<section><h2>Rust 实时盘口</h2><p>有效订阅 {t(ws.get("valid"))} / {t(ws.get("total"))} 个资产 · 5秒内新鲜 {t(ws.get("fresh"))} · 连接时间 {t(ws.get("connected_ms"))} · 最近消息 {t(ws.get("last_message_ms"))}</p><p>累计增量 {t(ws.get("deltas"))} · 序列缺口 {t(ws.get("gaps"))} · 解析/校验错误 {t(ws.get("bad_events"))}。缺口后旧簿立即失效，等待全量快照，不使用推测订单簿。</p></section>'
    cmp_html = ""
    if compare:
        dr = compare.get("direct") or {}
        cmp_html = f'<section><h2>直连对账</h2><p>Rust 直连观察 {t(dr.get("observations"))} · 与 V5 链上观察可关联 {t(dr.get("linked"))} · 地址数 {t(dr.get("wallet_counts"))}。只记观察，未入账不用于收益。</p></section>'
    events = s.get("events") or []
    ev_rows = "".join(
        f'<tr><td>{t(e.get("event_slug"))}</td><td>{t(e.get("pools"))}</td><td>{t(e.get("orders"))}</td>'
        f'<td>{t(e.get("won"))}</td><td>{t(e.get("lost"))}</td><td>{t(e.get("pending"))}</td>'
        f'<td>{money(e.get("cost_usd"))}</td><td>{money(e.get("net_usd"))}</td></tr>'
        for e in events
    ) or '<tr><td colspan="8">暂无已接受订单事件</td></tr>'
    ev_html = (f'<section><h2>事件层去重（同一事件多池只计 1 次）</h2><div class="scroll"><table>'
               f'<thead><tr><th>事件</th><th>参与池</th><th>池订单数</th><th>赢</th><th>输</th><th>待结算</th><th>成本 USD</th><th>净额 USD</th></tr></thead>'
               f'<tbody>{ev_rows}</tbody></table></div></section>')
    pairs = s.get("threshold_pairs") or []
    pair_rows = "".join(
        f'<tr><td>{t(x.get("event_slug"))}</td><td>{t(x.get("chain_status"))}</td><td>{t(x.get("chain_low_status"))}</td>'
        f'<td>{t(x.get("chain_low_reason"))}</td><td>{t(x.get("chain_low_net_u"))}</td><td>{t(x.get("chain_net_u"))}</td></tr>'
        for x in pairs
    ) or '<tr><td colspan="6">暂无配对样本（chain_low 从 v5 才开始）</td></tr>'
    pair_html = (f'<section><h2>门槛配对实验（同 ident：chain $5 vs chain_low $2.4）</h2>'
                 f'<p>共 {t(s.get("threshold_pairs_n"))} 对。只比较同一条源信号的 chain 与 chain_low；不能将不同事件简单相加。'
                 f'摘要：低门槛单独通过门槛 {t((s.get("threshold_pairs_summary") or {}).get("low_only_gate_passed"))}，'
                 f'主链单独通过 {t((s.get("threshold_pairs_summary") or {}).get("chain_only_gate_passed"))}，'
                 f'双方均已结算 {t((s.get("threshold_pairs_summary") or {}).get("both_settled"))}。</p>'
                 f'<div class="scroll"><table><thead><tr><th>事件</th><th>chain 状态</th><th>chain_low 状态</th><th>chain_low 拒绝原因</th>'
                 f'<th>chain_low 净额 u</th><th>chain 净额 u</th></tr></thead><tbody>{pair_rows}</tbody></table></div></section>')
    npairs = s.get("notional_pairs") or []
    np_rows = "".join(
        f'<tr><td>{t(x.get("event_slug"))}</td><td>{t(x.get("chain_status"))}</td><td>{t(x.get("chain_big_status"))}</td>'
        f'<td>{t(x.get("chain_reason"))}</td><td>{t(x.get("chain_big_reason"))}</td>'
        f'<td>{t(x.get("chain_vwap_u"))}</td><td>{t(x.get("chain_big_vwap_u"))}</td>'
        f'<td>{t(x.get("chain_net_u"))}</td><td>{t(x.get("chain_big_net_u"))}</td></tr>'
        for x in npairs
    ) or '<tr><td colspan="9">暂无名义配对样本</td></tr>'
    np_sum = s.get("notional_pairs_summary") or {}
    np_html = (f'<section><h2>名义配对实验（同 ident：chain $5 vs chain_big $1000）</h2>'
               f'<p>共 {t(s.get("notional_pairs_n"))} 对。双方均接受 {t(np_sum.get("both_accepted"))}，'
               f'chain_big 单独接受 {t(np_sum.get("big_only"))}，chain 单独接受 {t(np_sum.get("chain_only"))}，'
               f'双方均结算 {t(np_sum.get("both_settled"))}，chain_big 深度不足拒 {t(np_sum.get("big_insufficient_depth"))}。</p>'
               f'<div class="scroll"><table><thead><tr><th>事件</th><th>chain 状态</th><th>chain_big 状态</th><th>chain 原因</th>'
               f'<th>chain_big 原因</th><th>chain vwap u</th><th>chain_big vwap u</th><th>chain 净额 u</th><th>chain_big 净额 u</th></tr></thead>'
               f'<tbody>{np_rows}</tbody></table></div></section>')
    # ---- Multi-page shell -------------------------------------------------
    # The old one-page render dumped every section into a single 6,000-line html.
    # Lead page: most important signals only (overview, validation, pnl, alerts,
    # pool cards, pending orders, accepted orders, recent attempts).

    wq_html = wallet_quality_html(wallet_quality_data())
    pool_cmp_html = pool_event_compare_html(pool_event_compare(s))
    lat_html = latency_breakdown_html(latency_breakdown(s))
    lat_cmp_html = latency_version_compare_html(latency_version_compare(s))
    pages = {
        'home': ('总览', [overview_html, vp_html, pnl_html, alerts_html, pool_cmp_html, lat_html, lat_cmp_html, '<div class="grid">' + cards_html + '</div>', pending_html, accepted_html]),
        'experiments': ('实验臂', [pool_cmp_html, pair_html, np_html, pf_html, ppg_html, gds_html, class_validation_html]),
        'performance': ('表现', [ep_html, eq_html, da_html, daily_html, pnl_html]),
        'wallets': ('钱包', [wallet_html, wq_html]),
        'segments': ('分类', [segment_html, band_html, source_band_html, class_validation_html, class_html]),
        'health': ('健康', [alerts_html, health_html, ws_html, cmp_html, lat_html, lat_cmp_html, '<section><h2>运行错误</h2>' + errors + '</section>']),
        'signal': ('漏斗', [funnel_html, pf_html, ppg_html, gds_html]),
        'all': ('全部', [overview_html, vp_html, pnl_html, alerts_html, pool_cmp_html, lat_html, lat_cmp_html, health_html, da_html, ep_html, eq_html,
                          pf_html, ppg_html, gds_html, funnel_html, '<div class="grid">' + cards_html + '</div>',
                          daily_html, accepted_html, pending_html, wallet_html, segment_html, band_html,
                          source_band_html, class_validation_html, class_html,
                          '<section><h2>最近订单尝试（最近 20 条，含拒绝）</h2><div class="scroll"><table><thead><tr><th>事件</th><th>组</th><th>状态</th><th>原因</th><th>源价</th><th>模拟均价</th><th>成本 USD</th><th>买价估值</th><th>未实现 USD</th><th>净损益 USD</th></tr></thead><tbody>' + recent_html + '</tbody></table></div></section>',
                          ws_html, cmp_html, ev_html, pair_html, np_html, '<section><h2>运行错误</h2>' + errors + '</section>']),
    }
    nav_names = [('home', '总览', '▦'), ('experiments', '实验臂', '⚗'), ('performance', '表现', '↗'),
                 ('wallets', '钱包', '◉'), ('segments', '分类', '◈'), ('health', '健康', '♥'),
                 ('signal', '漏斗', '▽'), ('all', '全部', '≡')]
    style = (
        ':root{--bg:#060a0f;--panel:#0d1621;--panel2:#0f1c29;--line:#1d3042;--line2:#27455e;--txt:#dbe8f4;--muted:#7b93aa;--dim:#51657a;--ok:#39e0ba;--ok2:#1fb894;--warn:#f4c76b;--bad:#ff7d8a;--cyan:#5bc8ff;--violet:#b78bff}'
        '*{box-sizing:border-box}'
        'body{margin:0;background:radial-gradient(1100px 600px at 85% -10%,rgba(37,120,180,.22),transparent 60%),radial-gradient(900px 500px at -10% 110%,rgba(90,60,180,.18),transparent 55%),var(--bg);color:var(--txt);font:14px/1.6 ui-sans-serif,system-ui,-apple-system,"PingFang SC","Microsoft YaHei",sans-serif;min-height:100vh}'
        'a{color:var(--cyan)}'
        '.shell{display:grid;grid-template-columns:216px minmax(0,1fr);min-height:calc(100vh - var(--pq-height))}'
        '.side{position:sticky;top:var(--pq-height);overflow-y:auto;height:calc(100vh - var(--pq-height));padding:22px 14px;border-right:1px solid var(--line);background:#0a1622;display:flex;flex-direction:column;gap:16px;z-index:5}'
        '.nav{display:flex;flex-direction:column;gap:4px}'
        '.nav a{display:flex;align-items:center;gap:10px;padding:9px 12px;border-radius:10px;color:#9fb6cb;text-decoration:none;font-size:13.5px;border:1px solid transparent;transition:background-color .12s,color .12s,border-color .12s}'
        '.nav a:hover{background:rgba(60,140,210,.12);color:#eaf6ff;border-color:rgba(90,180,230,.25)}'
        '.nav a.on{background:linear-gradient(90deg,rgba(45,150,190,.28),rgba(45,150,190,.04));color:#eaf6ff;border-color:rgba(90,200,255,.45);box-shadow:inset 3px 0 0 var(--cyan)}'
        '.nav a .ic{width:18px;text-align:center;opacity:.9;font-size:14px}'
        '.side .foot{margin-top:auto;font-size:11px;color:var(--dim);line-height:1.7;padding:10px 6px 0;border-top:1px solid var(--line)}'
        '.main{min-width:0;padding:26px 32px 60px;max-width:1500px}'
        '.topbar{display:flex;justify-content:space-between;align-items:flex-end;gap:16px;flex-wrap:wrap;margin-bottom:6px}'
        '.eyebrow{font-size:11px;letter-spacing:.22em;color:var(--cyan);text-transform:uppercase}'
        'h1{font-size:30px;margin:.15em 0 .15em;font-weight:700;letter-spacing:.01em;background:linear-gradient(90deg,#fff 20%,#8fd8ff);-webkit-background-clip:text;background-clip:text;color:transparent}'
        'h1 .sub{font-size:15px;color:var(--muted);-webkit-text-fill-color:var(--muted);font-weight:500}'
        '.chips{display:flex;gap:8px;flex-wrap:wrap;align-items:center}'
        '.chip{font-size:11.5px;padding:4px 10px;border-radius:999px;border:1px solid var(--line2);background:rgba(18,36,52,.7);color:#b9cfe2;white-space:nowrap}'
        '.chip b{color:#eaf6ff;font-weight:600}.chip.ok{border-color:rgba(57,224,186,.45);color:var(--ok)}'
        '.chip.warn{border-color:rgba(244,199,107,.5);color:var(--warn)}.chip.bad{border-color:rgba(255,125,138,.5);color:var(--bad)}'
        '.chip .dot{display:inline-block;width:7px;height:7px;border-radius:50%;background:var(--ok);margin-right:6px;box-shadow:0 0 8px var(--ok);vertical-align:1px}'
        'section{position:relative;background:linear-gradient(180deg,rgba(16,30,44,.88),rgba(10,20,30,.9));border:1px solid var(--line);border-radius:14px;padding:18px 20px;margin-top:14px;box-shadow:0 4px 14px rgba(0,0,0,.18)}'
        '#content>section{content-visibility:auto;contain-intrinsic-size:auto 420px}'
        'html.navigating{cursor:progress}'
        'h2{font-size:15.5px;margin:0 0 12px;font-weight:650;letter-spacing:.02em;display:flex;align-items:center;gap:8px;color:#eaf6ff}'
        'h2:before{content:"";width:4px;height:15px;border-radius:2px;background:linear-gradient(180deg,var(--cyan),var(--ok));box-shadow:0 0 10px rgba(90,200,255,.5)}'
        'h3{font-size:13.5px;margin:14px 0 8px;color:#c3d7e8;font-weight:600}'
        'p{color:#9fb4c8;font-size:13px;margin:6px 0}'
        '.wait-note{color:#8fb0c8;border-left:2px solid #2c5a78;padding:2px 0 2px 10px;margin:12px 0 2px}'
        'small{color:var(--cyan);letter-spacing:.08em}'
        '.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,300px),1fr));gap:14px;margin-top:14px}'
        '.grid>section{margin-top:0}'
        '.metrics{display:grid;grid-template-columns:repeat(auto-fit,minmax(118px,1fr));gap:10px;margin:12px 0}'
        '.metrics>div{background:rgba(20,40,58,.55);border:1px solid var(--line);border-radius:10px;padding:10px 12px;color:var(--muted);font-size:11.5px;letter-spacing:.03em}'
        '.metrics strong{display:block;color:#f2f9ff;font-size:21px;font-weight:650;line-height:1.3;font-variant-numeric:tabular-nums}'
        '.metrics>div:first-child{border-left:2px solid var(--cyan)}'
        '.won{color:var(--ok)!important}.lost{color:var(--bad)!important}.warn{color:var(--warn)!important}'
        'table{border-collapse:collapse;width:100%;font-size:12.5px;font-variant-numeric:tabular-nums}'
        'th{position:sticky;top:0;background:#0f1f2e;color:#8fb0c8;font-weight:600;font-size:11px;letter-spacing:.06em;text-transform:uppercase}'
        'th,td{text-align:left;padding:7px 10px 7px 0;border-top:1px solid rgba(40,64,86,.55);white-space:nowrap}'
        'tbody tr:hover{background:rgba(60,140,200,.07)}'
        '.scroll{overflow:auto;max-height:520px;border-radius:8px;scrollbar-color:#2a4a63 #0d1a26;scrollbar-width:thin}'
        '.scroll::-webkit-scrollbar{width:10px;height:10px}'
        '.scroll::-webkit-scrollbar-track{background:rgba(8,18,28,.8);border-radius:10px}'
        '.scroll::-webkit-scrollbar-thumb{background:linear-gradient(180deg,#2c5a78,#1c3a52);border-radius:10px;border:2px solid #0b1620}'
        '.scroll::-webkit-scrollbar-thumb:hover{background:#3b7ea3}'
        '.scroll::-webkit-scrollbar-corner{background:#0b1620}'
        'body::-webkit-scrollbar{width:10px;height:10px}'
        'body::-webkit-scrollbar-track{background:#060a0f}'
        'body::-webkit-scrollbar-thumb{background:#1c3a52;border-radius:10px;border:2px solid #060a0f}'
        'body::-webkit-scrollbar-thumb:hover{background:#2c5a78}'
        'th{z-index:2}'
        'code{color:#9fe6d4;background:rgba(40,80,110,.4);padding:1px 5px;border-radius:4px;font-size:12px}'
        '.chips .sep{color:var(--dim)}'
        '.statusbar{display:flex;gap:8px;flex-wrap:wrap;align-items:center;margin:8px 0 2px}'
        '@media(max-width:980px){.shell{grid-template-columns:1fr}.side{position:static;height:auto;flex-direction:row;align-items:center;flex-wrap:wrap;padding:12px}.nav{flex-direction:row;flex-wrap:wrap}.side .foot{display:none}.main{padding:18px 14px 40px}h1{font-size:24px}}'
    )

    def page_fragment(page_key):
        if page_key not in pages:
            page_key = 'all'
        title, blocks = pages[page_key]
        body = ''.join(blocks)
        h = []
        # Tabs opened before the shared header only refresh this fragment.
        if fragment:
            h.append('<a class="pq-legacy" href="/v7">切换到 V7 策略观察 →</a>')
        h.append('<div class="topbar"><div><div class="eyebrow">POLYQUANT / V6 · PAPER ONLY</div>')
        h.append(f'<h1>{t(title)} <span class="sub">Rust 执行引擎 · Rust 纸面执行</span></h1></div>')
        h.append('<div class="chips">')
        h.append(f'<span class="chip"><span class="dot"></span><b>{t(s.get("version"))}</b></span>')
        h.append(f'<span class="chip">入组 {fmt_ts(s.get("enrolled_ms"))}</span>')
        h.append(f'<span class="chip">状态 {fmt_ts(s.get("now_ms"))}（北京）</span>')
        age_chip = ""
        if s.get("now_ms"):
            age_ms = max(0, int(time.time()*1000) - int(s["now_ms"]))
            if age_ms > 120000:
                age_chip = f'<span class="chip warn">⚠ 状态快照已 {fmt_age(age_ms)} 未更新</span>'
            else:
                age_chip = f'<span class="chip">快照 {fmt_age(age_ms)}前</span>'
        h.append(age_chip)
        h.append('<span class="chip" id="refresh-chip">15s 自动更新</span></div></div>')
        h.append('<div class="statusbar">')
        h.append(f'<span class="chip">尝试 {t((s.get("totals") or {}).get("attempts"))}</span>')
        h.append(f'<span class="chip">已读 V5 #{t(s.get("last_obs_id"))}</span>')
        roster = s.get("roster_error")
        h.append('<span class="chip ' + ("bad" if roster else "ok") + '">名单 ' + t(roster or "正常") + '</span>')
        q = (s.get("gate_queue") or {}).get("queued") or 0
        h.append(f'<span class="chip {"warn" if q else ""}">源批次队列 {t(q)}</span>')
        h.append(f'<span class="chip">信号 WS 预热 {t((s.get("ws_watch") or {}).get("active"))}</span>')
        alerts = s.get("alerts") or []
        h.append(f'<span class="chip {"warn" if alerts else "ok"}">告警 {len(alerts)}</span>')
        h.append('</div>')
        return {"ok": True, "page": page_key, "title": title, "header": ''.join(h), "content": body,
                "version": s.get("version"), "now_ms": s.get("now_ms")}

    def page_html(page_key):
        if page_key not in pages:
            page_key = 'all'
        f = page_fragment(page_key)
        title = f["title"]
        navhtml = ''.join(
            f'<a href="/{k}" data-nav="{k}" class="{"on" if k == page_key else ""}"><span class="ic">{ic}</span>{t(label)}</a>'
            for k, label, ic in nav_names
        )
        bits = []
        bits.append('<!doctype html><html lang="zh-CN"><meta charset="utf-8">')
        bits.append('<meta name="viewport" content="width=device-width,initial-scale=1">')
        bits.append(f'<title>PolyQuant V6 · {t(title)} · Rust 纸面执行</title>')
        bits.append(ICON_LINK)
        bits.append('<style>' + style + NAV_CSS + '</style>')
        bits.append(version_bar(6))
        bits.append('<div class="shell"><aside class="side">')
        bits.append('<nav class="nav">' + navhtml + '</nav>')
        bits.append('<div class="foot">仅纸面模拟<br>无签名 · 无实盘下单<br>只读状态观察</div></aside><div class="main">')
        bits.append('<div id="pagehead">' + f["header"] + '</div>')
        bits.append('<div id="content">' + f["content"] + '</div>')
        bits.append('<p class="warn" style="margin-top:22px;font-size:12px">该页面只读展示，不提供下单、签名、密钥或资金接口。买价估值仅以每次最近可取得的买盘一档价格作诊断，不是可成交卖出价，也不会改变已实现收益。所有结果均为纸面模拟。</p>')
        bits.append('<script>' + LIVE_JS + '</script>')
        bits.append('</div></div></html>')
        return ''.join(bits)

    if fragment:
        return json.dumps(page_fragment(page), ensure_ascii=False)
    return page_html(page)

PAGES = ("home", "experiments", "performance", "wallets", "segments", "health", "signal", "all")

# Tiny in-process cache: repeated requests (15s refresh, prefetch, tab switches)
# reuse the same status parse + rendered fragment instead of rebuilding it.
_cache_lock = threading.Lock()
_cache = {"key": None, "t": 0.0, "status": None, "pages": {}, "html": {}}


def _load_state():
    """Return (status_dict, key). Re-read only when status.json changed (or after 1s)."""
    p = Path("data/status.json")
    st = p.stat()
    key = (str(p), st.st_mtime_ns, st.st_size)
    now = time.monotonic()
    with _cache_lock:
        c = _cache
        if c["key"] == key and now - c["t"] < 1.0:
            return c["status"], key
    status = json.loads(p.read_text())
    with _cache_lock:
        if _cache["key"] != key:
            _cache["pages"] = {}
            _cache["html"] = {}
        _cache.update(key=key, t=now, status=status)
    return status, key


def page_payload(page):
    if page not in PAGES:
        page = "all"
    s, key = _load_state()
    with _cache_lock:
        cached = _cache["pages"].get(page) if _cache["key"] == key else None
    if cached is not None:
        return cached
    frag = render(s, page, fragment=True)
    with _cache_lock:
        if _cache["key"] == key:
            _cache["pages"][page] = frag
    return frag


def page_html_cached(page):
    if page not in PAGES:
        page = "all"
    s, key = _load_state()
    with _cache_lock:
        cached = _cache["html"].get(page) if _cache["key"] == key else None
    if cached is not None:
        return cached
    html = render(s, page).encode()
    with _cache_lock:
        if _cache["key"] == key:
            _cache["html"][page] = html
    return html


class View(BaseHTTPRequestHandler):
    timeout = 5
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        # Keep the journal quiet for successful GETs (the old single-threaded
        # server spammed one line per 15s reload request).
        try:
            if str(args[1]) == "200":
                return
        except Exception:
            pass
        super().log_message(fmt, *args)

    def _send(self, body, ctype, status=200, csp=None):
        raw = body if isinstance(body, bytes) else body.encode()
        gz = len(raw) > 1024 and "gzip" in (self.headers.get("Accept-Encoding") or "")
        if gz:
            raw = gzip.compress(raw, compresslevel=6)
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        if csp:
            self.send_header("Content-Security-Policy", csp)
        if gz:
            self.send_header("Content-Encoding", "gzip")
            self.send_header("Vary", "Accept-Encoding")
        self.end_headers()
        try:
            self.wfile.write(raw)
        except (BrokenPipeError, ConnectionResetError):
            pass

    HTML_CSP = ("default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; "
                "connect-src 'self'; img-src 'self'; frame-ancestors 'none'; base-uri 'none'")

    def do_GET(self):
        if self.headers.get("Host", "").split(":")[0] not in ("127.0.0.1", "localhost"):
            self.send_error(404)
            return
        path = (self.path or "/").split("?")[0].strip("/") or "home"
        if path in ("favicon.svg", "favicon.ico"):
            self._send(ICON_SVG, "image/svg+xml", csp="default-src 'none'")
            return
        if path in ("v7", "v7/fragment"):
            import v7_view
            body, code = v7_view.render(fragment=path == "v7/fragment")
            self._send(body, "text/html; charset=utf-8", code, self.HTML_CSP)
            return
        if path.startswith("api/page/"):
            page = path[len("api/page/"):]
            if page not in PAGES:
                self._send(json.dumps({"ok": False, "error": "unknown_page"}),
                           "application/json; charset=utf-8", 404)
                return
            try:
                payload = page_payload(page)
            except (FileNotFoundError, ValueError, TypeError, OSError):
                self._send(json.dumps({"ok": False, "error": "state_unavailable"}),
                           "application/json; charset=utf-8", 503)
                return
            self._send(payload, "application/json; charset=utf-8")
            return
        if path not in PAGES:
            self.send_error(404)
            return
        try:
            body = page_html_cached(path)
        except (FileNotFoundError, ValueError, TypeError, OSError):
            offline = ('<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
                       '<style>body{margin:0;background:#080e17;color:white}p{padding:24px}</style>'
                       f'{ICON_LINK}<style>{NAV_CSS}</style>{version_bar(6)}<p>V6 快照暂不可用，可切换到 V7。</p>')
            self._send(offline, "text/html; charset=utf-8", 503, self.HTML_CSP)
            return
        self._send(body, "text/html; charset=utf-8", 200, self.HTML_CSP)


class _Server(ThreadingHTTPServer):
    daemon_threads = True


if __name__ == "__main__":
    with _Server(("127.0.0.1", 18750), View) as server:
        server.serve_forever()
