"""V7 paper dashboard. Read the atomically published report, never the ledger."""
from datetime import datetime, timedelta, timezone
from html import escape
import json
from pathlib import Path
import time

import arrival_audit
import ladder_view
from dashboard_nav import CSS as NAV_CSS, ICON_LINK, version_bar

STATUS = Path("../v7/data/forward.status.json")
BJ = timezone(timedelta(hours=8))
LABEL = {
    "late_source":"首次发现时已超过 12 秒", "decision_ttl":"决策时超源时限", "seen_ttl":"观察后超过 4 秒",
    "non_buy":"非买入", "missing_tx":"缺少交易标识", "invalid_size":"数量无效", "off_roster":"不在名单",
    "pre_enrollment":"启动前的历史信号", "clock":"时间戳异常", "shadow_busy":"影子队列已满",
    "mapping_expired":"未在时限内映射", "mapping_sent":"补齐后送审", "mapping_duplicate":"补查重复标的",
    "mapping_busy":"补查队列满", "mapping_clock":"映射时间异常", "no_sports_type":"无体育盘口类型",
    "unknown_fee":"费用规则不明", "intent_busy":"行为分析队列已满", "quoted":"影子报价成立",
    "cold_start": "同组样本不足", "confidence": "胜率下界不足", "risk": "风险限额",
    "paper": "模拟建仓", "insufficient_edge": "扣费后优势不足", "min_shares": "不足最小份额",
    "invalid_book": "盘口无效", "insufficient_depth": "深度不足", "price_chase": "超出追价",
    "stale_or_ineligible": "过期或不符合准入", "segment_not_target": "非目标市场",
    "same_tx": "重复交易", "duplicate_event": "重复赛事", "in_flight": "同标的报价中",
    "metadata_unavailable": "市场信息缺失", "book_unavailable": "报价不可用",
    "expired": "行情或时限失效", "not_prematch": "非赛前", "busy": "队列已满",
    "queue_expired": "排队超时", "market_closed": "已收盘", "unknown_start": "开赛时间未知",
}


def safe(value):
    return escape(str(value))


def usd(value):
    return "—" if value is None else f"${value:,.2f}"


def rate(value):
    return "—" if value is None else f"{value:.2%}"


def clock(ms):
    return datetime.fromtimestamp(ms / 1000, BJ).strftime("%m-%d %H:%M:%S")


def meter(n, total):
    return f'<progress value="{max(0, min(n, total))}" max="{total}"></progress>'


def table(headers, rows, empty="等待符合条件的事件"):
    fields = "".join(f"<th>{text}</th>" for text in headers)
    body = "".join("<tr>" + "".join(f"<td>{x}</td>" for x in row) + "</tr>" for row in rows)
    if not body:
        body = f'<tr><td class="empty" colspan="{len(headers)}">{empty}</td></tr>'
    return f'<div class="scroll"><table><thead><tr>{fields}</tr></thead><tbody>{body}</tbody></table></div>'


def reasons(counts):
    total = sum(counts.values())
    return "".join(
        f'<div class="reason"><span>{safe(LABEL.get(key,key))}</span>{meter(n,total)}<b>{n:,}</b></div>'
        for key, n in sorted(counts.items(), key=lambda item: -item[1]) if n
    ) or "<p>暂无记录</p>"


def metric(v, digits=3):
    return "—" if v is None else f"{v:.{digits}f}"


