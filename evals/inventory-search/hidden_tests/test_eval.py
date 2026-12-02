import unittest
from service import search_products

class Hidden(unittest.TestCase):
    def test_search(self):
        self.assertEqual([x['name'] for x in search_products('APPLE')], ['Red Apple', 'Green Apple'])
        self.assertEqual(search_products('missing'), [])
