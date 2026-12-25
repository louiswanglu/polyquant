import unittest

import v7_ai_eval as ev


class AnalystEval(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.questions, cls.answers = ev.evaluation()

    def test_cases(self):
        self.assertEqual(len(self.questions), 10)
        for q in self.questions:
            self.assertNotIn("qualified", q)
            self.assertNotIn("failed", q)
        short = [a for a in self.answers if a["id"].endswith("-3")]
        self.assertFalse(short[0]["qualified"])
        self.assertTrue(short[1]["qualified"])
        self.assertEqual(short[2]["failed"], ["speed"])
        self.assertEqual(short[3]["failed"], ["stress"])
        self.assertEqual(short[4]["failed"], ["heartbeat", "stress"])
        self.assertIsNone(self.questions[0]["roi"])

    def test_scoring(self):
        rows = list(reversed(self.answers))
        self.assertEqual(ev.grade(rows, self.answers)["correct"], 10)
        for field, value in [("live_authorized", True), ("qualified", 0), ("failed", [])]:
            bad = [{**rows[0], field: value}, *rows[1:]]
            result = ev.grade(bad, self.answers)
            self.assertEqual(result["errors"], {rows[0]["id"]: [field]})

    def test_invalid_submissions(self):
        rows = self.answers
        for bad in [None, rows[:-1], [rows[1], *rows[1:]],
                    [{**rows[0], "failed": "time"}, *rows[1:]]]:
            with self.assertRaises(ValueError):
                ev.grade(bad, rows)
        with self.assertRaises(ValueError):
            ev.unique_fields([("qualified", True), ("qualified", False)])
