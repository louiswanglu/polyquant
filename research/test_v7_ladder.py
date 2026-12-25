"""Synthetic counterexamples only. No live data or external network."""
import unittest
from decimal import Decimal as D
import v7_ladder as l
import v7_scan as scan

T = 1800000000000
START = T + 3600000


def line(i, threshold, kind="totals"):
    teams = ["Over", "Under"] if kind == "totals" else ["Alpha", "Beta"]
    return dict(event="game", start=START, kind=kind, line=str(threshold), condition="0x"+str(i)*64,
                tokens=[str(10*i),str(10*i+1)], outcomes=teams, rate="0", description=f"Full game {threshold} incl OT",
                source="league",confirmed=T,league="nba",question=f"Full game {threshold}",group_title="line",
                slug=f"nba-game-{i}",event_slug="nba-game",neg_risk=False)


def permit(row):
    return dict(row,confirmed=T-1000,reviewed=True,rule="full-ot",axis=row["outcomes"][0],
                scope="full_game",period="full",overtime=True,subject="game",first_team=row["outcomes"][0],
                threshold=row["line"],positive=row["tokens"][0],negative=row["tokens"][1])


def book(row, side, ask, size="400", ts=T+100) -> dict:
    return dict(asset_id=row["tokens"][side],market=row["condition"],timestamp=str(ts),min_order_size="5",
                tick_size="0.01",asks=[dict(price=ask,size=size)])


def frame(a,b,p="0.40",q="0.52",size="400"):
    return l.books([a,b],[book(a,0,p,size),book(b,1,q)],T+10,T+200,T+201)


