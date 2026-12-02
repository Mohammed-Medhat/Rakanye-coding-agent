import tempfile, unittest
from pathlib import Path
from api import search

class Hidden(unittest.TestCase):
    def test_filter_sort_and_match(self):
        with tempfile.TemporaryDirectory() as d:
            r=Path(d); (r/'b.txt').write_text('needle'); (r/'a.txt').write_text('NEEDLE'); (r/'x.py').write_text('needle')
            self.assertEqual(search(r, 'needle'), ['a.txt','b.txt'])
