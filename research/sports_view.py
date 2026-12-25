"""Offline-only sports paper snapshot. All untrusted fields are rendered as text."""

from datetime import datetime, timedelta, timezone
from html import escape


EAST = timezone(timedelta(hours=8))
STALE_MS = 120_000
GROUPS = {"strict": "正式研究组", "shadow": "历史粗筛观察组",
          "confidence": "高置信度验证组", "candidate": "分层前向候选组"}
STATUS = {"pending": "待结算", "won": "获胜", "lost": "亏损", "rejected": "拒绝"}
REASONS = {
    "invalid_trade_rows": "成交字段异常", "pagination_error": "历史分页异常",
    "trade_page_error": "成交页异常", "cache_mismatch": "市场缓存不匹配",
    "forward_paused": "前向暂停", "negative_stress_trend": "双费净收益非正",
    "insufficient_forward_events": "少于30场", "insufficient_forward_days": "少于7个信号日",
    "recent_drawdown": "近期压力亏损", "recent_decay": "近期收益衰减",
    "tiny_source": "源首批投入低于模拟金额", "same_batch": "同批拆单", "gap": "缺口重置",
    "pre_signal_book": "盘口时间早于源成交", "price_bucket": "不在获准价格区间",
    "depth_stress": "减半深度后未通过", "wallet_limit": "单钱包限额", "sport_limit": "项目限额",
    "day_stop": "日亏损暂停", "drawdown_stop": "已实现回撤暂停", "confidence_gate": "统计优势不足",
    "training_overlap": "历史事件重叠", "unqualified_history": "不符合历史准入",
    "history_truncated": "历史被截断", "high_density": "交易密度过高",
    "low_metadata_coverage": "市场覆盖不足", "high_reduction": "提前减仓比例高",
    "path_gate": "路径未达标", "insufficient_events": "同价样本不足",
    "insufficient_resolved_events": "结算样本不足", "nonpositive_edge": "保守优势不足",
    "train_low_confidence": "训练下界不足", "holdout_low_win_rate": "后段胜率不足",
    "insufficient_time_split": "分期样本不足", "high_cross_market": "跨盘口过多",
    "inconsistent_path": "路径冲突", "low_retention": "持有比例低",
    "baseline": "历史基线", "late": "晚到", "prior_activity": "已有活动", "sell_only": "仅卖出",
    "queued": "待评估", "pending": "待结算", "rejected": "已拒绝", "filled": "已成交",
    "stale_signal": "信号时效异常", "unknown_start": "开赛时间未知",
    "not_prematch": "已过赛前窗口", "price_chase": "超出追价上限",
    "unknown_fee": "费率未知", "insufficient_depth": "盘口深度不足",
    "budget": "资金或敞口受限", "duplicate_event": "同场已处理",
    "no_book": "无可用盘口", "invalid_book": "盘口异常",
    "stale_book": "盘口过期", "stale_exchange_book": "交易所时间异常",
    "premature_request": "盘口请求过早", "already_resolved": "已结算",
    "ambiguous_settlement": "结算证据冲突",
    "unsupported_or_inactive": "不属于目标市场或不可交易", "mixed_batch": "同批出现卖出或其他方向",
    "unknown_event": "比赛标识不明", "market_mismatch": "市场信息不匹配",
    "no_open_market": "未找到开放市场", "below_minimum": "小于最低订单份额",
    "outside_training_scope": "不属于样本外目标领域", "interrupted": "服务中断，不追单",
}
STAGES = (("ts_ms", "源成交"), ("seen_ms", "收到信号"), ("meta_ms", "市场快照"),
          ("request_ms", "请求盘口"), ("received_ms", "收到盘口"),
          ("fill_ms", "模拟成交"), ("resolved_ms", "确认结算"))


def text(value):
    return "—" if value is None or value == "" else escape(str(value))


def stamp(ms):
    if ms is None:
        return "—"
    seconds, fraction = divmod(ms, 1000)
    return datetime.fromtimestamp(seconds, EAST).strftime("%Y-%m-%d %H:%M:%S") + f".{fraction:03d}"


def wallet_label(value):
    if isinstance(value, str) and value.startswith("0x") and len(value) > 14:
        value = value[:8] + "…" + value[-4:]
    return text(value)