def supply(roster, now, capital):
    """Historical availability stress only. No payout, future label or order data."""
    end = roster["updated_ms"]
    if not 0 <= now - end <= 900000:
        raise ValueError("stale roster")
    events, bands = set(), {}
    for wallet, info in roster["model"].items():
        for name, history in info["segments"].items():
            cutoff = history["observed_ms"]
            if not end - 2*86400000 <= cutoff <= end:
                continue
            for sample in history["samples"]:
                event = str(sample["event"]).strip()
                stamp = sample["ts_ms"]
                price = float(sample["price"])
                if not event or not 0 < price <= 1 or not cutoff - 90*86400000 <= stamp < cutoff:
                    continue
                bands.setdefault((wallet, name, int(price*20)), set()).add(event)
                if stamp >= end - 30*86400000:
                    events.add(event)
    largest = max(map(len, bands.values()), default=0)
    n = len(events)
    limit = capital / 200
    rows = []
    for goal in (10000, 100000):
        needed = int(-(-(goal*100) // (3*limit)))
        rows.append([f"${goal:,}", f"{needed:,}", f"{max(0,needed-n):,}", usd(goal/(.03*n) if n else None)])
    return ('<section id="supply"><h2>机会供给压力测试 <small>历史参照 · 不参与验收</small></h2>'
            f'<p>上游已分析 {roster["analyzed"]:,} 个钱包，当前模型名单 {len(roster["model"])} 个（不含对照）。'
            f'名单中近 30 天历史去重赛事 <b>{n:,}</b> 个；按历史源价每 5¢ 分组，最大同钱包同类组 <b>{largest}</b> 场（最多 90 天）。</p>'
            + table(["30 天净利目标", "至少需满仓事件", "相对历史数量缺口", "按历史数量所需平均每场"], rows)
            + f'<p>按净 ROI 3%、每场上限 {usd(limit)} 反推。即使每场都能买满也要满足数量要求。历史筛选存在选择偏差，数据截止时间可能不同；源价非成交价，不保证重复获得。</p></section>')


def discovery_panel(roster, now):
    d = roster.get("discovery")
    if not d:
        return ""
    stamp = d["last_ms"]
    state = "等待第一批" if not stamp else f"最近成功 {clock(stamp)}"
    if stamp and not 0 <= now - stamp <= 360000:
        state += " · 采样延迟"
    return (f'<section id="discovery"><h2>赛前钱包发现 <small>{state}</small></h2>'
            f'<div class="stats"><div>24h 公开页<b>{d["pages"]:,}</b></div><div>核验市场请求<b>{d["requested"]:,}</b></div>'
            f'<div>新增钱包×赛事<b>{d["added"]:,}</b></div><div>累计新候选<b>{d["queued"]:,}</b></div>'
            f'<div>已研究<b>{d["studied"]:,}</b></div><div>当前通过模型筛选<b>{d["passed"]:,}</b></div></div>'
            "<p>抽样而非全市场。7 天内至少两场不同赛前买入才进入研究队列；候选不等于交易信号。</p></section>")


def breadth_panel(roster, now):
    b = roster.get("breadth")
    if not b:
        return ""
    state = clock(b["last"]) if b["last"] else "等待首次采样"
    if b["last"] and not 0 <= now-b["last"] <= 360000:
        state += " · 采样延迟"
    rows = []
    for name, stats in sorted(b["segments"].items(), key=lambda p:-p[1]["pairs"]):
        valid = stats.get("valid",0)
        rows.append([safe(name),stats["pairs"],stats["wallets"],stats["repeat"],
                     f'{valid} / {stats.get("probes",0)}', stats["medium"] if valid else "—",stats["large"] if valid else "—",stats.get("forward",0),
                     stats.get("settled",0),rate(stats.get("hit")),rate(stats.get("source"))])
    labels = {"ok":"有效深度", "thin":"不足最小份额", "chase":"追价范围外", "stale":"盘口超过 1.5 秒",
              "before_confirmation":"早于市场核验", "clock":"时间异常", "identity":"标的不符",
              "timeout":"超时或临近开赛", "minimum":"最小份额未知", "empty":"无卖盘",
              "invalid":"报价格式异常", "unavailable":"读取失败", "legacy":"旧记录未分因"}
    detail = " · ".join(f'{safe(x["source"].upper())} {safe(labels.get(x["reason"], x["reason"]))} {x["n"]:,}'
                         for x in b.get("quality", []))
    return (f'<section id="breadth"><h2>跨市场前向验证 <small>只观察 · 最近采样 {state}</small></h2>'
            f'<p>近 24 小时抽样 {b["pages"]:,} 页 · 请求核验 {b["requested"]:,} 个市场 · 非赛前或不可交易 {b["live"]:,} · 无法核验 {b["invalid"]:,} · 新增钱包×赛事 {b["pairs"]:,}</p>'
            + table(["市场类型","7 天钱包×赛事","钱包","重复参与","有效 / 抽查","≥$500","≥$1,000","累计验证场次","已结算","方向命中率","平均源价"],rows,"等待可核验的赛前成交")
            + "<p>7 天内每场首次抽查，仅取追价范围内卖盘的 25%，按手续费前本金统计；缺测不算零深度。抽查不代表已成交。</p>"
            + (f"<p><b>首次抽查结果：</b>{detail}</p>" if detail else "")
            + "<p>同一钱包同类市场先出现两场不同赛事，只评估之后的新比赛，每场最多一次。各类至少 100 场已结算才显示比率。源价不是可执行买价，结果不计入组合或自动晋级。</p></section>")


def supply_panel(s):
    try:
        roster = json.loads(Path("../v4/data/selection.json").read_text())
        now = int(time.time()*1000)
        return supply(roster, now, s["capital_usd"]) + discovery_panel(roster, now) + breadth_panel(roster,now)
    except (OSError, KeyError, ValueError, TypeError, ArithmeticError, AttributeError):
        return '<section id="supply">历史名单不可用或过期，不估算机会供给。</section>'


def capital_panel(s):
    d=s.get("stress")
    if not d:
        return ""
    html=[f'<section id="stress"><h2>四档本金压力测试 <small>自 {clock(d["since_ms"])} · 后台待处理 {d["queued"]}</small></h2>']
    for mode,label in [("strict","严格策略 · 置信与净优势双门槛"),("capacity","容量参照 · 不筛选胜率，不计入验收")]:
        html.append(f"<p><b>{label}</b></p>")
        rows=[]
        for x in d["rows"]:
            if x["mode"]!=mode:
                continue
            rows.append([f'${x["capital_usd"]:,}',f'{x["orders"]} / {x["observed"]}',x["partial"],
                         usd(x["turnover_usd"]),usd(x["pending_usd"]),usd(x["cash_usd"]),x["settled"],
                         usd(x["realized_usd"]) if x["settled"] else "—",rate(x["roi"]),rate(x["win_rate"]),
                         rate(x["drawdown"]),f'{x["risk_skips"]} / {x["edge_skips"]} / {x["depth_skips"]}'])
        html.append(table(["本金","成交 / 观察","缩量","累计投入","待结算","可用现金","结算数","已实现净额","ROI","胜率","回撤","风控 / 优势 / 深度拒绝"],rows))
    html.append("<p>同一时刻的可用盘口，按原始顺序和各自风险预算计算。各情景互斥，不相加，不代表真实资金成交。</p></section>")
    return "".join(html)


def evidence_panel(s):
    if "consensus" not in s:
        return ""
    c, o = s["consensus"],s["odds"]
    parts=['<section id="ranking"><h2>模型钱包 · 研究排名</h2>']
    ranked=[]
    for r in s.get("ranking",{}).get("rows",[]):
        ranked.append([safe(r["wallet"]),safe(r["segment"]),metric(r["score"],1) if r["score"] is not None else "待验证",
                       rate(r["history"]),rate(r["trimmed"]),f'{r["settled"]} / {r["observations"]}',rate(r["win_rate"]),
                       rate(r["lower"]),rate(r["full_500"]),r["marks"],metric(r["clv_cents"])])
    parts.append(table(["钱包","市场","综合分","历史留出 ROI","去极值 ROI","前向结算 / 观察","命中率","下界","$500 满额率","收盘样本","CLV 代理 ¢"],ranked,"暂无有效模型名单"))
    parts.append("<p>当前名单历史稳健收益 15% · 入组后 180 天内前向命中下界 40% · 盘口容量 20% · 赛前价格优势 25%。至少 100 次结算、50 份赛前报价且覆盖 ≥60% 才评分。仅作研究，不改变仓位。</p></section>")
    parts.append(f'''<div class="pair"><section id="consensus"><h2>钱包共识 <small>24 小时 · 60 秒窗口</small></h2>
      <div class="stats"><div>原始多钱包<b>{c["raw_multi"]}</b></div><div>关联折叠<b>{c["collapsed"]}</b></div>
      <div>历史不足<b>{c["insufficient"]}</b></div><div>去相关共识<b>{c["adjusted_multi"]}</b></div></div>
      <p>每标的首个完整窗口；相同交易或此前至少 3 个标的在 5 秒内同步首买则合并。至少两组各有 5 个历史标的才计数，不能证明实际控制人独立。</p>''')
    parts.append(table(["钱包 A","钱包 B","共用交易","同步标的"],
        [[safe(x["a"]),safe(x["b"]),x["shared_tx"],x["sync_tokens"]] for x in c["pairs"]],"暂无满足条件的关联对"))
    state={"loaded":"已读取 · 逐场校验","invalid":"快照无效","stale":"外部报价已过期"}.get(s["engine"].get("odds_state"),"未接入外部报价")
    parts.append(f'''</section><section id="odds"><h2>外部赔率去水 <small>{state}</small></h2>
       <div class="stats"><div>匹配 / 入样<b>{o["matched"]} / {o["total"]}</b></div><div>已结算<b>{o["settled"]} / {o["min_n"]}</b></div>
       <div>Brier 改善<b>{metric(o["brier_gain"],4)}</b></div></div>
       <p>至少两个不同集团的同规则二元报价。正改善代表优于卖一基准；不足 100 个匹配结果不公布分数。无来源时不回填平台价格。</p>''')
    if o["reasons"]:
        parts.append(reasons(o["reasons"]))
    parts.append("</section></div>")
    return "".join(parts)


def lab(s):
    r = s.get("research")
    if not r:
        return ""
    if r.get("unavailable"):
        return '<section class="red">研究区快照不可用，以下账户数据不含影子报价。</section>'
    sh, i, m = r["shadow"], r["intent"], r["model"]
    parts = ['<section id="goals"><h2>目标验收 <small>仅正式纸仓 · 不含影子报价和假设成交</small></h2>']
    rows = []
    for t in s["targets"]:
        rows.append([f'${t["goal"]:,} / 30 天', "达到研究门槛" if t["qualified"] else "尚未通过",
                     f'{t["completed"]} / {t["periods"]}', rate(t["coverage"]),
                     f'{t["settled"]} / {t["minimum"]}', f'{rate(t["rate"])} / {t["required_rate"]:.0%}',
                     rate(t["roi"]),rate(t["drawdown"]),metric(t["p95"],0), f'{t["passed_periods"]} / {t["periods"]}',
                     rate(t.get("lower")),usd(t.get("slow_profit")),t.get("robust_periods","—")])
    parts.append(table(["净利目标", "状态", "已满周期", "时段覆盖", "结算 / 要求", "胜率 / 要求", "净 ROI", "已实现回撤", "观察 P95 ms", "净利达标期","胜率下界","剔除慢单正收益","压力达标期"],rows))
    parts.append("<p>滚动 90 / 180 天按 30 天分段，每段净利均须达标。5 分钟心跳时段覆盖 ≥99%，净 ROI ≥3%，已实现最大回撤 &lt;10%，已结算订单观察至决策 P95 &lt;300 ms。另要求胜率下界过线，并剔除耗时 ≥300ms 或缺时延的盈利、保留所有亏损后仍逐期达标。未满窗口不外推，不代表实盘通过。</p></section>")
    parts.append(capital_panel(s))
    parts.append(evidence_panel(s))
    parts.append(supply_panel(s))
    parts.append(f'<section id="lab"><h2>影子研究 <small>自 {clock(sh["since"])} 起 · 不参与交易，不计入收益</small></h2>')
    parts.append('<div class="pair"><div><b>市场分类 · 元数据核验前的记录</b>' + reasons(sh["markets"]) + '</div><div><b>补映射与报价 · 各阶段计数</b>' + reasons(sh["counts"]) + "</div></div>")
    parts.append("<p>仅观察非目标市场和限时补齐身份的信号，每赛事首个可执行报价上限 $500。补查只使用确认后的盘口。各阶段可能重叠，不等于独立订单。</p>")
    parts.append(table(["类别","来源","影子事件","已结算","可成交成本","结算成本","假设净额"],
        [[safe(x["segment"]), "补映射" if x["origin"]=="remapped" else "非目标市场", x["n"],x["settled"],usd(x["cost"]),usd(x["settled_cost"]),usd(x["net"])] for x in sh["quotes"]],
        "暂未取得满足时序、价格、最小份额和深度的赛前影子报价") + "</section>")
    parts.append(f'''<div class="pair"><section><h2>持续买入 <small>最近 24 小时 · 60 秒观察窗</small></h2>
    <div class="stats"><div>去重买入交易<b>{i["txs"]:,}</b></div><div>同钱包复买<b>{i["repeat"]} / {i["anchors"]}</b></div>
    <div>首笔不足 $5 后累计达标<b>{i["crossed_5"]} / {i["small"]}</b></div><div>其他钱包同方向<b>{i["multi_wallet"]} / {i["anchors"]}</b></div></div>
    <p>仅统计完整窗口。窗口可重叠，多钱包不一定是独立信号。</p></section>
    <section><h2>分层预测对照 <small>冻结入样时预测，结算后计分</small></h2>
    <div class="stats"><div>已结算预测<b>{m["n"]} / {m["min_n"]}</b></div><div>模型 / 卖一 Brier<b>{metric(m["brier"])} / {metric(m["market_brier"])}</b></div>
    <div>Brier 改善<b>{metric(m["brier_gain"],4)}</b></div><div>校准误差<b>{rate(m["ece"])}</b></div>
    <div>预测 ≥75% 的实际胜率<b>{rate(m["high_win_rate"])} · {m["high_n"]} 场</b></div></div>
    <p>正改善表示优于同场卖一基线。总体和高概率组各至少 100 个结果才显示对应指标。</p></section></div>''')
    marks = []
    for key,title in [("5s","观察后 5 秒"),("60s","观察后 60 秒"),("pre60s","赛前约 60 秒")]:
        x = r["marks"][key]
        marks.append([title, f'{x["observed"]} / {x["due"]}',x["missed"],rate(x["coverage"]),metric(x["ask_delta_cents"]),metric(x["mid_delta_cents"]),metric(x["bid_delta_cents"]),metric(x["fill_bid_delta_cents"])])
    parts.append('<section><h2>价格跟踪 <small>每份美分 · 正值有利于买方</small></h2>' + table(["窗口","有效 / 到期","缺测","覆盖率","卖一变化","中价 − 初始卖一","买一 − 初始卖一","买一 − 纸仓含费均价"],marks))
    parts.append("<p>仅跟踪主策略观察样本，严格要求新鲜双边盘口。赛前中价差仅作 CLV 代理，非卖出成交或结算收益；缺测不回填。</p></section>")
    return "".join(parts)


def sensitivity_panel(a, labels):
    if a["truncated"] or not a.get("sensitivity"):
        return ""
    rows=[]
    for k,d in a["sensitivity"].items():
        if not d["wallets"]:
            continue
        rows.append([labels[k],d["wallets"],rate(d["top_share"]),d["conditions"],d["blocks"],
                     metric(d["market_p50"],0),d["outside_n"],metric(d["outside_p50"],0)])
    if not rows:
        return ""
    note = ""
    if a["sensitivity"]["cache"]["wallets"]==1:
        note = '<p class="red">旁路配对只覆盖一个钱包，不能据此推断其他钱包的速度或收益。</p>'
    return ("<h2>时差集中度 <small>仅严格同笔配对</small></h2>" + note
            + table(["来源","钱包数","最大钱包占比","市场条件数","区块数","市场等权 ms","剔除后笔数","剔除后中位 ms"],rows)
            + "<p>每个市场条件先取节省中位数，再等权取中位数。剔除配对最多的钱包（含并列），无剩余样本时显示 —。多个盘口可能属于同场比赛。</p>")


def arrival_panel(now):
    a = arrival_audit.snapshot(now)
    if not a:
        return '<section id="arrival">信号到达诊断暂不可用，未影响策略判断。</section>'
    labels={"wallet":"钱包 API", "chain":"常规链上", "direct":"直连 · 预热", "cache":"直连 · 旁路", "unmapped":"链上 · 待映射"}
    rows=[]
    for k,name in labels.items():
        r=a["delays"][k]
        pair=a["pairs"].get(k,{})
        n=pair.get("n",0)
        ahead=rate(pair["ahead"]/n) if n and not a["truncated"] else "—"
        delta=metric(pair.get("saved_ms"),0) if not a["truncated"] else "—"
        rows.append([name,r["n"],metric(r["p50"],0),metric(r["p95"],0),r["late"],pair.get("n","—"),ahead,delta,pair.get("missing","—"),pair.get("mismatch","—")])
    note = " · 每路超限部分已截断，隐藏比较" if a["truncated"] else ""
    return (f'<section id="arrival"><h2>信号到达诊断 <small>近 1 小时 · {clock(a["start"])} 起 · 每 30 秒更新{note}</small></h2>'
            f'<p>直连相对常规链头 {a["height_gap"]:+d} 块 · 冲突剔除 {a["conflicts"]} · 无效 {a["invalid"]}。只看已满 60 秒的源交易，不是决策或成交耗时。</p>'
            + table(["来源","去重买入","P50 ms","P95 ms","超过 12s","同笔配对","直连先到率","节省中位 ms","证据不全","不匹配"], rows)
            + "<p>旁路仅用成交前 24 小时内已核验的身份缓存，绝不进入订单。直连与常规链上按交易哈希和日志序号配对，复核区块、钱包、资产、数量与价格。节省为正表示直连更快；各行不能相加。</p>"
            + sensitivity_panel(a,labels) + "</section>")


def inplay_panel(s):
    lab = s.get("inplay")
    if not lab:
        return ""
    feed=s.get("sports_feed",{})
    connected=feed.get("connected",False)
    tone, indication = ("mint","比分流已连接") if connected else ("red","比分流未就绪")
    reasons_live={"market":"非支持盘口或状态不完整", "busy":"独立队列满", "late":"信号或排队超时",
                  "no_clock":"无新鲜可匹配时钟", "score_mismatch":"比分或节次不一致",
                  "no_timestamp":"仅接收时间，不能测算收益", "duplicate":"同场已记录",
                  "fee":"费率未知", "source":"无源价", "book":"无有效盘口", "expired":"报价过期或早于延迟",
                  "clock_lost":"报价期间时钟失效", "changed":"比分、节次或连接变动",
                  "quoted":"影子报价成功", "min_missing":"缺最小份额"}
    counts = {reasons_live.get(k,LABEL.get(k,k)):n for k,n in lab["reasons"].items()}
    body=[f'''<section id="inplay"><h2>滚球影子研究 <small>独立账本 · 不下单 · 不参与赛前验收</small></h2>
        <p><b class="{tone}">{indication}</b> · 本次进程消息 {feed.get("messages",0):,} · 可解析但缺源时间 {feed.get("unstamped",0):,} · 其他不可用 {feed.get("unusable",0):,}</p>
        <div class="stats"><div>匹配比赛<b>{lab["games"]:,}</b></div><div>严格影子报价<b>{lab["quotes"]:,}</b></div>
        <div>假设投入<b>{usd(lab["cost"])}</b></div><div>已结算<b>{lab["settled"]:,}</b></div>
        <div>已结算成本<b>{usd(lab["settled_cost"])}</b></div><div>假设净额<b>{usd(lab["net"])}</b></div></div>
        <p>只观察两路链上探针命中的在赛市场。每场最多一笔 $100 上限影子报价；比分和节次必须一致，盘口须晚于模拟延迟且 ≤1 秒。无源时间的比赛仅做诊断。无报价不等于零收益。</p>''']
    body.append(table(["首次观察（北京）","赛事","市场","当时比分","节次","时钟","时间证据"],
        [[clock(x["at"]),safe(x["event"]),safe(x["segment"]),safe(x["score"]),safe(x["period"]),safe(x["clock"]),
          "有源时间" if x["strict"] else "仅接收时间"] for x in lab["recent"]],"等待滚球信号与新鲜比分匹配"))
    body.append("<p>累计检查结果（可含多笔同场信号）</p>"+reasons(counts)+"</section>")
    return "".join(body)


def quote_panel(s):
    p=s.get("quote_pairs")
    if not p:
        return ""
    parts=[f'''<section id="pairprobe"><h2>早到能否买得更便宜？ <small>近 24 小时 · 只测赛前 · 不计收益</small></h2>
    <div class="stats"><div>严格同笔配对<b>{p["matched"]}</b></div><div>双方可报价<b>{p["both"]}</b></div>
    <div>仅旁路有报价<b>{p["cache_only"]}</b></div><div>仅常规有报价<b>{p["chain_only"]}</b></div>
    <div>双方均满 $500<b>{p["full"]}</b></div><div>旁路更便宜<b>{p["better"]} / {p["full"]}</b></div></div>
    <p>双方可报价时平均提前 {metric(p["faster_ms"],1)} ms · 双方足额时平均节省 {metric(p["saved_cents"])} 美分 / 份。正值有利于直连旁路；没有可比报价时显示 —。</p>''']
    labels={"limited":"频率限制","delayed":"采样排队过久","not_prematch":"非赛前","metadata":"无元数据",
            "stale":"时序或盘口过期","quoted":"报价有效","book":"无有效盘口","price_chase":"追价超限",
            "market_type":"盘口类型未知","min_shares":"最小份额不足","insufficient_depth":"深度不足"}
    rows=[]
    for key,name in (("cache","直连旁路"),("chain","常规链上")):
        counts=p["reasons"].get(key,{})
        rows.append([name,sum(counts.values()),counts.get("quoted",0)," · ".join(
            f"{safe(labels.get(k,k))} {n}" for k,n in sorted(counts.items()) if k!="quoted") or "—"])
    parts.append(table(["采样来源","满 60 秒记录","可报价","其他原因（含未配对）"],rows))
    parts.append("<p>两路各自看到成交后才请求真实盘口，逐档扣费并限制深度、追价。单边缺测也可能源自限流或过期，不能直接当作成交优势。</p></section>")
    return "".join(parts)


def content(s, now):
    if s["paper_only"] is not True:
        raise ValueError("unexpected account")
    e = s["engine"]
    age = (now - e["heartbeat_ms"]) // 1000
    healthy = 0 <= age <= 20
    window = s["last_30d_or_less"]
    p = window["portfolio"]
    decisions, skips = s["decisions_all"], s["skips_all"]
    samples = sum(decisions.values())
    n, minimum = s["largest_settled_cohort"], s["min_cohort"]
    capacity = s["eligible_capacity_30d_before_risk_usd"]
    capital = s["capital_usd"]
    net = p["realized_usd"]
    tone = "mint" if net > 0 else "red" if net < 0 else ""
    live = "引擎在线" if healthy else "心跳异常 · 数据可能已过期"
    color = "mint" if healthy else "red"
    stage = "积累样本中" if n < minimum else "已有分组达到样本门槛"
    html = [f'''<div class="meta"><b class="{color}">● {live}</b> {safe(e["version"])}
        <span>心跳 {clock(e["heartbeat_ms"])} 北京时间</span><span>入组 {clock(s["enrolled_ms"])}</span>
        <span>名单 {e["wallets"]:,} 钱包</span><span>直连 #{e["direct"]:,} · V5 #{e["v5"]:,}</span></div>
        <div class="pair"><section class="hero"><label>纸面账户 · 近 30 天已实现净额</label>
        <strong class="{tone}">{usd(net)}</strong><p>初始本金 {usd(capital)} · 累计已实现 {usd(s["all_net"])}</p>
        <div class="stats"><div>可用现金<b>{usd(capital+s["all_net"]-p["pending_usd"])}</b></div>
        <div>当前敞口<b>{usd(p["pending_usd"])}</b></div><div>待结算订单<b>{s["pending_count"]:,}</b></div></div></section>
        <section><label>策略验证 · {stage}</label><h2>{n:,} / {minimum} <small>最大同组已结算数</small></h2>
        {meter(n,minimum)}<p>同钱包、市场分类及 5¢ 买价区间，近 180 天。达到样本门槛后仍需胜率下界 ≥75%、扣费后优势 ≥3%。</p>
        <div class="stats"><div>累计观察赛事<b>{samples:,}</b></div><div>未出结果<b>{s["unresolved"]:,}</b></div><div>累计建仓<b>{decisions.get("paper",0):,}</b></div></div></section></div>''']
    html.append(ladder_view.render(now))
    kpis = [("近 30 天建仓成本", usd(p["turnover_usd"])), ("已结算成本", usd(p["settled_cost_usd"])),
            ("已赢 / 已结算", f'{p["wins"]} / {p["settled"]}'), ("订单胜率",rate(p["win_rate"])), ("净 ROI",rate(p["settled_roi"]))]
    html.append('<section class="stats ribbon">' + "".join(f"<div>{k}<b>{v}</b></div>" for k,v in kpis) + "</section>")
    html.append('<div class="pair" id="flow"><section><h2>观察决策 · 累计赛事</h2>' + reasons(decisions) +
                f'</section><section><h2>跳过原因 · {sum(skips.values()):,} 条记录</h2>' + reasons(skips) +
                "<p>含多来源与重复记录，不等于独立交易机会。</p></section></div>")
    html.append(inplay_panel(s))
    html.append(lab(s))
    html.append(f'<section id="depth"><h2>资金容量 <small>近 30 天 · {window["events"]:,} 个观察事件</small></h2>')
    html.append(f"<p>通过胜率与净优势筛选的风险限额前容量：<b>{usd(capacity)}</b>。下列目标按假设净 ROI 3% 反推，不是收益预测。</p>")
    html.append('<div class="pair">')
    for target, required in sorted(s["required_30d_turnover_at_assumed_3pct_net_roi"].items(), key=lambda item:int(item[0])):
        html.append(f'<div class="goal">月净利 ${int(target):,} · 需结算 {usd(required)}<b>{rate(capacity/required)} 容量覆盖</b>{meter(capacity,required)}</div>')
    html.append("</div><p>同一盘口的十种假设预算，不可相加，不代表账户收益。观察不足 30 天按实际累计，不外推。</p>")
    tiers = window["physical_only_not_trades"]
    html.append(table(["假设单笔", "可部分或全成", "可全成", "全成占比", "可成交总额", "假设已结算净额"],
        [(f"${int(b):,}", r["partial_or_full"], r["full"], rate(r["full"]/window["events"] if window["events"] else None),
          usd(r["turnover_usd"]), usd(r["settled_net_usd"])) for b,r in sorted(tiers.items(),key=lambda x:int(x[0]))]) + "</section>")
    html.append(arrival_panel(now))
    html.append(quote_panel(s))
    latency = []
    for key,name in [("source_ms","源成交 → 决策 · ms"),("seen_to_decision_ms","观察 → 决策 · ms"),("compute_us","内部计算 · μs")]:
        latency.append([name] + [(window[key] or {}).get(q,"—") for q in ("p50","p95","p99")])
    html.append('<section id="latency"><h2>决策延迟 <small>仅近 30 天进入观察的样本，不是实盘成交延迟</small></h2>' + table(["阶段","P50","P95","P99"],latency) + "</section>")
    for orders in (True,False):
        key,title = ("orders","模拟订单") if orders else ("recent","观察明细")
        heads = ["北京时间","赛事","市场","钱包"] + (["成本","状态","净额","开赛"] if orders else ["卖一","同组数","下界","决策","报价","观察延迟 ms"])
        rows = []
        for r in s[key]:
            row = [clock(r["at"]),safe(r["event"]),safe(r["segment"]),safe(r["wallet"])]
            if orders:
                row.extend([usd(r["cost"]), {None:"待结算",1:"赢",0:"输"}[r["won"]],usd(r["net"]),clock(r["start"])])
            else:
                row.extend([f'{r["price"]/1e9:.4f}',r["n"],rate(r["lower"]/1e9) if r["n"]>=minimum else "—",
                            safe(LABEL.get(r["reason"],r["reason"])),safe(r["book"]),r["latency"]])
            rows.append(row)
        html.append(f'<section id="{key}"><h2>{title} <small>最近 40 条</small></h2>' + table(heads,rows,"暂无模拟订单，观察记录不计入收益" if orders else "暂未发现可模拟成交的赛事") + "</section>")
    return "".join(html)

PAGE = """<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>PolyQuant V7 · 策略观察</title>
__ICON__
<style>
:root{color-scheme:dark;--line:#24354a;--text:#e3effd;--sub:#93a9c2;--blue:#76cfff;--green:#50dfbc}
*{box-sizing:border-box}body{margin:0;background:#080e17;color:var(--text);font:14px/1.6 system-ui,"PingFang SC",sans-serif;font-variant-numeric:tabular-nums}
.wrap{width:min(1350px,94%);margin:auto}.meta,.top,.top nav{display:flex;align-items:center;gap:16px;flex-wrap:wrap}
a{color:var(--sub);text-decoration:none}a:hover{color:white}
.top{justify-content:space-between;margin:25px 0 8px}h1,h2{margin:0;letter-spacing:.01em}h1{font-size:25px}h2{font-size:17px;margin-bottom:14px}small,p,label,.meta,footer,.goal,.stats{color:var(--sub);font-size:13px;font-weight:400}small{margin-left:8px}
.meta{margin:0 0 20px;gap:5px 17px}.pair{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:14px}section{min-width:0;background:#0f1a29;border:1px solid var(--line);padding:21px;border-radius:15px;margin:0 0 14px;scroll-margin-top:15px}
.hero{background:linear-gradient(115deg,#103142,#101c2c)}strong{display:block;font-size:35px;line-height:1.3;margin:6px 0}.mint{color:var(--green)}.red,#error{color:#ff987d}.stats{display:flex;flex-wrap:wrap;gap:16px;justify-content:space-between}.stats b,.goal b{display:block;font-size:18px;color:var(--text)}.ribbon{padding:18px 24px}.reason{display:grid;align-items:center;grid-template-columns:minmax(125px,1fr) 1fr 68px;gap:10px;margin:8px 0}.reason b{text-align:right}
progress{width:100%;height:8px;accent-color:var(--green);border:0;border-radius:6px;overflow:hidden}progress::-webkit-progress-bar{background:#1a3247}progress::-webkit-progress-value{background:var(--green)}.reason progress::-webkit-progress-value{background:var(--blue)}.goal{background:#0a1421;border-radius:10px;padding:14px}.goal b{margin-top:4px}
.scroll{overflow:auto;max-height:520px}table{border-collapse:collapse;width:100%;white-space:nowrap}td,th{text-align:right;padding:10px;border-bottom:1px solid var(--line)}tr:hover td{background:#12293a}th{font-weight:500;font-size:12px;color:var(--sub);background:#122234;position:sticky;top:0}td:first-child,th:first-child{text-align:left;color:var(--blue)}td.empty{text-align:center;padding:30px;color:var(--sub)}footer{padding:10px 0 32px}
@media(max-width:800px){.pair{grid-template-columns:1fr;gap:0}.goal{margin-bottom:8px}section{padding:15px}.top nav{gap:11px}.stats b{font-size:16px}h1{font-size:21px}.top{gap:5px}small{display:block;margin-left:0}}
.ladder{background:linear-gradient(105deg,#13283c,#0f1a29);border-color:#305878;padding:16px 21px}
.ladder-head{display:flex;flex-wrap:wrap;gap:10px;align-items:center;justify-content:space-between}.ladder-head h2{margin:0}.ladder-head span,.top a[href="#ladder"]{color:var(--blue)}.ladder-head>b{color:#ffda91;font-size:13px}.ladder p{margin:7px 0 0}.ladder .stats{margin-top:12px}
__NAV_CSS__</style></head><body>__NAV__
<div class="wrap"><div class="top"><h1>V7 策略观察</h1><nav><a href="#ladder">V7.9 关联盘口</a><a href="#inplay">滚球</a><a href="#flow">决策</a><a href="#goals">验收</a><a href="#stress">四本金</a><a href="#ranking">排名</a><a href="#consensus">共识</a><a href="#odds">赔率</a><a href="#supply">供给</a><a href="#breadth">跨市场</a><a href="#lab">研究</a><a href="#depth">容量</a><a href="#arrival">到达</a><a href="#latency">延迟</a><a href="#orders">订单</a><a href="#recent">观察</a><a href="/v7">刷新</a></nav></div>
<div id="error" role="alert"></div><main>__CONTENT__</main><footer>独立纸面账户 · 不合并 V6 资金 · 未结算不计收益 · 无签名、无交易入口</footer></div>
<script>
async function update(){
 const main=document.querySelector("main"), alert=document.getElementById("error");
 try{
   const response=await fetch("/v7/fragment",{cache:"no-store",signal:AbortSignal.timeout(8000)});
   const html=await response.text();
   if(!response.ok && !(response.status===503 && html.startsWith('<section class="red">V7 快照暂不可用') && html.includes('关联盘口研究')))throw Error();
   const pos=Array.from(main.querySelectorAll(".scroll"),el=>[el.scrollLeft,el.scrollTop]);
   main.innerHTML=html;
   main.querySelectorAll(".scroll").forEach((el,i)=>{if(pos[i])el.scrollTo(...pos[i])});
   alert.textContent="";
 }catch(e){alert.textContent="刷新失败 · 以下是上次快照，请检查连接";const badge=main.querySelector(".meta b");if(badge){badge.textContent="状态未知";badge.className="red"}}
 finally{setTimeout(update,10000)}
}setTimeout(update,10000);
</script></body></html>""".replace("__ICON__", ICON_LINK).replace("__NAV_CSS__", NAV_CSS).replace("__NAV__", version_bar(7))


def render(fragment=False):
    try:
        body = content(json.loads(STATUS.read_text()), int(time.time()*1000))
        code = 200
    except (OSError, KeyError, TypeError, ValueError, ArithmeticError, AttributeError):
        body = '<section class="red">V7 快照暂不可用，将自动重试。<a href="/home">返回 V6</a></section>'
        body += ladder_view.render(int(time.time()*1000))
        code = 503
    return (body if fragment else PAGE.replace("__CONTENT__", body)), code
