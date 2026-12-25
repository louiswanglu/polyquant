"""Synthetic report fixtures. No deployed snapshots, feeds or services."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import ladder_view as card
import v7_scan as scan
import v7_view as view
from test_v7_ladder import T, line, frame, permit


class ResearchCard(unittest.TestCase):
    def setUp(self):
        tmp=TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path=Path(tmp.name)/"ladder_public.json"
        ctx=patch.object(card,"PUBLIC",self.path)
        ctx.start()
        self.addCleanup(ctx.stop)
        self.a,self.b=line(1,210.5),line(2,215.5)

    def sample(self,reviewed=False):
        pair=[self.a,self.b]
        frames=[(T+200,frame(*pair)),(T+1400,{}),(T+2400,{})]
        result=scan.report(pair,[permit(m) for m in pair] if reviewed else [],frames)
        result.update(selected_tokens=4,discovery={"events":1,"page_cap":1})
        return card.project(result,T+2400)

    def render(self,report,now=T+3000):
        self.path.write_text(json.dumps(report))
        return card.render(now)

    def test_visible_even_if_no_report(self):
        html=card.render(T)
        self.assertIn("尚未采样",html)
        self.assertNotIn("0 场",html)
        self.assertIn('href="#ladder"',view.PAGE)
        self.assertFalse(self.path.exists())

    def test_unreviewed_is_not_zero_or_profit(self):
        summary=self.sample()
        self.assertNotIn("review_only",summary)
        self.assertNotIn("diagnostics",summary)
        html=self.render(summary)
        self.assertIn("待核对规则",html)
        self.assertIn("未核准线索",html)
        self.assertIn("仅试采",html)
        self.assertNotIn(self.a["condition"],html)

    def test_missing_leg_and_stale_snapshot(self):
        summary=self.sample(True)
        html=self.render(summary,T+90000000)
        self.assertIn("历史快照",html)
        self.assertIn("首帧双满",html)
        self.assertIn("不计入",html)
        self.assertNotIn("$7.00",html)

    def test_invalid_summary_fails_closed(self):
        for changes in ({"protocol":"foreign"},{"at_ms":T+99999},{"events":-1},{"both_full":99},{"selected_tokens":True}):
            self.assertIn("摘要不可用",self.render(dict(self.sample(),**changes)))
        self.path.write_text("{")
        self.assertIn("摘要不可用",card.render(T))

    def test_missing_frames_cannot_claim_positive_results(self):
        x=self.sample(True)
        self.assertIn("摘要不可用",self.render(dict(x,missing_tokens=[4,4,4])))
        self.assertIn("摘要不可用",self.render(dict(x,retested=1)))
        result=scan.report([self.a,self.b],[],[(T+200,{}),(T+1400,{}),(T+2400,{})])
        result.update(selected_tokens=4,discovery={"events":1})
        html=self.render(card.project(result,T+2400))
        self.assertIn("三帧全部缺测",html)
        self.assertNotIn("单腿满额",html)

    def test_low_coverage_cannot_be_shown_as_zero_capacity(self):
        x=self.sample()
        x.update(missing_tokens=[3,2,3],reviewed=0,both_full=0,positive=0,retested=0,inversions=0)
        html=self.render(x)
        self.assertIn("报价覆盖不足",html)
        self.assertIn("三帧有效结果数：1 / 2 / 1",html)
        self.assertIn("不判断容量与价差",html)
        self.assertNotIn("单腿满额",html)
        self.assertNotIn("表面倒挂",html)
        zero=self.sample()
        zero.update(events=0,selected_tokens=0,missing_tokens=[],candidates=0,inversions=0,reviewed=0,both_full=0,positive=0,retested=0,capacities={b:{s:0 for s in ("full","partial","zero","missing")} for b in ("500","1000","5000")})
        self.assertIn("未选出合格盘口",self.render(zero))
        bad=self.sample()
        bad["capacities"]["500"]["full"]=2
        self.assertIn("摘要不可用",self.render(bad))

    def test_diagnostic_is_only_attached_to_the_matching_report(self):
        import contextlib
        with TemporaryDirectory() as tmp:
            path=Path(tmp)/"diagnostic.json"; data=dict(protocol="ladder-diagnostic-v1",trial_at_ms=T+2400,at_ms=T+2600,frames=3,tokens=80,before=238,valid=2,absent_seconds=0)
            with patch.object(card,"DIAG",path):
                path.write_text(json.dumps(data))
                html=self.render(self.sample())
                self.assertIn("时间诊断",html)
                self.assertIn("238 条为“快照时间早于本次请求”",html)
                self.assertIn("门槛未改，容量与收益仍未知",html)
                self.assertNotIn("时钟已偏差",html)
                self.assertNotIn("流动性不足已经确认",html)
                self.assertNotIn(self.a["condition"],html)
                for bad in (dict(data,absent_seconds=241),dict(data,tokens=79),dict(data,at_ms=T+99999),dict(data,protocol="x"),dict(data,trial_at_ms=T+2399)):
                    path.write_text(json.dumps(bad))
                    self.assertNotIn("时间诊断",self.render(self.sample()))
                path.unlink()
                self.assertNotIn("时间诊断",self.render(self.sample()))

    def test_time_report_only_shown_with_matching_sanitized_values(self):
        with TemporaryDirectory() as tmp:
            path=Path(tmp)/"time.json"
            row=dict(protocol="ladder-time-v1",trial_at_ms=T+2400,at_ms=T+2500,frames=3,tokens=80,before=236,valid=4,p25=6678,p50=69444,p75=93645,p90=304350,max=336893,comparable=160,unchanged=146,changed=14)
            with patch.object(card,"TIME",path):
                self.assertIsNone(card._time_report(T+2400,T+3000))
                path.write_text(json.dumps(row))
                html=self.render(self.sample())
                self.assertIn("三帧 240 条返回",html)
                self.assertIn("中位滞后约 69 秒",html)
                self.assertIn("不等于确定更新时间",html)
                self.assertIn("不判断容量或收益",html)
                self.assertNotIn("无法解释",html)
                for key,value in [("valid",235),("p50",0),("p90",100),("comparable",159),("changed",161),("trial_at_ms",T+2399),("at_ms",T+9999),("frames",2)]:
                    path.write_text(json.dumps(dict(row,**{key:value})))
                    self.assertIsNone(card._time_report(T+2400,T+3000),key)
                path.write_text(json.dumps(dict(row,extra="x")))
                self.assertIsNotNone(card._time_report(T+2400,T+3000))
                path.write_text("{")
                self.assertIsNone(card._time_report(T+2400,T+3000))

    def test_endpoint_report_only_with_matching_aggregates(self):
        with TemporaryDirectory() as tmp:
            path=Path(tmp)/"endpoint.json"
            row=dict(protocol="ladder-endpoint-v1",trial_at_ms=T+2400,at_ms=T+2500,tokens=20,
                     batch_valid=0,single_valid=0,single_errors=0,same_hash=16,comparable=20,
                     complete=True,batch_status={"before_request":20},single_status={"before_request":20},
                     delta_stats=dict(n=20,min=0,p50=0,p90=55510,max=104011,unique_times=3,largest_tie=16))
            with patch.object(card,"ENDPOINT",path):
                self.assertIsNone(card._endpoint_report(T+2400,T+3000))
                path.write_text(json.dumps(row))
                html=self.render(self.sample())
                self.assertIn("单接口对照",html)
                self.assertIn("本次 20 标的",html)
                self.assertIn("16 个 hash 字段相同",html)
                self.assertNotIn("asset_id",html)
                for key,value in [("same_hash",15),("tokens",19),("batch_valid",1),("single_valid",1),("complete",False),("at_ms",T+9999),("trial_at_ms",T+2399),("single_errors",1),("single_status",{"before_request":19}),("batch_status",{"before_request":19})]:
                    path.write_text(json.dumps(dict(row,**{key:value})))
                    self.assertIsNone(card._endpoint_report(T+2400,T+3000),key)
                path.write_text("{")
                self.assertIsNone(card._endpoint_report(T+2400,T+3000))

    def test_ws_report_only_with_matching_aggregates(self):
        with TemporaryDirectory() as tmp:
            path=Path(tmp)/"ws.json"
            row=dict(protocol="ladder-ws-v1",trial_at_ms=T+2400,at_ms=T+2500,tokens=20,books=22,
                     initial_books=20,price_change_messages=107,price_change_by_asset=214,unknown_events=3,
                     complete=True,timestamp_changed=214,seq_changed=214,initial_lag_min=422,
                     initial_lag_max=48799,pc_lag_min=129,pc_lag_p50=131,pc_lag_p90=240,pc_lag_max=315)
            with patch.object(card,"WS",path):
                self.assertIsNone(card._ws_report(T+2400,T+3000))
                path.write_text(json.dumps(row))
                html=self.render(self.sample())
                self.assertIn("WS 快照时间观察",html)
                self.assertIn("固定 20 标的",html)
                self.assertIn("不能判定 timestamp 的生成语义",html)
                self.assertIn("不判断容量或收益",html)
                for key,value in [("books",21),("initial_books",19),("timestamp_changed",213),("unknown_events",2),("complete",False),("at_ms",T+9999),("trial_at_ms",T+2399),("initial_lag_max",48798),("pc_lag_p50",132)]:
                    path.write_text(json.dumps(dict(row,**{key:value})))
                    self.assertIsNone(card._ws_report(T+2400,T+3000),key)
                path.write_text("{")
                self.assertIsNone(card._ws_report(T+2400,T+3000))

    def test_account_unavailable_keeps_card_and_refresh(self):
        with patch.object(view,"STATUS",self.path.with_name("missing-account")):
            html,code=view.render()
            self.assertEqual(code,503)
            self.assertIn("V7.9",html)
            self.assertEqual(html.count('id="ladder"'),1)
