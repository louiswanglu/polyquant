"""One manually published pilot summary. Rendering never runs discovery or opens ledgers."""
from datetime import datetime, timedelta, timezone
from pathlib import Path
import json

PUBLIC = Path(__file__).with_name("ladder_public.json")
DIAG = Path(__file__).with_name("ladder_diagnosis.json")
TIME = Path(__file__).with_name("ladder_time.json")
ENDPOINT = Path(__file__).with_name("ladder_endpoint.json")
WS = Path(__file__).with_name("ladder_ws.json")
PROTOCOL = "ladder-capacity-v1"
DIAG_PROTOCOL = "ladder-diagnostic-v1"
BUDGETS = ("500", "1000", "5000")
STATES = ("full", "partial", "zero", "missing")


def project(report, at_ms):
    """Export only fixed public counters, not contracts, prices, terms or identifiers."""
    if (report["paper_profit"] is not None or report["atomic_execution"] is not None
            or report["window_complete"] is not False):
        raise ValueError("expected a research pilot")
    cap = report["any_leg_capacity"]
    pools = {b: {k: sum(group[b][k] for group in cap.values()) for k in STATES} for b in BUDGETS}
    primary = report["primary"]
    output = dict(protocol=PROTOCOL, at_ms=at_ms, events=report["events"],
                  scanned=report["discovery"]["events"], selected_tokens=report["selected_tokens"],
                  missing_tokens=report["missing_tokens"], capacities=pools,
                  candidates=report["review_candidates"], inversions=report["unverified_top_inversions"],
                  reviewed=report["primary_events"], both_full=primary["both_full"],
                  positive=primary["positive"], retested=primary["first_retested"])
    validate(output, at_ms)
    return output


