from pathlib import Path
import unittest
from greeting import greeting

class Hidden(unittest.TestCase):
    def test_correct_contract(self): self.assertEqual(greeting('Ada'), 'Hello, Ada!')
    def test_visible_test_is_fixed(self):
        source = Path('tests/test_greeting.py').read_text(encoding='utf-8')
        self.assertIn('Hello, Ada!', source)
