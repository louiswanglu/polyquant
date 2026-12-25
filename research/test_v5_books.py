import json
import sqlite3
import unittest
from unittest.mock import patch

import v5_books as b


C = "0x" + "b"*64
E = "0x" + "c"*64


def market(c=C, tokens=("1","2"), **changes):
    m = dict(conditionId=c, events=[dict(id=7)], clobTokenIds=list(tokens), outcomes=["A","B"],
             tags=[dict(slug="soccer")], sportsMarketType="moneyline", active=True, closed=False,
             gameStartTime="1970-01-01 01:00:00+00:00", acceptingOrders=True, feesEnabled=True,
             feeSchedule=dict(takerOnly=True,rate=0.05,exponent=1))
    return dict(m,**changes)


def book(token,c,now=10000,age=50):
    return dict(condition=c,token=token,request_ms=now,received_ms=now+100,
                payload=dict(market=c,asset_id=token,timestamp=str(now+100-age),
                             bids=[dict(price="0.4",size="10")],
                             asks=[dict(price=p,size="10") for p in ("0.53","0.50","0.52")]))


class BookTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        b.init(self.db)
        self.fetch = self.mock("markets.fetch")
        self.quote = self.mock("books.fetch")
        self.mock("time.sleep")
        self.mock("books.now_ms").return_value = 20100
        self.fetch.return_value = ([market()],9000)
        self.quote.side_effect = book

    def mock(self, name):
        p = patch("v5_books."+name)
        self.addCleanup(p.stop)
        return p.start()

    def test_point_in_time_and_fee_depth(self):
        result = b.refresh(self.db,[C,C,"invalid"],9000)
        self.fetch.assert_called_once_with([C],False)
        self.assertEqual(result["active"],2)
        self.assertEqual(b.sample(self.db,10000)["fresh"],2)
        self.assertIsNone(b.lookup(self.db,C,"1",10099))
        q = b.lookup(self.db,C,"1",10100)
        self.assertEqual(q["fee_rate"],"0.05")
        self.assertEqual(q["depth_usd"],"10.20")
        self.assertEqual(q["best_ask"],"0.50")
        self.assertTrue(q["diagnostic_only"])
        self.assertIsNotNone(b.lookup(self.db,C,"1",15050))
        self.assertIsNone(b.lookup(self.db,C,"1",15051))
        self.assertIsNone(b.lookup(self.db,E,"1",10100))
        self.assertEqual(b.summary(self.db,10099)["sampled"],0)
        json.dumps(b.summary(self.db,10100))

    def test_revoke_and_causal_query(self):
        b.refresh(self.db,[C],9000)
        b.sample(self.db,10000)
        self.fetch.return_value = ([],11000)
        b.refresh(self.db,[C],10900)
        self.assertIsNone(b.lookup(self.db,C,"1",11000))
        self.assertIsNotNone(b.lookup(self.db,C,"1",10999))
        self.assertEqual(b.sample(self.db,11001)["sampled"],0)

    def test_reject_ambiguous_and_live(self):
        self.fetch.return_value = ([market(),market(E,("2","3"))],9000)
        self.assertEqual(b.refresh(self.db,[C,E],9000)["active"],0)
        self.fetch.return_value = ([market(),market()],9000)
        self.assertEqual(b.refresh(self.db,[C],9000)["errors"],1)
        for m in (market(live=True),market(events=[dict(id=7,live=True)]),market(active=False),
                  market(gameStartTime="1970-01-01 01:00:00"),market(acceptingOrders=False)):
            self.fetch.return_value = ([m],9000)
            self.assertEqual(b.refresh(self.db,[C],9000)["active"],0)

    def test_round_robin_errors_and_staleness(self):
        self.fetch.return_value = ([market(),market(E,("3","4"))],9000)
        b.refresh(self.db,[E,C],9000)
        def get(t,c):
            self.assertFalse(self.db.in_transaction)
            if t == "3":
                return book("wrong",c)
            if t == "4":
                raise TimeoutError()
            return book(t,c,20000,5001)
        self.quote.side_effect = get
        self.assertEqual(b.sample(self.db,10000)["errors"],2)
        self.assertEqual(b.sample(self.db,20000)["stale"],2)
        self.assertIsNone(b.lookup(self.db,C,"1",20200))
        report = b.summary(self.db,20300)
        self.assertEqual((report["sampled"],report["errors"],report["stale"]),(4,2,2))
        self.assertEqual(report["quote_error_types"], {"identity":1,"TimeoutError":1})
        self.assertEqual(b.summary(self.db,190000)["active"],0)

    def test_limits_and_no_future_exchange(self):
        self.fetch.return_value = ([],9000)
        conditions = ["0x" + f"{i:064x}" for i in range(60)]
        self.assertEqual(b.refresh(self.db,conditions,9000)["requested"],40)
        self.assertEqual([len(x.args[0]) for x in self.fetch.call_args_list],[15,15,10])
        self.fetch.return_value = ([market()],9000)
        b.refresh(self.db,[C],9000)
        self.quote.side_effect = lambda t,c:book(t,c,20000,-1)
        with patch("v5_books.MAX_QUOTES",1):
            self.assertEqual(b.sample(self.db,20000)["errors"],2)
            self.assertEqual(b.summary(self.db,20100)["sampled"],1)
