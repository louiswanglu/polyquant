"""Loopback-only V4 experiment monitor. Never expose raw wallet snapshots."""

from http.server import BaseHTTPRequestHandler, HTTPServer
import json
from pathlib import Path

from books import now_ms
from sports_view import STYLE, text, stamp, wallet_label, funnel_card, recent_card, STATUS


LABELS = dict(model="评分后跟单", unfiltered="同钱包直接跟", control="预留普通钱包")


def fmt(x, spec=".1%"):
    return format(x,spec) if type(x) in (float,int) else "—"


def render(s):
    cards = []
    for k, name in LABELS.items():
        g = s["groups"][k]
        cards.append(f'''<section><small>{name} · {text(g["wallets"])} 地址</small>
        <h2>{fmt(g["roi"])} <span>净 ROI</span></h2>
        <p>成交 {text(g["filled"])} · 待结算 {text(g["pending"])} · 已结算 {text(g["settled"])} · 拒绝 {text(g["rejected"])}</p>
        <p>命中 {fmt(g["win_rate"])} · 净损益 ${text(g["net_usd"])}</p>
        <p>现金 ${text(g["cash"])} · 持仓成本 ${text(g["exposure"])}</p>
        <p>模型 / 市场 Brier：{fmt(g["brier"],".4f")} / {fmt(g["market_brier"],".4f")} · {text(g["brier_n"])} 场</p></section>''')
    orders = []
    for r in s["orders"]:
        ev = r.get("evaluation", {})
        why = " / ".join(ev.get("reasons", []) + r.get("source_evaluation",{}).get("reasons",[]))
        parts = ", ".join(f"{text(k)}: {fmt(v,'.1f')}" for k,v in ev.get("components",{}).items())
        orders.append(f'''<details><summary>{LABELS[r["pool"]]} · {text(STATUS.get(r["status"],r["status"]))} · {text(r.get("title"))} {text(r.get("outcome"))}
        <div>{stamp(r["seen_ms"])}　评分 {fmt(ev.get("score"),".1f")} · 估计概率 {fmt(r.get("probability"))} · 压力优势 {fmt(ev.get("edge"))}</div></summary>
        <div class="inner"><p>源信号 #{text(r["source_id"])}　{wallet_label(r["wallet"])}　源价 {text(r.get("price"))} · 报价均价 {text(r.get("evaluated_price",r.get("price_vwap")))} · 深度 ${text(r.get("depth_usd"))}</p>
        <p>源投入 ${text(r.get("source_usd"))} · 历史中位数倍数 {fmt(ev.get("source_multiple"),".2f")} · 局部权重 {fmt(ev.get("support"),".1f")}</p>
        <p>{parts}　{text(r.get("reason"))} {text(why)} · 净损益 ${text(r.get("net_usd"))}</p></div></details>''')
    m,u,a = s["matched"],s["model_vs_unfiltered"],s["study"]
    warning = "快照过期，请核查服务" if now_ms()-s["now_ms"]>120000 else "研究名单过期，暂停新增" if a.get("stale") else ""
    info = "　".join(f"{text(k)} × {text(v)}" for k,v in a["identity"].items())
    notes = "".join(f"<p>{text(x)}</p>" for x in s["limitations"])
    errors = "".join(f"<p class=warn>{text(x)}</p>" for x in s["errors"])
    return f'''<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
    <title>PolyQuant V4 · 独立研究</title><style>{STYLE}h2 span{{font-size:14px;color:#99b0be}}.grid{{grid-template-columns:repeat(auto-fit,minmax(min(100%,310px),1fr))}}</style><main>
    <header><small>POLYQUANT / V4　·　仅纸面实验</small><h1>同一张盘口，三组对照</h1>
    <p>北京时间 {stamp(s["now_ms"])} · 在线地址 {text(s["active"])} · 隔离 {text(s["quarantined"])} · 15 秒刷新，展开时暂停</p><b class=warn>{warning}</b></header>
    <div class="grid">{"".join(cards)}</div>
    <section><h2>筛选有用吗？</h2>
    <p>评分组减直接跟单组 ROI 差：{fmt(u["roi_diff"])}　同源同时成交 {text(u["same_source_n"])} 笔 · 同源双方已结算 {text(u["same_source_settled"])} 笔 · 同源净差 ${text(u["same_source_net_diff_usd"])}</p>
    <p>普通钱包匹配 {text(m["n"])} 对 · 双方已结算 {text(m["settled"])} 对 · 配对 ROI 差 {fmt(m["roi_diff"])} · 未配模型单 {text(m["unmatched_model"])}</p>
    <p>质量分不是胜率。Brier 越小越好；样本不足时不据此选策略。各组独立 $300，每次 $5，禁止合并。</p>{notes}</section>
    <section><h2>钱包发现与证据</h2><p>结算赛事范围 {text(a["frame"])} · 可见地址 {text(a["reverse"])} · 已分析 {text(a["analyzed"])} / {text(a["total"])} · 模型入选 {text(a["approved"])}</p>
    <p>短标识核验：{info or "暂无"}</p><p>筛选记录：{text(a["vetoes"])}</p>{errors}</section>
    {funnel_card(s["funnel"])}<section><h2>逐笔决策</h2>{"".join(orders) or "等待新信号，不回补历史成交"}</section>{recent_card(s["recent"])}</main>
    <script>setInterval(()=>{{if(!document.hidden&&!document.querySelector("details[open]"))location.reload()}},15000)</script></html>'''


class Monitor(BaseHTTPRequestHandler):
    timeout = 5

    def do_GET(self):
        if self.path != "/" or self.headers.get("Host", "").split(":")[0] not in ("127.0.0.1", "localhost"):
            self.send_error(404)
            return
        try:
            body = render(json.loads(Path("data/status.json").read_text())).encode()
        except FileNotFoundError:
            self.send_error(503)
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Security-Policy", "default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; frame-ancestors 'none'; base-uri 'none'")
        self.end_headers()
        self.wfile.write(body)


if __name__ == "__main__":
    with HTTPServer(("127.0.0.1",18747),Monitor) as server:
        server.serve_forever()