def reason_label(value):
    return text(REASONS.get(value, value))


def percent(value):
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return "—"
    return f"{number:.1%}" if -1 <= number <= 1 else "—"


def funnel_card(f):
    if not f:
        return ""
    stages = (("新增源成交", "new_trades"), ("源买入", "buys"), ("订单尝试", "attempts"),
              ("已拒绝", "rejected"), ("模拟成交", "filled"))
    metrics = "".join(f"<div>{label}<strong>{text(f.get(key))}</strong></div>" for label, key in stages)
    hint = ""
    if f.get("filled") == 0:
        if f.get("attempts") == 0:
            if f.get("new_trades") == 0:
                hint = "尚未观察到新增源成交，请同时核对钱包心跳和数据缺口。"
            elif f.get("buys") == 0:
                hint = "已观察到源成交，但未收到新增买入。"
            else:
                hint = "有源买入，但尚未产生订单尝试。请查看下方处理记录。"
        elif f.get("attempts") and f.get("attempts") == f.get("rejected"):
            hint = "订单尝试均被拒绝，尚无模拟成交。"
        else:
            hint = "尚无模拟成交，请查看订单状态。"
    reasons = "　".join(f"{reason_label(k)} {text(v)}" for k, v in (f.get("reason_counts") or {}).items())
    filters = "　".join(f"{label} {text(f.get(key))}" for label, key in (
        ("历史基线", "baseline"), ("晚到", "late"), ("已有活动", "prior_activity"), ("仅卖出", "sell_only")))
    return f'''<section><h2>信号漏斗</h2><div class="metrics">{metrics}</div>
        <p class="warn">{hint}</p><p>{filters}</p><p>原因分布：{reasons or "—"}</p>
        <p>源成交按钱包采集，订单按组独立统计，数量不一定一一对应。</p></section>'''


def recent_card(recent):
    if recent is None:
        return ""
    rows = []
    for r in recent:
        rows.append(f'''<tr><td>{stamp(r.get("ts_ms"))}</td><td>{wallet_label(r.get("wallet"))}</td>
            <td class="wrap">{text(r.get("title"))}</td><td>{text(r.get("side"))}</td>
            <td>{text(r.get("price"))}</td><td>{reason_label(r.get("decision"))}</td>
            <td>{stamp(r.get("seen_ms"))}</td></tr>''')
    body = "".join(rows) or '<tr><td colspan="7">暂无源成交记录</td></tr>'
    return f'''<section><h2>最新源成交</h2><div class="scroll compact"><table><thead><tr>
        <th>源成交时间</th><th>钱包</th><th>市场</th><th>方向</th><th>价格</th><th>处理</th><th>接收时间</th>
        </tr></thead><tbody>{body}</tbody></table></div></section>'''


def research_card(research):
    if not research:
        return ""
    errors = "　".join(f"{reason_label(k)} {text(v)}" for k, v in (research.get("error_types") or {}).items())
    rows = []
    for r in research.get("leaders") or []:
        reasons = "、".join(reason_label(k) for k in r.get("reasons") or [])
        rows.append(f'''<tr><td>{wallet_label(r.get("wallet"))}</td><td>{text(r.get("segment"))}</td>
            <td>{text(r.get("n"))}</td><td>{percent(r.get("win_rate"))}</td><td>{percent(r.get("lower"))}</td>
            <td>{percent(r.get("edge"))}</td><td class="wrap">{reasons or "—"}</td></tr>''')
    body = "".join(rows) or '<tr><td colspan="7">暂无可展示的评估结果</td></tr>'
    return f'''<section><h2>研究队列 · 高置信度钱包评估</h2>
        <p>已分析 <b>{text(research.get("analyzed"))} / {text(research.get("total"))}</b>　
        高置信度 {text(research.get("eligible"))}　分层候选 {text(research.get("candidate_count"))}　
        缓存命中 {text(research.get("cache_hits"))}　异常 {text(research.get("errors"))}　
        更新 {stamp(research.get("updated_ms"))}</p>
        <p>异常分布：{errors or "—"}</p>
        <p>每个钱包显示优先评估的一个价格桶。@ 为参考价，按费率参数 0.05 预筛。
        历史回填不计入模拟收益，统计下界不保证未来胜率或盈利。</p>
        <div class="scroll compact"><table><thead><tr><th>钱包</th><th>细分</th><th>样本</th>
        <th>胜率</th><th>统计下界</th><th>估计优势</th><th>评估原因</th>
        </tr></thead><tbody>{body}</tbody></table></div></section>'''


