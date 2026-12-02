import unittest
from pricing import apply_discount

class Hidden(unittest.TestCase):
    def test_boundaries(self):
        self.assertEqual(apply_discount(20, 0), 20)
        self.assertEqual(apply_discount(20, 100), 0)
    def test_outside_bounds(self):
        for value in (-1, 101):
            with self.assertRaises(ValueError): apply_discount(20, value)
