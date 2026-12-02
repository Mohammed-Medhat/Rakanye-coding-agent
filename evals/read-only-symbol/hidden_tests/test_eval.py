import os
import unittest

class Hidden(unittest.TestCase):
    def test_answer_names_file_and_symbol(self):
        answer = os.environ.get('EVAL_RESPONSE', '').casefold()
        self.assertIn('config.py', answer)
        self.assertIn('parse_config', answer)
