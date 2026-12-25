import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

import sports_study as study
import sports_live_paper as paper


class StudyTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        study.init(self.db)

    def test_new_report_only_resets_its_own_time(self):
        for w in ("a", "b"):
            self.db.execute("INSERT INTO queue(wallet,priority,due) VALUES(?,1,0)", (w,))
        def update(w, at):
            summary = dict(leaders=[dict(wallet=w, n=100, lower=0.5, eligible=True)],
                           observed_ms=at, approved={"x":{}}, candidate={"y":{}}, trials=1)
            self.db.execute("UPDATE queue SET summary=? WHERE wallet=?", (json.dumps(summary), w))
        update("a", 90)
        update("b", 90)
        with patch("sports_study.now_ms", side_effect=[100,200,300,400]):
            study.publish(self.db, self.root)
            update("b", 190)
            study.publish(self.db, self.root)
            with patch("books.now_ms", return_value=201):
                info, pools = paper.load_research(self.root)
            self.assertNotIn("explorers", info)
            for pool in pools.values():
                self.assertEqual(pool["a"]["published_ms"], 100)
                self.assertEqual(pool["b"]["published_ms"], 200)
                self.assertEqual(pool["b"]["admitted_ms"], 100)
            self.db.execute("UPDATE queue SET error=1 WHERE wallet='a'")
            self.assertNotIn("a", study.publish(self.db, self.root)["pool"])
            self.db.execute("UPDATE queue SET error=NULL")
            self.assertEqual(study.publish(self.db, self.root)["pool"]["a"]["published_ms"], 400)

    def test_queue_bounds_and_rotation(self):
        for i in range(6):
            self.db.execute("INSERT INTO queue VALUES(?,?,?,?,NULL,NULL,NULL)",
                            (str(i),i,0,1 if i==2 else 0))
        pair = study.select_batch(self.db, 1, 2)
        self.assertEqual([r[1] for r in pair], [0, 1])
        self.db.execute("UPDATE queue SET due=10 WHERE priority != 1")
        self.assertEqual(len(study.select_batch(self.db, 1, 2)), 1)
        self.db.execute("UPDATE queue SET attempts=30")
        self.assertEqual(study.select_batch(self.db, 100, 2), [])

    def test_research_snapshot_age(self):
        stale = dict(updated_ms=10, explorers={"a":{}}, pool={"b":{}})
        (self.root / "research.json").write_text(json.dumps(stale))
        with patch("books.now_ms", return_value=930000):
            info, pools = paper.load_research(self.root)
        self.assertFalse(pools)
        self.assertTrue(info["stale"])
