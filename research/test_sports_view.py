import unittest

from sports_view import render


class ViewTests(unittest.TestCase):
    def setUp(self):
        self.group = dict(name="strict", wallet_count=1, net="-4.99", exposure="5",
                          cash="290", counts={"lost": 1}, orders=[])
        self.state: dict = dict(now_ms=120001, enrolled_ms=0, errors=[], groups=[self.group],
                          wallets=[dict(wallet="abc", last_ok_ms=0, gaps=2, polls=4, trades=2)])

    def test_time_and_groups(self):
        self.state["groups"].append(dict(self.group, name="shadow"))
        page = render(self.state)
        for part in ("非实盘", "正式研究组", "历史粗筛观察组", "1970-01-01 08:02:00.001",
                     "心跳过期</td>", "暂无订单记录", "-4.99", "亏损 1", "暂无错误记录"):
            self.assertIn(part, page)
        self.state["wallets"][0]["last_ok_ms"] = 1
        self.assertIn("正常</td>", render(self.state))

    def test_timeline_missing_fields_and_reason(self):
        self.group["orders"] = [dict(status="pending"), dict(status="rejected", title=None,
                                reason="price_chase", ts_ms=10, seen_ms=243, request_ms=642)]
        page = render(self.state)
        for part in ("-233 ms", "+399 ms", "超出追价上限", "price_chase", "暂无时间记录"):
            self.assertIn(part, page)

    def test_funnel_states(self):
        self.assertNotIn("信号漏斗", render(self.state))
        f: dict = dict(new_trades=0, buys=0, attempts=0, rejected=0, filled=0, baseline=400,
                 prior_activity=0, late=0, sell_only=0)
        self.state.update(funnel=f, recent=[])
        page = render(self.state)
        self.assertIn("尚未观察到新增源成交", page)
        self.assertIn("历史基线 400", page)
        self.assertIn("暂无源成交记录", page)
        f.update(new_trades=1, sell_only=1)
        self.assertIn("未收到新增买入", render(self.state))
        f.update(buys=1, prior_activity=1)
        self.assertIn("尚未产生订单尝试", render(self.state))
        f.update(attempts=1, rejected=1, reason_counts={"price_chase": 1})
        self.assertIn("订单尝试均被拒绝", render(self.state))
        self.assertIn("超出追价上限 1", render(self.state))
        f.update(attempts=2, filled=1)
        self.assertNotIn("尚无模拟成交", render(self.state))

    def test_research_and_sources(self):
        wallet = "0x" + "a" * 40
        self.state["wallets"][0]["wallet"] = wallet
        self.state["groups"].append(dict(self.group, name="confidence"))
        self.state["recent"] = [dict(wallet=wallet, title="A < B", ts_ms=20, seen_ms=42,
                                     price="0.52", side="BUY", decision="prior_activity")]
        self.state["research"] = dict(total=12, analyzed=3, errors=1, eligible=0, updated_ms=50,
            leaders=[dict(wallet=wallet, segment="soccer:totals", n=40, win_rate=0.65,
                          lower="0.475", edge=-0.012, reasons=["low_sample"]), dict(edge=None)])
        page = render(self.state)
        self.assertNotIn(wallet, page)
        for part in ("0xaaaaaa…aaaa", "A &lt; B", "已有活动", "高置信度验证组", "3 / 12", "65.0%",
                     "47.5%", "-1.2%", "low_sample", "回填不计入模拟收益", "统计下界不保证"):
            self.assertIn(part, page)

    def test_source_and_research_escape(self):
        unsafe = "<img src=x>"
        self.state.update(recent=[dict(title=unsafe, decision=unsafe, raw="PRIVATE")],
                          funnel=dict(reason_counts={unsafe: 2}),
                          research=dict(leaders=[dict(segment=unsafe, reasons=[unsafe], edge=unsafe)]))
        page = render(self.state)
        self.assertNotIn(unsafe, page)
        self.assertNotIn("PRIVATE", page)
        self.assertEqual(page.count("&lt;img src=x&gt;"), 5)

    def test_candidate_and_forward_metrics(self):
        self.state["groups"].append(dict(self.group, name="candidate",
            orders=[dict(status="pending", source_multiple=2.25)]))
        self.state["research"] = dict(candidate_count=4, cache_hits=19, error_types={"bad page": 2})
        self.state["probes"] = dict(rejected=8, resolved=5, wins=4, hypothetical_n=3,
                                    hypothetical_net="-1.001", markouts=20, missing=2)
        self.state["performance"] = [dict(wallet="w", pool="candidate", segment="cs2:map",
            n=40, days=15, win_rate=0.8, roi=1.2, net="5.5", reviewable=True, paused=False),
            dict(pool="strict", win_rate=0, roi=-0.05, net="-0.45", paused=True, reasons=["day_stop"])]
        page = render(self.state)
        for part in ("分层前向候选组", "分层候选 4", "缓存命中 19", "bad page 2", "盘口观测",
                     "-1.001 USD", "反事实估算，不计入模拟收益", "2.25×", "前向表现榜",
                     "80.0%", "120.0%", "-5.0%", "0.0%", "可复核", "已暂停", "日亏损暂停"):
            self.assertIn(part, page)

    def test_no_samples_or_unknown_outcome(self):
        self.assertNotIn("前向表现榜", render(self.state))
        self.state.update(probes=dict(hypothetical_n=0, hypothetical_net="0"), performance=[])
        page = render(self.state)
        self.assertIn("暂无可估算收益", page)
        self.assertIn("暂无前向样本", page)
        self.state.update(probes=dict(hypothetical_n=1, hypothetical_net="0.00"),
                          performance=[dict(roi=None, win_rate=None, net=None)])
        self.assertIn("假设净盈亏：0.00 USD", render(self.state))
        self.assertIn("<td>—</td><td>—</td><td>—</td>", render(self.state))

    def test_v3_paused_precedence_and_escape(self):
        unsafe = "<svg onload=alert(1)>"
        self.state["research"] = dict(error_types={unsafe: 1})
        self.state["performance"] = [dict(wallet="0x" + "3"*40, segment=unsafe, pool=unsafe,
            reasons=[unsafe], paused=True, reviewable=True, roi=unsafe, net=unsafe)]
        self.state["probes"] = dict(hypothetical_n=1, hypothetical_net=unsafe)
        self.group["orders"] = [dict(status="pending", source_multiple=unsafe)]
        page = render(self.state)
        self.assertIn("已暂停", page)
        self.assertNotIn('>可复核</span>', page)
        self.assertNotIn("0x" + "3"*40, page)
        self.assertNotIn(unsafe, page)
        self.assertIn("&lt;svg onload=alert(1)&gt;", page)


    def test_escaped_text_only(self):
        unsafe = '</summary><script>alert("x")</script><img src=x>'
        self.state["errors"] = [unsafe]
        self.state["wallets"][0]["wallet"] = unsafe
        self.group["orders"] = [dict(status=unsafe, title=unsafe, reason=unsafe, wallet=unsafe)]
        page = render(self.state)
        self.assertNotIn(unsafe, page)
        self.assertNotIn("<img", page)
        self.assertEqual(page.count("<script>"), 1)
        self.assertGreaterEqual(page.count("&lt;script&gt;"), 6)
        self.assertIn("default-src 'none'", page)
        self.assertNotIn("https://", page)
        self.assertEqual(page, render(self.state))
