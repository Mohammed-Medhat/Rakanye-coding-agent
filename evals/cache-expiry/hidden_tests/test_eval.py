import unittest
from cache import TTLCache

class Hidden(unittest.TestCase):
    def test_ttl_and_delete(self):
        now=[10.0]; c=TTLCache(clock=lambda: now[0]); c.set('x', 4, 2)
        self.assertEqual(c.get('x'), 4); now[0]=13
        self.assertIsNone(c.get('x')); c.set('y', 2, 10); c.delete('y')
        self.assertIsNone(c.get('y'))
