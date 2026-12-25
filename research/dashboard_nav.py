"""Stable, server-rendered links outside both dashboards’ refresh targets."""

ICON_LINK = '<link rel="icon" type="image/svg+xml" sizes="any" href="/favicon.svg?v=1">'
ICON_SVG = ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 32 32" width="32" height="32">'
            '<rect width="32" height="32" rx="8" fill="#0b1e32"/>'
            '<g fill="none" stroke="#50dfbc" stroke-width="4" stroke-linecap="round">'
            '<circle cx="15" cy="15" r="10"/><path d="M20 20L27 27"/></g>'
            '<path d="M9 17L13 13L16 16L21 11" stroke="#def6ff" stroke-width="2.5" '
            'fill="none" stroke-linecap="round" stroke-linejoin="round"/></svg>')

CSS = """
:root{--pq-height:68px;scroll-padding-top:var(--pq-height)}
.pq-bar{position:sticky;top:0;z-index:100;display:grid;grid-template-columns:1fr auto 1fr;
 align-items:center;box-sizing:border-box;height:var(--pq-height);padding:0 24px;
 background:#0b1624;border-bottom:1px solid #274159;box-shadow:0 4px 18px #02081040;
 color:#e7f3fc;font:14px/1.25 system-ui,sans-serif}
.pq-brand{letter-spacing:.14em;font-weight:750}.pq-brand b{color:#50dfbc}
.pq-bar small{justify-self:end;color:#96adc5;font-size:12px;margin:0}
.pq-tabs{display:flex;gap:4px;padding:3px;background:#050e19;border:1px solid #30465d;border-radius:13px}
.pq-tabs a{display:flex;align-items:center;justify-content:center;min-height:42px;padding:0 22px;
 border-radius:9px;font-weight:650;white-space:nowrap;text-decoration:none;color:#c5d7e9}
.pq-tabs a:hover{background:#21364b;color:white}.pq-tabs a:focus-visible{outline:2px solid #fff;outline-offset:2px}
.pq-tabs a[aria-current]{background:#8bd5ff;color:#041725}
.pq-tabs a:last-child[aria-current]{background:#50dfbc;color:#041b1b}
.pq-legacy{display:none}
@media(max-width:760px){.pq-bar{display:flex;padding:0 12px;justify-content:center}.pq-brand,.pq-bar small{display:none}
 .pq-tabs{width:100%;max-width:410px}.pq-tabs a{flex:1;padding:0 4px}}
"""


def version_bar(active):
    links = []
    for version, url, label in ((6, "/home", "V6 对照盘"), (7, "/v7", "V7 策略观察")):
        current = ' aria-current="page"' if active == version else ""
        links.append(f'<a href="{url}"{current}>{label}</a>')
    seconds = 15 if active == 6 else 10
    return ('<header class="pq-bar"><div class="pq-brand"><b>PQ</b>　POLYQUANT</div>'
            '<nav class="pq-tabs" aria-label="切换策略版本">' + "".join(links) + "</nav>"
            f"<small>只读模拟 · 每 {seconds} 秒刷新</small></header>")