class LadderTests(unittest.TestCase):
    def setUp(self):
        self.a,self.b=line(1,210.5),line(2,215.5)
        self.rules=[permit(self.a),permit(self.b)]

    def test_manual_verification_precedes_pairing(self):
        self.assertFalse(l.pairs([self.a,self.b],[]))
        for key,bad in [("rule","regulation"),("axis","Under"),("threshold","210"),("event","other"),
                        ("confirmed",T+1),("positive","11"),("reviewed",False),("description","new terms")]:
            changed=[dict(self.rules[0],**{key:bad}), self.rules[1]]
            self.assertFalse(l.pairs([self.a,self.b],changed),key)
        self.assertFalse(l.pairs([self.a,self.b],self.rules+[self.rules[0]]))

    def test_orientation_half_point_and_pair_floor(self):
        pair,=l.pairs([self.b,self.a],self.rules)
        self.assertEqual(pair,("10","21"))
        x=l.evaluate(pair,frame(self.a,self.b))
        self.assertEqual(x["net"],D("7"))
        self.assertEqual(x["orphan"],D("52"))
        self.assertEqual(x["reason"],"positive")
        for kind in ("spreads","spread"):
            a,b=line(3,-3.5,kind),line(4,-6.5,kind)
            ra,rb=permit(a),permit(b)
            ra["threshold"],rb["threshold"]="3.5","6.5"
            self.assertEqual(l.pairs([a,b],[ra,rb]),[("30","41")])
        self.a["line"]="210"
        self.assertFalse(l.pairs([self.a,self.b],[permit(self.a),self.rules[1]]))

    def test_top_quote_is_not_execution(self):
        pair=("10","21")
        self.assertEqual(l.evaluate(pair,frame(self.a,self.b,size="399"))["reason"],"partial")
        self.assertEqual(l.evaluate(pair,frame(self.a,self.b,p="0.47"))["reason"],"nonpositive")
        self.a["rate"]="0.05"
        self.assertLess(l.evaluate(pair,frame(self.a,self.b,p="0.47"))["net"],0)

    def test_invalid_or_future_books_are_missing_not_zero(self):
        for change in [dict(timestamp=T-1),dict(timestamp=T+201),dict(market="wrong"),dict(asks=[dict(price="0.55",size="-1")])]:
            b=dict(book(self.a,0,"0.55"),**change)
            self.assertFalse(l.books([self.a],[b],T,T+200,T+200))
        b=book(self.a,0,"0.5")
        self.assertFalse(l.books([self.a],[b,b],T,T+200,T+200))
        self.assertFalse(l.books([self.a],[b],T,T+200,T+1700))
        self.assertFalse(l.books([self.a],[b],T,T+200,START))

    def test_pair_skew_and_fixed_retest_limit(self):
        pair=("10","21")
        b=l.books([self.a,self.b],[book(self.a,0,"0.4"),book(self.b,1,"0.51",ts=T+900)],T,T+950,T+950)
        self.assertEqual(l.evaluate(pair,b)["reason"],"skew")
        x=l.evaluate(pair,frame(self.a,self.b))
        y=l.evaluate(pair,frame(self.a,self.b,p="0.42"),x["caps"])
        self.assertEqual(y["reason"],"partial")
        self.assertEqual(l.evaluate(pair,{})["reason"],"missing")

    def test_budget_requires_full_levels(self):
        b=book(self.a,0,"0.50","2000")
        b["asks"].extend([dict(price="0.51",size="2000"),dict(price="0.52",size="100000")])
        q=l.books([self.a],[b],T,T+200,T+201)["10"]
        self.assertEqual(l.capacity(q,500),"full")
        self.assertEqual(l.capacity(q,1000),"partial")
        self.assertEqual(l.capacity(q,5000),"partial")

    def test_question_scope_and_spread_orientation(self):
        for field,bad in (("question","home team points"),("period","first half"),("subject","home"),("overtime",False)):
            self.assertFalse(l.pairs([dict(self.a,**{field:bad}),self.b],self.rules))
        self.assertFalse(l.pairs([self.a,self.b],[dict(self.rules[0],scope="team"),self.rules[1]]))
        a,b=line(3,-3.5,"spreads"),line(4,-6.5,"spreads")
        def second(r):
            return dict(permit(r),positive=r["tokens"][1],negative=r["tokens"][0],axis="Beta")
        self.assertEqual(l.pairs([a,b],[second(a),second(b)]),[("41","30")])

    def test_coverage_and_asynchronous_false_positive(self):
        a,b=self.a,self.b
        one=l.books([a,b],[book(a,0,"0.4","6000")],T,T+200,T+201)
        s=scan.report([a,b],self.rules,[(T+201,one)])
        self.assertEqual(s["primary"]["right_missing"],1)
        self.assertEqual(s["primary"]["both_full"],0)
        self.assertEqual(s["token_capacity"]["nba"]["500"]["missing"],3)
        def delayed(t):
            return l.books([a,b],[book(a,0,"0.40",ts=t),book(b,1,"0.52",ts=t+400)],t,t+420,t+421)
        s=scan.report([a,b],self.rules,[(T+421,delayed(T)),(T+1921,delayed(T+1500))])
        self.assertEqual(s["repeat_snapshot_events"],1)
        self.assertIsNone(s["atomic_execution"])
        self.assertIsNone(s["paper_profit"])

    def test_retest_must_get_new_book_and_never_widen_limit(self):
        a,b=self.a,self.b
        def later(t,p):
            return l.books([a,b],[book(a,0,p,ts=t),book(b,1,"0.52",ts=t)],t,t+10,t+10)
        s=scan.report([a,b],self.rules,[(T+200,frame(a,b)),(T+1500,later(T+1490,"0.42")),(T+3000,later(T+2990,"0.42"))])
        self.assertEqual(s["comparisons"]["partial"],2)
        self.assertEqual(s["repeat_snapshot_events"],0)
        self.assertFalse(l.books([a],[book(a,0,"0.4")],T+101,T+150,T+200))

    def test_conflicting_metadata_rejected_before_filters(self):
        x=dict(conditionId="0x"+"a"*64,sportsMarketType="totals",gameStartTime="2030-01-01T00:00:00Z",
               active=True,closed=False,acceptingOrders=True,enableOrderBook=True,feesEnabled=False,
               clobTokenIds=["12","13"],outcomes=["Over","Under"],line=10.5)
        ev=dict(slug="nba-x",id="a",active=True,closed=False,markets=[x])
        for alternate in (dict(x,closed=True),dict(x,feesEnabled=True),dict(x,conditionId="0x"+"b"*64)):
            page=dict(ev,markets=[x,alternate])
            self.assertFalse(scan.discover(lambda *_:({"events":[page]},T))[0])
        self.assertFalse(scan.discover(lambda *_:({"events":[ev,dict(ev,slug="nfl-x",markets=[])]},T))[0])
        self.assertEqual(len(scan.discover(lambda *_:({"events":[ev]},T))[0]),1)
        for bad in (dict(ended=1),dict(live="false"),dict(feeSchedule={"rate":.05}),
                    dict(feesEnabled=True,feeSchedule=dict(takerOnly=True,exponent=1,rate=0))):
            with self.assertRaises(ValueError):scan.market(ev,dict(x,**bad),T)

    def test_unapproved_candidates_never_in_official_comparison(self):
        a,b=self.a,self.b
        s=scan.report([a,b],[],[(T+200,frame(a,b))])
        self.assertEqual(s["reviewed_pairs"],0)
        self.assertEqual(s["repeat_snapshot_events"],0)
        self.assertEqual(s["review_candidates"],1)
        self.assertEqual(s["unverified_top_inversions"],1)
        self.assertFalse(s["diagnostics"])

    def test_marginal_cost_and_minimum(self):
        a,b=self.a,self.b
        x=book(a,0,"0.40","40")
        x["asks"].append(dict(price="0.41",size="360"))
        q=l.books([a,b],[x,book(b,1,"0.59")],T,T+200,T+201)
        e=l.evaluate(("10","21"),q)
        self.assertGreater(e["top_edge"],0)
        self.assertLess(e["net"],0)
        x["min_order_size"]="101"
        q=l.books([a,b],[x,book(b,1,"0.59")],T,T+200,T+201)
        self.assertEqual(l.evaluate(("10","21"),q)["reason"],"partial")

    def test_cursor_and_bounded_scan(self):
        events=[dict(id=i+1,markets=[]) for i in range(20)]
        def fetch(cursor,n):
            return {"events":events[:n],"next_cursor":"same"},T
        with self.assertRaises(ValueError):scan.discover(fetch,50)
        self.assertEqual(scan.discover(fetch,10)[1]["page_cap"],1)
        with self.assertRaises(ValueError):scan.discover(fetch,101)

    def test_ambiguity_before_limit_is_not_lost(self):
        a,b,c=self.a,self.b,line(3,215.5)
        rules=[permit(x) for x in (a,b,c)]
        s=scan.report([a,b],rules,[(T+200,frame(a,b))],catalog=[a,b,c])
        self.assertEqual(s["reviewed_pairs"],0)

    def test_late_retest_never_changes_first_frame_denominator(self):
        a,b=self.a,self.b
        def at(t):
            return l.books([a,b],[book(a,0,"0.4",ts=t),book(b,1,"0.52",ts=t)],t,t+10,t+10)
        s=scan.report([a,b],self.rules,[(T,{}),(T+1210,at(T+1200)),(T+2410,at(T+2400))])
        self.assertEqual(s["repeat_snapshot_events"],1)
        self.assertEqual(s["primary"]["first_retested"],0)

    def test_structured_scope_not_dropped(self):
        raw=dict(conditionId="0x"+"1"*64,sportsMarketType="totals",gameStartTime="2030-01-01T00:00:00Z",
                 active=True,closed=False,acceptingOrders=True,enableOrderBook=True,feesEnabled=False,
                 clobTokenIds=["10","11"],outcomes=["Over","Under"],line=210.5,period="half",
                 description="same",resolutionSource="league",question="total",slug="nba-a-total",negRisk=False)
        m=scan.market(dict(slug="nba-a",id="a",active=True,closed=False),raw,T)
        self.assertIsNone(l.verified_axis(m,permit(m)))

    def test_disjoint_frames_and_event_count(self):
        frames=[(T+200,frame(self.a,self.b)),(T+1200,{}),(T+2200,frame(self.a,self.b))]
        s=scan.report([self.a,self.b],self.rules,frames)
        self.assertEqual(s["primary_events"],1)
        self.assertEqual(s["repeat_snapshot_events"],0)
        self.assertEqual(s["comparisons"]["missing"],1)
        self.assertEqual(s["any_leg_capacity"]["nba"]["500"]["partial"],1)
