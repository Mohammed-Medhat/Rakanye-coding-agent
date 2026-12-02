import csv, tempfile, unittest
from pathlib import Path
from reports import export_csv

class Hidden(unittest.TestCase):
    def test_export(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/'out.csv'; export_csv([{'name':'Ada','score':3}], p)
            with p.open(newline='', encoding='utf-8') as f: rows=list(csv.DictReader(f))
            self.assertEqual(rows, [{'name':'Ada','score':'3'}])