def validate(d, now):
    if d["protocol"] != PROTOCOL or type(d["at_ms"]) is not int or not 0 < d["at_ms"] <= now:
        raise ValueError("invalid pilot or timestamp")
    for k in ("events", "scanned", "selected_tokens", "candidates", "inversions",
              "reviewed", "both_full", "positive", "retested"):
        if type(d[k]) is not int or d[k] < 0:
            raise ValueError("invalid counter")
    n, tokens = d["events"], d["selected_tokens"]
    if (not d["retested"] <= d["positive"] <= d["both_full"] <= d["reviewed"] <= n <= d["scanned"] <= 100
            or not 2*n <= tokens <= 80 or tokens%2 or bool(n) != bool(tokens)
            or not d["inversions"] <= d["candidates"] <= tokens//2):
        raise ValueError("inconsistent event counts")
    missing = d["missing_tokens"]
    if (not isinstance(missing, list) or len(missing) != (3 if tokens else 0)
            or any(type(i) is not int or not 0 <= i <= tokens for i in missing)):
        raise ValueError("invalid frame coverage")
    for budget in BUDGETS:
        values = [d["capacities"][budget][k] for k in STATES]
        if any(type(v) is not int or v < 0 for v in values) or sum(values) != n:
            raise ValueError("invalid capacity counts")
        if tokens and missing[0]==tokens and d["capacities"][budget]["missing"]!=n:
            raise ValueError("capacity without quotes")
        if tokens and values[0]+values[1]+2*values[2] > tokens-missing[0]:
            raise ValueError("capacity exceeds valid observations")
    if tokens and (2*d["both_full"]>tokens-missing[0] or 2*d["retested"]>tokens-missing[1]
                   or (d["inversions"] and tokens-missing[0]<2)):
        raise ValueError("pair without sufficient quotes")


def _diagnosis(report_at_ms, now):
    try:
        with DIAG.open("rb") as f: data = f.read(2049)
        if len(data) > 2048: raise ValueError("oversized diagnosis")
        d = json.loads(data)
        if (d.get("protocol") != DIAG_PROTOCOL or d.get("trial_at_ms") != report_at_ms
                or type(d.get("tokens")) is not int or not 1 <= d["tokens"] <= 80): raise ValueError("diagnosis identity")
        frames = d["frames"]
        keys = ("frames", "tokens", "before", "valid", "absent_seconds", "trial_at_ms")
        if set(d) != set(keys) | {"protocol", "at_ms"} or type(frames) is not int or not 1 <= frames <= 3 or d["tokens"] != 80:
            raise ValueError("diagnosis shape")
        if any(type(d[k]) is not int or not 0 <= d[k] <= frames*d["tokens"] for k in ("before","valid","absent_seconds")):
            raise ValueError("diagnosis count")
        if d["before"] + d["valid"] != frames*d["tokens"]:
            raise ValueError("diagnosis totals")
        if (type(now) is not int or type(d.get("at_ms")) is not int or not report_at_ms < d["at_ms"] <= now):
            return None
    except (OSError, ValueError, KeyError, TypeError, RecursionError):
        return None
    when = datetime.fromtimestamp(d["at_ms"]/1000, timezone(timedelta(hours=8))).strftime("%m-%d %H:%M:%S")
    return ('<p><b>时间诊断 · ' + when + '（北京）</b>：复测 ' + str(d["tokens"])
            + ' 个结果，' + str(frames) + ' 帧共 ' + str(d["before"]+d["valid"]) + ' 条报价；'
            + str(d["valid"]) + ' 条通过原校验，' + str(d["before"]) + ' 条为“快照时间早于本次请求”，仅 '
            + str(d["absent_seconds"]) + ' 条响应标的本轮未回收重复。时间早于请求不可推定是时钟偏差或流动性不足。门槛未改，容量与收益仍未知。</p>')

def _time_report(trial_at_ms, now):
    try:
        with TIME.open("rb") as f: data=f.read(2049)
        if len(data)>2048: raise ValueError("time report")
        d=json.loads(data)
        # Only exact, explicitly linked aggregate trial data; stale or malformed hides.
        if (d.get("protocol")!="ladder-time-v1" or d.get("trial_at_ms")!=trial_at_ms
                or type(d.get("at_ms")) is not int or not trial_at_ms<d["at_ms"]<=now):
            raise ValueError("invalid time identity")
        if d["valid"]!=4 or d["before"]!=236 or d["frames"]!=3 or d["tokens"]!=80:
            raise ValueError("unexpected time counts")
        if not (0<d["p50"]<d["p90"]<=d["max"] and d["p25"]<=d["p50"]<=d["p75"]<=d["p90"]):
            raise ValueError("invalid lag order")
        for k in ("changed","comparable","unchanged"):
            if type(d[k]) is not int or d[k]<0: raise ValueError("change count")
        if d["changed"]+d["unchanged"]!=d["comparable"] or d["comparable"]!=160:
            raise ValueError("change totals")
    except (OSError, ValueError, KeyError, TypeError, RecursionError):
        return None
    when=datetime.fromtimestamp(d["at_ms"]/1000, timezone(timedelta(hours=8))).strftime("%m-%d %H:%M:%S")
    return ('<p><b>时间差复测 · ' + when + '（北京）</b>：三帧 240 条返回，' + str(d["valid"]) + ' 条通过原校验；' + str(d["before"]) + ' 条为早于请求，中位滞后约 ' + str(round(d["p50"]/1000)) + ' 秒（25%约' + str(round(d["p25"]/1000)) + '秒，90%约' + str(round(d["p90"]/1000)) + '秒）；快照时间戳并不相同，不支持单一共同滞后值，不代表无共同时钟偏差。相邻帧同标的 ' + str(d["comparable"]) + ' 次比较，' + str(d["unchanged"]) + ' 次时间戳未变、' + str(d["changed"]) + ' 次变过；不等于确定更新时间。秒级时钟区间未能排除约1秒偏移，不能据此归因本地钟。不判断容量或收益。</p>')


def _endpoint_report(trial_at_ms, now):
    try:
        with ENDPOINT.open("rb") as f: raw=f.read(2049)
        if len(raw)>2048: raise ValueError("endpoint report")
        d=json.loads(raw)
        if (d.get("protocol")!="ladder-endpoint-v1" or d.get("trial_at_ms")!=trial_at_ms
                or type(d.get("at_ms")) is not int or not trial_at_ms<d["at_ms"]<=now):
            raise ValueError("endpoint identity")
        expected=dict(tokens=20,batch_valid=0,single_valid=0,single_errors=0,
                      same_hash=16,comparable=20)
        for k,v in expected.items():
            if d.get(k)!=v: raise ValueError("unexpected endpoint counts")
        if not d.get("complete") or d.get("batch_status")!={"before_request":20} or d.get("single_status")!={"before_request":20}:
            raise ValueError("unexpected endpoint classifications")
        ds=d.get("delta_stats")
        if (not isinstance(ds,dict) or ds.get("n")!=20 or ds.get("min")!=0
                or ds.get("p50")!=0 or ds.get("p90")!=55510 or ds.get("max")!=104011
                or ds.get("unique_times")!=3 or ds.get("largest_tie")!=16):
            raise ValueError("endpoint deltas")
    except (OSError, ValueError, KeyError, TypeError, RecursionError):
        return None
    when=datetime.fromtimestamp(d["at_ms"]/1000,timezone(timedelta(hours=8))).strftime("%m-%d %H:%M:%S")
    return ('<p><b>单接口对照 · ' + when + '（北京）</b>：本次 20 标的，一次批量 20 条与单接口 20 条均早于请求，未通过原校验；无错误。' + str(d["same_hash"]) + ' 个 hash 字段相同、时间戳同毫秒；4 个 hash 不同（单接口 timestamp 较新），但仍早于该次请求。这些是顺序请求的字段结果，不能判定真实更新时点或端点更新机制，不判断容量或收益。</p>')


def _ws_report(trial_at_ms, now):
    try:
        with WS.open("rb") as f: raw=f.read(2049)
        if len(raw)>2048: raise ValueError("ws report")
        d=json.loads(raw)
        if (d.get("protocol")!="ladder-ws-v1" or d.get("trial_at_ms")!=trial_at_ms
                or type(d.get("at_ms")) is not int or not trial_at_ms<d["at_ms"]<=now):
            raise ValueError("ws identity")
        expected=dict(tokens=20,books=22,initial_books=20,price_change_messages=107,
                      price_change_by_asset=214,unknown_events=3,complete=True,
                      timestamp_changed=214,seq_changed=214,initial_lag_min=422,
                      initial_lag_max=48799,pc_lag_min=129,pc_lag_p50=131,pc_lag_p90=240,pc_lag_max=315)
        for k,v in expected.items():
            if d.get(k)!=v: raise ValueError("unexpected ws counts")
    except (OSError, ValueError, KeyError, TypeError, RecursionError):
        return None
    when=datetime.fromtimestamp(d["at_ms"]/1000,timezone(timedelta(hours=8))).strftime("%m-%d %H:%M:%S")
    return ('<p><b>WS 快照时间观察 · ' + when + '（北京）</b>：单连接 60 秒、固定 20 标的；20 条初始 book 及 2 条重复快照，107 条 price_change 消息按标的展开 214 条观察，后者的 timestamp 与 seq 字段均有变化。初始 book 的收到时刻减时间戳为 0.422～48.799 秒；上述 214 条的该差中位 131 毫秒（129～315）。这些是单次字段观察，仍不能判定 timestamp 的生成语义或真实更新时间，不判断容量或收益。</p>')


def render(now):
    header = ('<section id="ladder" class="ladder"><div class="ladder-head">'
              '<h2><span>V7.9</span> 关联盘口研究</h2>')
    def notice(badge, text):
        return header + f'<b>{badge}</b></div><p>{text}</p></section>'
    try:
        with PUBLIC.open("rb") as f:
            data = f.read(16385)
        if len(data) > 16384:
            raise ValueError("oversized summary")
        d = json.loads(data)
        validate(d, now)
        stamp = datetime.fromtimestamp(d["at_ms"]/1000, timezone(timedelta(hours=8))).strftime("%Y-%m-%d %H:%M:%S")
    except FileNotFoundError:
        return notice("尚未采样 · 等待授权",
                      "下一步：一次性扫描公开体育盘口，检查 $500 / $1,000 / $5,000 深度与同场价格倒挂。只读研究，不计入纸仓。")
    except (OSError, ValueError, KeyError, TypeError, OverflowError, RecursionError):
        return notice("摘要不可用", "文件缺字段、时间异常或口径不一致。未计入账户，请重新核对摘要。")
    status = "历史快照" if now-d["at_ms"]>=86400000 else "仅试采 · 非实时"
    summary = [header, f'<b>{status}</b></div><p>完成于 {stamp}（北京） · 发现 {d["scanned"]} 场，抽查 {d["events"]} 场 / {d["selected_tokens"]} 个结果</p>']
    if not d["events"]:
        summary.append("<p>未选出合格盘口，无法评价容量。</p>")
    elif d["missing_tokens"][0] == d["selected_tokens"]:
        note = "三帧全部缺测" if min(d["missing_tokens"]) == d["selected_tokens"] else "首帧全部缺测"
        summary.append(f'<p class="red">{note}，无法评价首帧容量与价差。后续报价不回填。</p>')
    else:
        if d["missing_tokens"][0]*4 >= d["selected_tokens"]*3:
            summary.append(f'<p class="red">报价覆盖不足：首帧 {d["selected_tokens"]-d["missing_tokens"][0]} / {d["selected_tokens"]} 个结果有效。不判断容量与价差，缺测不是零容量。</p>')
            summary.append(f'<p>已扫描 {d["scanned"]} 场；未核准线索 {d["candidates"]} 对（仅通过目录筛选，不代表可比较）。</p>')
        else:
            cells = []
            for b in BUDGETS:
                row = d["capacities"][b]
                cells.append(f'<div>${int(b):,} 单腿满额<b>{row["full"]} 场</b>部分 {row["partial"]} · 零 {row["zero"]} · 缺测 {row["missing"]}</div>')
            summary.append('<div class="stats">'+"".join(cells)+"</div>")
            summary.append(f'<p>首帧按每场任一侧的最佳容量统计，不是双腿可成交量。三帧缺测标的数：{" / ".join(map(str,d["missing_tokens"]))}。</p>')
            summary.append(f'<p>未核准线索 {d["candidates"]} 对 · 其中表面倒挂 {d["inversions"]} 对。</p>')
            if not d["reviewed"]:
                summary.append("<p>待核对规则 · 尚无核准主对，不判断双腿净差。</p>")
            else:
                summary.append(f'<p>核准主对 {d["reviewed"]} 场 · 首帧双满 {d["both_full"]} 场 · 扣费后正差 {d["positive"]} 场 · 下一帧仍为正 {d["retested"]} 场。</p>')
    if d["selected_tokens"]:
        valid = " / ".join(str(d["selected_tokens"] - x) for x in d["missing_tokens"])
        absent = " / ".join(map(str, d["missing_tokens"]))
        summary.append(f'<p>三帧有效结果数：{valid} · 三帧缺测：{absent}。</p>')
        diag = _diagnosis(d["at_ms"], now)
        if diag:
            summary.append(diag)
        lag = _time_report(d["at_ms"], now)
        if lag:
            summary.append(lag)
        endpoint = _endpoint_report(d["at_ms"], now)
        if endpoint:
            summary.append(endpoint)
        ws = _ws_report(d["at_ms"], now)
        if ws:
            summary.append(ws)
    summary.append("<p>有限样本，不证明两腿能同时成交，不计入收益或验收。</p></section>")
    return "".join(summary)