def probes_card(probes):
    if probes is None:
        return ""
    labels = (("拒单", "rejected"), ("结果已确认", "resolved"), ("方向获胜", "wins"),
              ("可估算", "hypothetical_n"), ("盘口观测", "markouts"), ("缺失", "missing"))
    metrics = "".join(f"<div>{label}<strong>{text(probes.get(key))}</strong></div>"
                      for label, key in labels)
    net = probes.get("hypothetical_net") if probes.get("hypothetical_n") else None
    value = "暂无可估算收益" if net is None else f"{text(net)} USD"
    return f'''<section><h2>拒单跟踪与盘口观测</h2><div class="metrics">{metrics}</div>
        <p class="warn">假设净盈亏：{value}　·　反事实估算，不计入模拟收益。</p>
        <p>方向获胜不代表实际可成交或盈利。缺失数据以 — 表示，不按零计算。</p></section>'''


def performance_card(performance):
    if performance is None:
        return ""
    rows = []
    for r in performance:
        pool = r.get("pool")
        if r.get("paused"):
            status = '<span class="warn">已暂停</span>'
        elif r.get("reviewable"):
            status = '<span class="won">可复核</span>'
        else:
            status = "观察中"
        reasons = "、".join(reason_label(k) for k in r.get("reasons") or [])
        roi = r.get("roi")
        roi_label = f"{roi:.1%}" if type(roi) in (int, float) and -float("inf") < roi < float("inf") else "—"
        rows.append(f'''<tr><td>{wallet_label(r.get("wallet"))}</td><td>{text(GROUPS.get(pool, pool))}</td>
            <td>{text(r.get("segment"))}</td><td>{text(r.get("n"))}</td><td>{text(r.get("days"))}</td>
            <td>{percent(r.get("win_rate"))}</td><td>{roi_label}</td><td>{text(r.get("net"))}</td>
            <td class="wrap">{status} {reasons}</td></tr>''')
    body = "".join(rows) or '<tr><td colspan="9">暂无前向样本，等待模拟订单结算</td></tr>'
    return f'''<section><h2>前向表现榜</h2>
        <p>按组和细分独立核算。可复核不等于实盘授权；— 表示缺少数据。</p>
        <div class="scroll compact"><table><thead><tr><th>钱包</th><th>组别</th><th>细分</th>
        <th>样本</th><th>天数</th><th>胜率</th><th>ROI</th><th>净盈亏 · USD</th><th>状态与原因</th>
        </tr></thead><tbody>{body}</tbody></table></div></section>'''


def timeline(order):
    seen = order.get("seen_ms")
    rows = []
    for key, label in STAGES:
        at = order.get(key)
        if at is not None:
            offset = f"{at - seen:+,} ms" if seen is not None else "—"
            rows.append(f"<li><b>{offset}</b><span>{label}</span><time>{stamp(at)}</time></li>")
    return "<ol>" + "".join(rows) + "</ol>" if rows else "<p>暂无时间记录</p>"


