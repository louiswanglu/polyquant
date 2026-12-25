import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
import v7_view as view


class Dashboard(unittest.TestCase):
    def setUp(self):
        self.s = dict(paper_only=True, engine=dict(heartbeat_ms=1000, version="v7", wallets=2, direct=1, v5=2),
                      enrolled_ms=900, decisions_all={}, skips_all={}, largest_settled_cohort=0, min_cohort=100,
                      capital_usd=100000, all_net=0, pending_count=0, unresolved=0, recent=[], orders=[],
                      eligible_capacity_30d_before_risk_usd=500, required_30d_turnover_at_assumed_3pct_net_roi={"10000":10000/.03},
                      last_30d_or_less=dict(portfolio=dict(realized_usd=0, pending_usd=0, turnover_usd=0,settled_cost_usd=0,
                                            wins=0, settled=0, win_rate=None, settled_roi=None), events=0,
                                            source_ms=None,seen_to_decision_ms=None,compute_us=None,physical_only_not_trades={}))

    def test_supply_deduplicates_without_using_winners(self):
        end = 1800000000000
        history = {"observed_ms":end, "samples":[{"ts_ms":end-1,"price":"0.71","event":"e"},
            {"ts_ms":end,"price":"0.71","event":"future"}]}
        member = {"segments":{"cs2:series":history}}
        roster = {"updated_ms":end,"model":{"a":member,"b":member},"analyzed":100}
        body = view.supply(roster,end,100000)
        for token in ("<b>1</b>",">667<",">666<",">6,667<"):
            self.assertIn(token,body)
        with self.assertRaises(ValueError):
            view.supply(roster,end+900001,100000)

    def test_new_evidence_no_source_no_score(self):
        self.s["odds"]=dict(total=5,matched=0,settled=0,min_n=100,brier_gain=None,reasons={"missing":5})
        self.s["consensus"]=dict(raw_multi=3,collapsed=1,insufficient=2,adjusted_multi=0,pairs=[])
        self.s["ranking"]={"rows":[dict(wallet="<w>",segment="cs2:series",history=.09,trimmed=.01,score=None,settled=0,observations=0,win_rate=None,lower=None,full_500=None,marks=0,clv_cents=None)]}
        html=view.evidence_panel(self.s)
        for text in ("未接入外部报价","待验证","&lt;w&gt;","去相关共识<b>0"):
            self.assertIn(text,html)
        self.assertNotIn("<w>",html)

    def test_capital_rows_separate(self):
        row=dict(capital_usd=100000,orders=1,observed=1,partial=0,turnover_usd=500,pending_usd=0,cash_usd=100105,settled=1,realized_usd=105,roi=.21,win_rate=1,drawdown=0,risk_skips=0,edge_skips=0,depth_skips=0)
        self.s["stress"]={"since_ms":1000,"queued":0,"rows":[dict(row,mode="capacity"),dict(row,mode="strict",settled=0)]}
        html=view.capital_panel(self.s)
        self.assertEqual(html.count("$105.00"),1)
        self.assertIn("不计入验收",html)

    def test_live_diagnostics_do_not_enter_portfolio(self):
        self.assertEqual(view.inplay_panel(self.s),"")
        self.s["sports_feed"]=dict(connected=True,messages=11,unstamped=4,unusable=7)
        self.s["inplay"]=dict(games=1,quotes=0,cost=None,settled=0,settled_cost=None,net=None,
            reasons={"no_timestamp":1},recent=[dict(at=1,event="<game>",segment="nba:totals",score="1-2",period="Q1",clock="09:00",strict=False)])
        page=view.content(self.s,2000)
        self.assertIn("假设净额<b>—",page)
        self.assertIn("&lt;game&gt;",page)
        self.assertIn("仅接收时间",page)
        self.assertIn("$100,000.00",page)
        self.assertIn("独立账本",page)

    def test_empty_and_stale(self):
        html = view.content(self.s, 1200)
        for label in ["引擎在线", "0 / 100", "订单胜率<b>—", "暂无模拟订单", "$333,333.33", "0.15% 容量覆盖"]:
            self.assertIn(label, html)
        self.assertIn("心跳异常",view.content(self.s,23000))

    def test_observation_not_profit(self):
        w = self.s["last_30d_or_less"]
        w["events"] = 1
        w["physical_only_not_trades"]["1000"] = dict(full=0,partial_or_full=1,turnover_usd=120,settled_net_usd=48)
        self.s["recent"] = [dict(at=950,event="<script>",segment="sport",wallet="w",price=750000000,n=4,
                                  lower=0, reason="cold_start",book="ws",latency=60)]
        html = view.content(self.s,1500)
        self.assertIn("&lt;script&gt;",html)
        self.assertIn("$48.00",html)
        self.assertIn("$0.00</strong>",html)
        self.assertIn("暂无模拟订单",html)

    def test_pending_and_settled(self):
        self.s["all_net"] = -20
        self.s["last_30d_or_less"]["portfolio"]["pending_usd"] = 200
        self.s["orders"] = [dict(at=900,event="match",segment="sport",wallet="w",cost=200,won=None,net=None,start=1000)]
        html = view.content(self.s,2000)
        self.assertIn("$99,780.00",html)
        self.assertIn("<td>待结算</td><td>—</td>",html)

    def test_lab_shows_missing_data_and_never_counts_shadow_as_profit(self):
        mark = dict(due=2, observed=1, missed=1, coverage=.5, ask_delta_cents=.15,
                    mid_delta_cents=-.3, bid_delta_cents=-.75, fill_bid_delta_cents=None)
        self.s["targets"] = [dict(goal=10000, qualified=False, completed=0, periods=3, coverage=.002,
             settled=0, minimum=500, rate=None, required_rate=.75, roi=None, drawdown=None, p95=None, passed_periods=0)]
        self.s["research"] = dict(shadow=dict(since=900,markets={"nba:totals":3},counts={"quoted":1},
            quotes=[dict(segment="nba:totals",origin="remapped",n=1,settled=1,cost=400,settled_cost=400,net=103)]),
            intent=dict(txs=8,repeat=1,anchors=5,crossed_5=0,small=2,multi_wallet=0),
            model=dict(n=10,min_n=100,brier=None,market_brier=None,brier_gain=None,ece=None,high_win_rate=None,high_n=0),
            marks={k:mark for k in ("5s","60s","pre60s")})
        html=view.content(self.s,1100)
        for item in ("$0.00</strong>","$103.00","尚未通过","nba:totals","-0.300","补映射","10 / 100"):
            self.assertIn(item,html)

    def test_missing_corrupt_and_nonpaper(self):
        with TemporaryDirectory() as tmp, patch.object(view,"STATUS",Path(tmp)/"snapshot"):
            self.assertEqual(view.render()[1],503)
            for value in ("{", '{"paper_only":false}'):
                view.STATUS.write_text(value)
                self.assertEqual(view.render(True)[1],503)
            view.STATUS.write_text(json.dumps(self.s))
            html = view.render()[0]
            self.assertIn('href="/home"',html)
            self.assertIn('href="/v7" aria-current="page"',html)
            self.assertLess(html.index("</header>"),html.index("<main>"))
            self.assertNotIn("pq-tabs",view.render(True)[0])
            self.assertNotIn("<script>",view.render(True)[0])
