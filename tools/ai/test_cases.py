"""评测工具回归：题面隔离、证据漂移、评分和拒收。"""

from importlib import import_module
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

# unittest discover -s tools/ai 将工具目录作为导入根。
cases = import_module("cases")


class CasesTest(unittest.TestCase):
    def setUp(self):
        self.questions, self.key = cases.load(cases.ROOT)
        self.rows = [dict(id=k, selected=list(v["answer"])) for k, v in self.key.items()]

    def test_blind(self):
        self.assertEqual(cases.check(cases.ROOT), [])
        for q in self.questions:
            self.assertEqual(set(q), {"id", "prompt", "options", "source"})
        self.questions[0]["answer"] = "A"
        with self.assertRaises(ValueError):
            cases.validate(cases.ROOT, self.questions, self.key)

    def test_missing_anchor(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            bank = root / "evals"
            bank.mkdir(parents=True)
            q = self.questions[0]
            q["source"] = "AGENTS.md#missing"
            (root / "AGENTS.md").write_text("other", encoding="utf-8")
            for file, obj in [("questions.json", [q]), ("key.json", {q["id"]: self.key[q["id"]]})]:
                (bank / file).write_text(json.dumps(obj), encoding="utf-8")
            self.assertTrue(cases.check(root))

    def test_key_is_not_public_source(self):
        self.questions[0]["source"] = "evals/key.json#answer"
        with self.assertRaises(ValueError):
            cases.validate(cases.ROOT, self.questions, self.key)

    def test_score(self):
        self.rows.reverse()
        row = self.rows[0]
        row["selected"].reverse()
        self.assertEqual(cases.grade(self.rows, self.key)["correct"], len(self.rows))
        row["selected"] = [c for c in "ABCD" if c not in row["selected"]]
        self.assertEqual(cases.grade(self.rows, self.key), dict(
            total=len(self.rows), correct=len(self.rows)-1, errors=[row["id"]]))

    def test_invalid(self):
        first, *rest = self.rows
        bad: list[object] = [dict(first, selected=s) for s in ([], ["A", "A"], [True], ["E"], "A")]
        bad.extend([rest[0], dict(first, id="?"), dict(first, extra=1), None])
        for rows in [rest, {}, *[[row, *rest] for row in bad]]:
            with self.assertRaises(ValueError):
                cases.grade(rows, self.key)
        with self.assertRaises(ValueError):
            cases.parse('{"id":"a","id":"b"}')
