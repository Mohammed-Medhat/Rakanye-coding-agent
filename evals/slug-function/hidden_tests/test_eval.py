import unittest
from text_utils import normalize_slug

class Hidden(unittest.TestCase):
    def test_slug(self):
        self.assertEqual(normalize_slug('  Hello   World  '), 'hello-world')
        self.assertEqual(normalize_slug('A-B'), 'a-b')
