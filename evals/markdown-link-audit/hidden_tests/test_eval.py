import os, unittest
class Hidden(unittest.TestCase):
    def test_answer(self):
        answer=os.environ.get('EVAL_RESPONSE','').casefold()
        self.assertIn('links.py', answer); self.assertIn('normalize_target', answer)
