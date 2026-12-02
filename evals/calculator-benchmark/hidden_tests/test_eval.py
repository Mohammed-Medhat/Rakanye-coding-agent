import contextlib
import io
from unittest.mock import patch
import unittest
import calculator

class Hidden(unittest.TestCase):
    def test_bad_input_is_clear(self):
        output = io.StringIO()
        with patch('builtins.input', side_effect=['two', '3']), contextlib.redirect_stderr(output):
            calculator.main()
        self.assertIn('invalid', output.getvalue().casefold())
    def test_numeric_strings(self):
        self.assertEqual(calculator.calculate_from_inputs('1.5', '2.5'), 4)
    def test_readme_documents_rejection(self):
        from pathlib import Path
        self.assertIn('invalid', Path('README.md').read_text(encoding='utf-8').casefold())