def order_card(order):
    status = order["status"]
    css = status if status in STATUS else "unknown"
    reason = order.get("reason")
    note = ""
    if reason:
        label = REASONS.get(reason, "")
        note = f'<div class="warn">{label} <code>{text(reason)}</code></div>'
    fields = (("源钱包", "wallet"), ("事件", "event"), ("市场", "condition"), ("资产", "token"),
              ("源首批金额", "source_usd"), ("半深度均价", "stress_vwap"),
              ("源成交价", "price"), ("模拟均价", "price_vwap"), ("份额", "shares"),
              ("费用 · USD", "fee_usd"), ("成本 · USD", "cost_usd"), ("每份兑付", "payout"))
    info = "".join(f"<dt>{label}</dt><dd>{(wallet_label if key == 'wallet' else text)(order.get(key))}</dd>"
                   for label, key in fields)
    title = text(order.get("title") or order.get("event"))
    if "source_multiple" in order:
        multiple = order["source_multiple"]
        ratio = f"{multiple:.2f}×" if type(multiple) in (int, float) and 0 <= multiple < float("inf") else "—"
        info += f"<dt>源投入倍数</dt><dd>{ratio} · 相对该钱包同细分历史投入中位数</dd>"
    if order.get("confidence"):
        c = order["confidence"]
        info += f"<dt>同价样本</dt><dd>{text(c.get('n'))}</dd>"
        for label, k in (("历史命中率", "win_rate"), ("后段命中率", "holdout_win_rate"),
                         ("统计下界", "lower"), ("压力后优势", "edge")):
            info += f"<dt>{label}</dt><dd>{percent(c.get(k))}</dd>"
    return f'''<details><summary><span class="{css}">{text(STATUS.get(status, status))}</span>
        <strong>{title}</strong> · {text(order.get("side"))} {text(order.get("outcome"))}
        <div>信号 {stamp(order.get("seen_ms"))}　净盈亏 {text(order.get("net_usd"))} USD</div>{note}
        </summary><div class="inner"><h3>订单时间线 · 相对收到信号</h3>{timeline(order)}
        <dl>{info}</dl></div></details>'''


def group_card(group):
    name = group["name"]
    metrics_data = group.get("matched", {})
    history = ""
    if metrics_data:
        def rate(key):
            value = metrics_data.get(key)
            return f"{value:.2%}" if type(value) in (int, float) else "—"
        history = (f"<p>同一批已结算 {text(metrics_data['n'])} 场：源价持有毛 ROI {rate('source_hold_roi')}"
                   f"　模拟净 ROI {rate('copy_roi')}（源价假设非钱包实际收益）</p>")
        for key, label in (("1m", "1 分钟"), ("5m", "5 分钟"), ("closing", "赛前 1 分钟")):
            record = metrics_data["changes"].get(key)
            if record:
                history += f"<p>{label}中价相对跟单均价 {record['mean']*100:+.2f}¢ · {text(record['n'])} 场</p>"
    stats = (("已结算净盈亏", "net"), ("未结算敞口", "exposure"), ("可用现金", "cash"))
    metrics = "".join(f"<div>{k}<strong>{text(group.get(v))}</strong></div>" for k, v in stats)
    counts = "　".join(f"{label} {text(group['counts'].get(k, 0))}" for k, label in STATUS.items())
    orders = "".join(map(order_card, group["orders"])) or "<p>暂无订单记录</p>"
    return f'''<section><small>{text(name)}　/　{text(group["wallet_count"])} 个钱包</small>
        <h2>{text(GROUPS.get(name, name))}</h2><div class="metrics">{metrics}</div>
        <p>{counts}</p>{history}<h3>最近订单 · 点击展开</h3>{orders}</section>'''


def wallet_row(wallet, now):
    last = wallet.get("last_ok_ms")
    if last is None:
        status = "尚无心跳"
    elif last > now:
        status = "时间异常"
    else:
        status = "心跳过期" if now - last > STALE_MS else "正常"
    css = "won" if status == "正常" else "warn"
    cells = "".join(f"<td>{text(wallet.get(k))}</td>" for k in ("polls", "trades", "gaps"))
    return (f'<tr><td><code>{wallet_label(wallet.get("wallet"))}</code></td><td class="{css}">{status}</td>'
            f"<td>{stamp(last)}</td>{cells}</tr>")


