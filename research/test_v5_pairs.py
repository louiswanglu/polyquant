import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest

from v5_pairs import compare


def trade(tx="abc", **kw):
    return dict(dict(tx=tx,wallet="w",token="17",side="BUY",price="0.3",size="5",ts_ms=1000,seen_ms=3000), **kw)


class PairTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name)
        self.api = sqlite3.connect(self.path/"trades.sqlite")
        self.chain = sqlite3.connect(self.path/"polygon.sqlite")
        self.addCleanup(self.api.close)
        self.addCleanup(self.chain.close)
        self.api.executescript("""CREATE TABLE trades(tx TEXT,wallet TEXT,token TEXT,side TEXT,
            price TEXT,size TEXT,ts INTEGER,first_seen_ms INTEGER,UNIQUE(tx,wallet,token,side,price,size,ts));
            CREATE INDEX by_time ON trades(ts);""")
        self.chain.executescript("""CREATE TABLE matches(tx TEXT,idx INTEGER,wallet TEXT,token TEXT,side TEXT,
            price TEXT,size TEXT,ts INTEGER,block_hash TEXT,height INTEGER,seen_ms INTEGER,PRIMARY KEY(tx,idx));
            CREATE TABLE verified_blocks(height INTEGER PRIMARY KEY,hash TEXT,seen_ms INTEGER);
            CREATE INDEX matches_height ON matches(height);
            INSERT INTO verified_blocks VALUES(1,'h',2500);""")

    def archive(self, tx="abc", seen=4000, size="5", ts=1):
        self.api.execute("INSERT INTO trades VALUES(?,'W','17','BUY','0.30000000001',?,?,?)",
                         (tx,size,ts,seen))
        self.api.commit()

    def log(self, tx="abc", idx=1, seen=1500, block="h", height=1):
        self.chain.execute("INSERT INTO matches VALUES(?,?,'w','17','BUY','0.30','5.00',1,?,?,?)",
                           (tx,idx,block,height,seen))
        self.chain.commit()

    def test_verified_seen_first_and_dedupe(self):
        self.archive()
        self.log()
        result = compare([trade(), trade("ABC",seen_ms=3500), trade("later",seen_ms=9000)],self.path,5000)
        json.dumps(result, allow_nan=False)
        self.assertEqual((result["sample_n"],result["duplicates"],result["future"]),(1,1,1))
        self.assertEqual(result["chain"]["source_first"],1)
        self.assertEqual(result["chain"]["median_source_age_ms"],1500)
        self.assertEqual(result["chain"]["median_v5_minus_source_ms"],500)
        self.assertEqual(result["api"]["v5_first"],1)
        self.assertEqual(result["api"]["median_v5_minus_source_ms"],-1000)
        self.assertEqual(result["both_matched"],1)
        self.assertEqual(result["median_api_minus_chain_ms"],1500)
        self.assertFalse(result["chain"]["stale"])
        self.assertTrue(compare([],self.path,121001)["api"]["stale"])

    def test_conflict_missing_clock_and_ambiguous(self):
        self.archive(size="9")
        self.archive("early",seen=950)
        self.archive("many")
        self.archive("many",size="4")
        self.archive("wrongts",ts=2)
        self.log()
        self.log(idx=2)
        self.log("wrongts",block="mismatch")
        self.log("early",seen=9000)
        result = compare([trade(),trade("early"),trade("many"),trade("wrongts"),
                          trade("dup"),trade("dup",size="6"),trade("bad",price="NaN")],self.path,5000)
        self.assertEqual((result["sample_n"],result["invalid"],result["ambiguous"]),(5,1,1))
        self.assertEqual((result["chain"]["ambiguous"],result["chain"]["missing"]),(1,3))
        api = result["api"]
        self.assertEqual((api["mismatch"],api["clock_conflict"],api["ambiguous"]),(2,1,1))
        self.assertIsNone(api["median_v5_minus_source_ms"])

    def test_no_future_observations(self):
        self.archive(seen=5001)
        self.chain.execute("INSERT INTO verified_blocks VALUES(2,'h2',5001)")
        self.log(block="h2",height=2)
        result = compare([trade()],self.path,5000)
        for name in ("api","chain"):
            self.assertEqual(result[name]["missing"],1)
            self.assertIsNone(result[name]["latest_ts_ms"])
        self.assertEqual(compare([trade()],self.path,5001)["both_matched"],1)

    def test_cap_and_read_only_failure(self):
        self.archive("504")
        self.archive("0")
        result = compare([trade(str(i),seen_ms=3000+i) for i in range(505)],self.path,5000)
        self.assertEqual((result["sample_n"],result["api"]["matched"]),(500,1))
        self.chain.execute("DROP INDEX matches_height")
        self.assertFalse(compare([],self.path,5000)["chain"]["available"])
        with TemporaryDirectory() as new:
            absent = compare([trade()],new,5000)
            self.assertFalse(absent["api"]["available"])
            self.assertFalse(absent["chain"]["available"])
            self.assertFalse(list(Path(new).iterdir()))
