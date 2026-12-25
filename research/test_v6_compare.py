import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
import sqlite3
from v6_compare import compare


class CompareTests(unittest.TestCase):
    def test_empty_databases_are_reported(self):
        with TemporaryDirectory() as tmp:
            p=Path(tmp)
            for n in ("d.sqlite","v.sqlite","o.sqlite"):
                sqlite3.connect(p/n).execute("CREATE TABLE observations(id INTEGER, source TEXT, channel TEXT, body TEXT)").connection.commit()
            r=compare(p/"d.sqlite",p/"v.sqlite",p/"o.sqlite")
            self.assertEqual(r["direct"]["observations"],0)
            self.assertEqual(r["orders"]["rust"],{})

    def test_direct_link_counts_all_rows_not_first_fifty(self):
        with TemporaryDirectory() as tmp:
            p=Path(tmp)
            for n in ("d.sqlite","v.sqlite","o.sqlite"):
                db=sqlite3.connect(p/n); db.execute("CREATE TABLE observations(id INTEGER, source TEXT, channel TEXT, body TEXT)"); db.commit()
            import json
            d=sqlite3.connect(p/"d.sqlite"); v=sqlite3.connect(p/"v.sqlite")
            for i in range(60):
                body={"tx":"t%d"%i,"wallet":"w","token":"tok%d"%i,"side":"BUY"}
                d.execute("INSERT INTO observations VALUES(?, 'chain','rows',?)",(i,json.dumps(body)))
                if i>=50: v.execute("INSERT INTO observations VALUES(?, 'chain','rows',?)",(i,json.dumps(body)))
            d.commit(); v.commit(); d.close(); v.close()
            r=compare(p/"d.sqlite",p/"v.sqlite",p/"o.sqlite")
            self.assertEqual(r["direct"]["observations"],60)
            self.assertEqual(r["direct"]["linked"],10)
