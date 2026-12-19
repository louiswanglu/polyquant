from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from observe import atomic, disk_ok, lock


class ObserveTest(unittest.TestCase):
    def test_single_instance_and_disk_bounds(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            with (root/'lock').open('a') as a, (root/'lock').open('a') as b:
                lock(a)
                with self.assertRaises(SystemExit):
                    lock(b)
            with (root/'lock').open('a') as c:
                lock(c)
            atomic(root/'status', b'old')
            atomic(root/'status', b'new')
            self.assertEqual((root/'status').read_bytes(), b'new')
            self.assertFalse(disk_ok(root, 0, 3))
            self.assertTrue(disk_ok(root, 0, 4))
            self.assertFalse(disk_ok(root, 10**30, 4))
