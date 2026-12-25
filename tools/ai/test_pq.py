from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import pq


class Routing(unittest.TestCase):
    def setUp(self):
        self.data = pq.catalog(pq.ROOT)

    def test_visible_docs_links(self):
        pq.check_links(pq.ROOT)
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "README.md").write_text("[AI](docs/ai/README.md.bak)", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "工作台入口"):
                pq.check_links(root)

    def test_every_skill_routes(self):
        pq.validate(pq.ROOT, self.data)
        plan = pq.route(pq.ROOT, self.data, "diagnose")
        self.assertIn("tools/ai/evidence.py", plan["context"])
        self.assertIn("只读", plan["reviewer"])

    def test_context_budget_and_review_parity(self):
        self.assertLessEqual(len(pq.read(pq.ROOT, "AGENTS.md")), 750)
        for name in self.data["commands"]:
            with self.subTest(skill=name):
                full = pq.route(pq.ROOT, self.data, name)
                brief = pq.brief(full)
                self.assertEqual(brief["rules"], full["rules"])
                self.assertEqual(brief["reviewer"], full["reviewer"])
                self.assertEqual(brief["context"], full["context"])
                for path, content in full["instructions"].items():
                    if path != "AGENTS.md":
                        self.assertEqual(brief["instructions"][path], content)
                self.assertIn("--full", brief["instructions"]["AGENTS.md"])
                self.assertLessEqual(len(pq.render(brief)), 2100)

    def test_keep_skill_conditions(self):
        packet = pq.route(pq.ROOT, self.data, "impact")
        packet["skill"] = packet["skill"].replace("按需定位：", "仅对某版本按需定位：")
        self.assertIn("仅对某版本", pq.brief(packet)["skill"])

    def test_no_review_downgrade(self):
        self.data["commands"]["acceptance"]["flow"] = "orientation"
        with self.assertRaisesRegex(ValueError, "独立复核"):
            pq.route(pq.ROOT, self.data, "acceptance")

    def test_reject_self_review(self):
        self.data["workflows"]["review"]["reviewer"] = "risk"
        with self.assertRaisesRegex(ValueError, "独立复核"):
            pq.route(pq.ROOT, self.data, "acceptance")

    def test_missing_safety_rule(self):
        self.data["workflows"]["change"]["rules"].remove("safety")
        with self.assertRaisesRegex(ValueError, "安全规则"):
            pq.route(pq.ROOT, self.data, "impact")

    def test_missing_remote_rule(self):
        self.data["workflows"]["analysis"]["rules"].remove("remote")
        with self.assertRaisesRegex(ValueError, "不一致"):
            pq.route(pq.ROOT, self.data, "diagnose")

    def test_unregistered_or_drifted(self):
        self.data["commands"].pop("wallets")
        with self.assertRaisesRegex(ValueError, "未注册"):
            pq.validate(pq.ROOT, self.data)
        self.data["commands"]["compare"]["context"].append("docs/invalid.md")
        with self.assertRaisesRegex(ValueError, "不一致"):
            pq.route(pq.ROOT, self.data, "compare")
