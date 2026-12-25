import json
import sqlite3
import unittest
import v7_acceptance as a

U = a.UNIT
NOW = 1800000000000
START = NOW-90*a.DAY
CAP = 100000*U


class Acceptance(unittest.TestCase):
    def setUp(self):
        db = self.db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        db.executescript("""CREATE TABLE lab_epoch(id,at); CREATE TABLE account(capital,enrolled);
          CREATE TABLE lab_pulses(slot INTEGER PRIMARY KEY);
          CREATE TABLE samples(at,resolved,cost,shares,won,audit,reason);""")
        db.execute("INSERT INTO lab_epoch VALUES(1,?)", [START])
        db.execute("INSERT INTO account VALUES(?,?)", (CAP,START))
        db.executemany("INSERT INTO lab_pulses VALUES(?)",((i,) for i in range(START//a.SLOT,NOW//a.SLOT)))

    def enter(self,at,won=1,lag=100,cost=400):
        body = dict(fill=dict(cost_u=cost*U,shares_u=500*U),budget_u=500*U,lower_u=900000000,seen_ms=lag)
        self.db.execute("INSERT INTO samples VALUES(?,?,?,?,?,?,?)",
                        (at-1,at,cost*U,500*U,won,json.dumps(body),"paper"))

    def target(self):
        return a.stage(self.db,NOW,START,CAP,*a.STAGES[0])

    def test_rate_profit_and_full_duration_required(self):
        for m in range(3):
            for j in range(200):
                self.enter(START+m*a.MONTH+100000*(j+1))
        s=self.target()
        self.assertTrue(s["qualified"])
        self.assertEqual(s["realized_usd"],60000)
        self.db.execute("DELETE FROM lab_pulses WHERE slot%5=0")
        self.assertEqual(self.target()["failed"],["heartbeat"])

    def test_time_boundaries_slow_gains_and_losses(self):
        self.enter(START)
        self.enter(NOW)
        self.enter(NOW-a.MONTH,lag=300)
        self.enter(NOW-3,won=0,lag=None)
        self.enter(NOW-2,lag=299)
        s=self.target()
        self.assertEqual((s["settled"],s["realized_usd"],s["slow_profit"]),(3,-200,100))
        self.assertIn("speed",s["failed"])
        self.assertAlmostEqual(s["drawdown"],400/100100)

    def test_frozen_evidence_and_price(self):
        self.enter(NOW-1,cost=480)
        with self.assertRaises(ValueError):self.target()

    def test_stale_and_false_pass_rejected(self):
        s=dict(asof_ms=NOW,paper_only=True,engine=dict(heartbeat_ms=NOW),capital_usd=100000,enrolled_ms=START,
               targets=[a.stage(self.db,NOW,START,CAP,*args) for args in a.STAGES])
        self.assertTrue(a.audit(self.db,s,NOW)["ledger_matches"])
        with self.assertRaises(ValueError):a.audit(self.db,s,NOW+20001)
        s["targets"][0]["qualified"]=True
        with self.assertRaises(ValueError):a.audit(self.db,s,NOW)

