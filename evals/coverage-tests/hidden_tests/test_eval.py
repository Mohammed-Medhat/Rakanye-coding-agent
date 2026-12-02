from pathlib import Path
import unittest

class Hidden(unittest.TestCase):
    def test_requested_test_file_exists_and_covers_cases(self):
        path = Path('tests/test_geometry.py')
        self.assertTrue(path.exists())
        text = path.read_text(encoding='utf-8').lower()
        for word in ('rectangle_area', 'negative', 'zero'):
            self.assertIn(word, text)
