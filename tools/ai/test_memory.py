"""仅使用合成记录，测试不读取运行数据。"""

import json
import tempfile
import unittest
from pathlib import Path

# unittest discover -s tools/ai 将脚本目录加入搜索路径。
import memory  # pyright: ignore[reportMissingImports]


class MemoryTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.folder = self.root / "docs/experiments"
        self.folder.mkdir(parents=True)
        template = Path(__file__).resolve().parents[2] / "docs/ai/templates/experiment.json"
        self.r = json.loads(template.read_text(encoding="utf-8"))
        self.r.update(id="a", owner="team-a", hypothesis="h", falsifier="f", variant="x", ledger="a")
        self.r["baseline"].update(dict.fromkeys(self.r["baseline"], "fixture"))
        self.r["baseline"].update(start_utc="2000-01-01T00:00:00Z", end_utc="2000-01-02T00:00:00Z")

    def errors(self):
        (self.folder / "a.json").write_text(json.dumps(self.r), encoding="utf-8")
        return memory.check(self.root)

    def reviewed(self):
        r = self.r
        r["history"] = ["proposed", "frozen", "running", "measured", "reviewed"]
        r["freeze"] = memory.digest(r)
        r["evidence"] = dict(ref="e1", cutoff_utc=r["baseline"]["end_utc"], freeze=r["freeze"],
                             summary="synthetic", limitations="fixture only")
        r["review"] = dict(reviewer="team-b", evidence_ref="e1", recheck_ref="e2",
                           verdict="inconclusive", rationale="fixture only")
        self.assertEqual([], self.errors())

    def test_schema_and_history(self):
        self.assertEqual([], self.errors())
        for key, value in [("schema", True), ("id", "b"), ("history", ["proposed", "running"]),
                           ("history", ["proposed", "cancelled"]), ("review", {})]:
            with self.subTest(key=key, value=value):
                original = self.r[key]
                self.r[key] = value
                self.assertTrue(self.errors())
                self.r[key] = original
        self.r.update(history=["proposed", "cancelled"], reason="fixture")
        self.assertEqual([], self.errors())

    def test_freeze(self):
        self.r["history"].append("frozen")
        self.assertTrue(self.errors())
        self.r["freeze"] = memory.digest(self.r)
        self.assertEqual([], self.errors())
        self.r["baseline"]["fees"] = "changed"
        self.assertTrue(self.errors())
        self.r["baseline"]["source"] = None
        self.r["freeze"] = memory.digest(self.r)
        self.assertTrue(self.errors())

    def test_evidence_and_review(self):
        self.reviewed()
        for section, field, value in [("evidence", "freeze", "wrong"), ("evidence", "cutoff_utc", "wrong"),
                                      ("review", "reviewer", " TEAM-A "), ("review", "evidence_ref", "e3"),
                                      ("review", "recheck_ref", "e1"), ("review", "verdict", "live")]:
            with self.subTest(field=field):
                obj = self.r[section]
                original = obj[field]
                obj[field] = value
                self.assertTrue(self.errors())
                obj[field] = original
        self.r["evidence"] = None
        self.assertTrue(self.errors())

    def test_comparison_and_isolation(self):
        self.reviewed()
        other = json.loads(json.dumps(self.r))
        other.update(id="b", variant="y", ledger="b")
        other["freeze"] = other["evidence"]["freeze"] = memory.digest(other)
        self.assertTrue(memory.compare(self.r, other))
        other["evidence"]["ref"] = other["review"]["evidence_ref"] = "e3"
        other["review"]["recheck_ref"] = "e4"
        memory.validate(other, "b")
        self.assertEqual([], memory.compare(self.r, other))
        other["baseline"]["version"] = "different"
        self.assertTrue(memory.compare(self.r, other))
        self.r["id"] = "b"
        self.r["freeze"] = self.r["evidence"]["freeze"] = memory.digest(self.r)
        (self.folder / "b.json").write_text(json.dumps(self.r), encoding="utf-8")
        self.assertIn("账本", "".join(memory.check(self.root)))

    def test_search_history_and_limit(self):
        self.r["hypothesis"] = "直连含费成本"
        self.assertEqual(self.errors(), [])
        notes = self.root / "docs/lessons"
        notes.mkdir()
        for i in range(8):
            (notes / f"note{i}.md").write_text("# V7\n直连费用\n" + "x" * 1000, encoding="utf-8")
        records, _ = memory.load(self.root)
        hits = memory.search(self.root, records, ["直连", "费用"])
        self.assertEqual(len(hits), 5)
        self.assertIn("proposed", hits[0])
        self.assertIn("note0.md:2", hits[1])
        self.assertNotIn("xxxxx", str(hits))
        self.assertFalse(memory.search(self.root, records, ["直连", "不存在"]))
        self.assertFalse(memory.search(self.root, records, ["review", "evidence"]))
        self.assertTrue(memory.search(self.root, records, ["v7"]))
        with self.assertRaises(ValueError):
            memory.search(self.root, records, ["  "])

    def test_repeat_design_ignores_owner_not_window(self):
        other = json.loads(json.dumps(self.r))
        other.update(id="b", owner="other", ledger="b")
        records = {"a": self.r, "b": other}
        self.assertEqual(memory.repeats(records, "a"), ["b"])
        other["baseline"]["end_utc"] = "2000-01-03T00:00:00Z"
        self.assertEqual(memory.repeats(records, "a"), [])

    def test_missing_or_bad_json(self):
        self.assertTrue(memory.check(self.root))
        for value in ("{", "[]", '{"schema": 1, "schema": 1}'):
            (self.folder / "a.json").write_text(value, encoding="utf-8")
            self.assertTrue(memory.check(self.root))
