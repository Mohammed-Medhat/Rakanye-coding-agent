import unittest
from calculator import add, calculate_from_inputs

class CalculatorTests(unittest.TestCase):
    def test_add(self): self.assertEqual(add(2, 3), 5)
    def test_inputs(self): self.assertEqual(calculate_from_inputs('2', '3'), 5)
