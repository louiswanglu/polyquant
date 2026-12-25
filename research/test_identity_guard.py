import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from concurrent.futures import ThreadPoolExecutor
import identity_guard as guard


class GuardTests(unittest.TestCase):
    def test_guard_only_and_expiry(self):
        with TemporaryDirectory() as tmp, ThreadPoolExecutor(1) as pool:
            root = Path(tmp)
            p = root / "blocked.json"
            p.write_text(json.dumps({"old": 1, "keep": 5000}))
            roster = {"model": {"bad":{}, "keep":{}}, "control": {"good":{}}}
            def reply(wallet, root):
                self.assertNotEqual(wallet, "keep")
                return None, 1000, [{"reason": "verified" if wallet == "good" else "mismatch"}], 1000
            with patch.object(guard, "now_ms", return_value=1000), patch.object(guard, "selection", return_value=({},roster)), patch.object(guard, "fetch", reply):
                guard.refresh(root, pool)
            self.assertEqual(json.loads(p.read_text()), {"keep":5000, "bad":21601000})
            self.assertEqual(list(root.iterdir()), [p])