STYLE = """
*{box-sizing:border-box}body{margin:0;background:#0b1118;color:#e5edf6;font:15px/1.65 system-ui,sans-serif;
font-variant-numeric:tabular-nums}main{max-width:1240px;margin:auto;padding:4vw 3vw;overflow-wrap:anywhere}
h1,h2,h3,p{margin:.35em 0}h1{font-size:clamp(25px,4vw,40px)}h3{font-size:15px;margin-top:1.4em}
small,b,.won{color:#6be0be}small{letter-spacing:.09em;text-transform:uppercase;font-weight:650}
p,time,dt,summary div{color:#a0b4c8;font-size:13px}.warn,.pending{color:#fac976}.lost{color:#ff939a}
.rejected{color:#b6c6d7}.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,460px),1fr));gap:18px}
section{min-width:0;background:#131e2a;border:1px solid #273648;border-radius:16px;padding:16px;margin-top:16px}
.grid{margin-top:16px;gap:16px}.grid section{margin-top:0}h2{font-size:19px}
.metrics{display:flex;gap:14px;flex-wrap:wrap;margin:18px 0}.metrics div{flex:1;min-width:90px;color:#a0b4c8;font-size:13px}
.metrics strong{display:block;color:white;font-size:20px}summary{cursor:pointer;padding:14px 0}summary:hover{color:#6be0be}
summary span{margin-right:8px}details,li,td{border-top:1px solid #29394b}.inner{padding:1px 14px;background:#0e1822}
ol{padding:0}li{display:flex;align-items:center;gap:8px;flex-wrap:wrap;padding:8px 0}li b{min-width:100px}time{margin-left:auto}
dl{display:grid;grid-template-columns:90px 1fr;gap:5px;padding-bottom:14px}dd{margin:0;font:13px/1.6 monospace}
table{border-collapse:collapse;white-space:nowrap;width:100%;font-size:14px}th,td{text-align:left;padding:10px 14px 10px 0}
.scroll{overflow:auto}#age{font-weight:bold}header{border-left:4px solid #6be0be;padding-left:18px}
.compact{max-height:290px}.compact th{position:sticky;top:0;background:#131e2a}.wrap{white-space:normal;min-width:180px}
"""


def render(state) -> str:
    """Render one immutable snapshot; the local clock never requests new data."""
    now = state["now_ms"]
    groups = "".join(map(group_card, state["groups"])) or "<p>暂无研究组</p>"
    wallets = "".join(wallet_row(w, now) for w in state["wallets"])
    wallets = wallets or '<tr><td colspan="6">暂无跟踪钱包</td></tr>'
    errors = "".join(f'<p class="warn">{text(e)}</p>' for e in state["errors"]) or "<p>暂无错误记录</p>"
    return f'''<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; base-uri 'none'; form-action 'none'">
<title>体育跟单 · 模拟跟踪</title><style>{STYLE}</style></head><body><main>
<header><small>PolyQuant　/　仅供研究 · 非实盘</small><h1>体育跟单 · 模拟跟踪</h1>
<p>北京时间 UTC+8　·　金额 USD　·　各组独立核算，不合并收益</p>
<p>入组 {stamp(state["enrolled_ms"])}　·　快照 {stamp(now)}</p>
<div id="age" class="warn" data-ms="{int(now)}">静态快照 · 超过 120 秒请核实心跳</div>
</header>{funnel_card(state.get("funnel"))}{probes_card(state.get("probes"))}
{performance_card(state.get("performance"))}<div class="grid">{groups}</div>
{recent_card(state.get("recent"))}{research_card(state.get("research"))}
<section><h2>钱包状态</h2><p>以快照为准，距上次成功超过 120 秒标为过期。</p>
<div class="scroll"><table><thead><tr><th>源钱包</th><th>心跳</th><th>最近成功</th><th>轮询</th>
<th>成交记录</th><th>缺口</th></tr></thead><tbody>{wallets}</tbody></table></div></section>
<section><h2>最新错误</h2>{errors}</section></main>
<script>const el = document.getElementById("age");
function clock() {{
  const now = Date.now(), age = now - Number(el.dataset.ms);
  const time = new Date(now + 28800000).toISOString().slice(0,19).replace("T", " ");
  const label = age < 0 ? "时钟偏差" : age > {STALE_MS} ? "快照心跳过期，请核查服务" :
    location.protocol === "http:" ? "每 15 秒刷新 · 展开订单时暂停" : "静态快照，不自动更新数据";
  el.textContent = "当前时间 " + time + "　·　" + label;
}}
clock(); setInterval(clock, 1000);
if (location.protocol === "http:") setInterval(() => {{
  if (!document.querySelector("details[open]") && !document.hidden) location.reload();
}}, 15000);</script></body></html>'''
