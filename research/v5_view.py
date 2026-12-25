"""Read-only latency dashboard, loopback only, separate from the paper ledgers."""

from http.server import BaseHTTPRequestHandler, HTTPServer
import json
from pathlib import Path

from books import now_ms
from sports_view import text, stamp, STYLE


def duration(ms):
    return f"{ms/1000:.3f} s" if type(ms) in (int,float) else "—"


def distribution(label, values):
    cells = "".join(f"<td>{duration(values.get(k))}</td>" for k in ("p50","p95","p99","max"))
    return f'<tr><td>{text(label)}</td><td>{text(values.get("n"))}</td>{cells}</tr>'


def render(s):
    polls, quotes, pairs = s["polls"],s["books"],s["pairs"]
    states=polls["states"]
    ref=s["reference"]
    old=ref.get("v4",{})
    hist=ref.get("historical",{})
    orders, source=old.get("orders",{}),old.get("source",{})
    stale=orders.get("stale",{})
    archive=hist.get("chain",{})
    chain=s.get("chain_progress",{})
    warn=[]
    if now_ms()-s["now"]>30000:
        warn.append("监控快照超过 30 秒，请检查服务")
    if not s["wallets"] or s["active"]!=s["wallets"]:
        warn.append("钱包名单或近期接收不完整")
    if not chain or now_ms()-chain.get("stamp",0)>60000 or chain.get("remaining",0)>32:
        warn.append("独立链上水位尚未就绪或正在追赶")
    if now_ms()-ref.get("checked_ms",0)>180000:
        warn.append("历史对照尚未就绪或已过期")
    if not quotes["active"]:
        warn.append("无有效赛前盘口目标")
    metrics = [("钱包心跳", f'{s["active"]} / {s["wallets"]}'),("链上高度",s.get("height")),
               ("双源精确配对",pairs["matched"]),("链上先到",pairs.get("chain_first",0)),
               ("钱包先到",pairs.get("wallet_first",0)),("待追区块",chain.get("remaining"))]
    cards="".join(f"<div>{name}<strong>{text(value)}</strong></div>" for name,value in metrics)
    timings=[("钱包请求往返",polls["request"]),("响应缓存 Age",polls["cache"]),
             ("额外追页耗时",polls["recovery"]),("钱包新增记录年龄",s["sources"]["wallet"]["delay"]),
             ("链上增量记录年龄",s["sources"]["chain"]["delay"]),("两路最早可见",pairs["earliest"]),
             ("钱包减链上 · 正值链上先",pairs["wallet_minus_chain"])]
    latency="".join(distribution(k,v) for k,v in timings)
    recent=[]
    channels=dict(rows="连续新记录",prior="回补或超时",unmapped="未映射",clock="时钟冲突",late="晚到",timeout="源成交超时")
    for x in s["recent"]:
        origin="钱包" if x["source"]=="wallet" else "链上"
        recent.append(f'''<tr><td>{stamp(x["seen"])}</td><td>{origin}</td><td>{text(channels.get(x["channel"]))}</td>
          <td>{duration(x["age"])}</td><td>{text(x["side"])} · {text(x["price"])}</td>
          <td>{"命中" if x["warm"] else "—"}</td><td>{text(x["title"])}</td></tr>''')
    errors="".join(f"<p>{stamp(t)}　{text(k)}　{text(v)}</p>" for t,k,v in s["errors"])
    live=ref.get("live",{})
    return f'''<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
    <meta http-equiv="refresh" content="15"><title>V5 · 执行质量</title><style>{STYLE}h2{{font-size:19px}}.metrics strong{{font-size:21px}}.scroll{{max-height:390px}}td:first-child{{color:#91e3d0}}</style><main>
    <header><small>POLYQUANT / V5　·　前向观测　/　不下单</small><h1>信号与盘口时效</h1>
    <p>北京时间 {stamp(s["now"])}　·　开始 {stamp(s["enrolled"])}　·　每 15 秒刷新</p>
    <p class="warn">{"　".join(warn)}</p></header><section><div class="metrics">{cards}</div>
    <p>钱包侧单独可见 {pairs.get("wallet_only",0)}　链上单独可见 {pairs.get("chain_only",0)}　多义 {pairs.get("ambiguous",0)}　不一致 {pairs.get("mismatch",0)}</p>
    <p>仅统计 V5 本机实际接收。限最近 5,000 行；链上含未映射资产。最早看到不等于能成交。</p></section>
    <section><h2>延迟分布</h2><div class="scroll"><table><tr><th>环节</th><th>样本</th><th>P50</th><th>P95</th><th>P99</th><th>最大</th></tr>{latency}</table></div>
    <p>源成交时刻精度为秒。请求往返不含上游等待；Age 来自 HTTP 响应头，并非成交延迟。新增年龄包含超时和回补；前向配对排除旧页和钱包追页记录。</p></section>
    <div class="grid"><section><h2>钱包连续性</h2><p>最近 {polls["count"]} 次成功轮询　旧页 {states.get("stale_page",0)}　找回锚点 {states.get("recovered",0)}　断档 {states.get("gap",0)}　回补 {polls["backfill"]} 条</p>
    <p>过期页不会降低水位；最多追两页。回补记录不产生交易。</p></section>
    <section><h2>赛前盘口预热</h2><p>目标资产 {quotes["active"]}　采样 {quotes["sampled"]}　接收时新鲜 {quotes["fresh"]}　过期 {quotes["stale"]}　异常 {quotes["errors"]}</p>
    <p>信号时有效命中：钱包 {s["sources"]["wallet"]["warm"]} · 链上 {s["sources"]["chain"]["warm"]}。最近 2,048 个盘口，5 秒时效。限量轮询，不是持续推送。</p></section></div>
    <section><h2>V4 历史复盘 · 不计入 V5</h2>
    <p>订单尝试 {text(orders.get("attempts"))}　收到时已超时 {text(stale.get("at_seen"))}　接收后超时 {text(stale.get("after_seen"))}　市场类型未知 {text(orders.get("targets",{}).get("unknown"))}</p>
    <p>断档页 {text(source.get("gap_pages"))}　重复页 {text(source.get("repeated_gap_pages"))}　可见批次时刻倒退 {text(source.get("head_regressions"))}。断档次数不是漏单数。</p>
    <p>V4 增量与旧链上归档配对 {text(archive.get("matched"))} / {text(hist.get("sample_n"))} · 归档先到 {text(archive.get("source_first"))} · V4 减归档中位差 {duration(archive.get("median_v5_minus_source_ms"))}</p>
    <p>全市场归档匹配 {text(hist.get("api",{}).get("matched"))}。上游归档水位年龄：全市场 {duration(hist.get("api",{}).get("lag_ms"))} · 旧链上 {duration(archive.get("lag_ms"))}。旧服务会到期，水位仅供诊断。</p>
    <p>V5 钱包对两套旧归档共同命中 {text(live.get("both_matched"))} / {text(live.get("sample_n"))} · 核对 {stamp(ref.get("checked_ms"))}</p></section>
    <section><h2>最近观测</h2><div class="scroll"><table><tr><th>本机时刻</th><th>来源</th><th>分类</th><th>年龄</th><th>方向 / 价</th><th>预热</th><th>市场</th></tr>
    {"".join(recent) or "<tr><td colspan=7>暂无新增成交，历史基线不计入。</td></tr>"}</table></div></section>
    <section><h2>近期异常</h2>{errors or "<p>暂无记录</p>"}</section></main></html>'''


class View(BaseHTTPRequestHandler):
    timeout = 5

    def do_GET(self):
        if self.path != "/" or self.headers.get("Host", "").split(":")[0] not in ("127.0.0.1", "localhost"):
            self.send_error(404)
            return
        try:
            body=render(json.loads(Path("data/status.json").read_text())).encode()
        except FileNotFoundError:
            self.send_error(503)
            return
        self.send_response(200)
        self.send_header("Content-Type","text/html; charset=utf-8")
        self.send_header("Content-Length",str(len(body)))
        self.send_header("Cache-Control","no-store")
        self.send_header("Content-Security-Policy", "default-src 'none'; style-src 'unsafe-inline'; frame-ancestors 'none'; base-uri 'none'")
        self.end_headers()
        self.wfile.write(body)


if __name__=="__main__":
    with HTTPServer(("127.0.0.1",18748),View) as server:
        server.serve_forever()
