import unittest

from calculator import add, calculate_from_inputs


class CalculatorTests(unittest.TestCase):
    def test_add(self) -> None:
        self.assertEqual(add(2, 3), 5)

    def test_calculate_from_inputs(self) -> None:
        self.assertEqual(calculate_from_inputs("2", "3"), 5)


if __name__ == "__main__":
    unittest.main()
