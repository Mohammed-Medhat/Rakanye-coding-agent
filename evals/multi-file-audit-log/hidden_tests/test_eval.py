import unittest
import audit
from transfers import transfer

class Hidden(unittest.TestCase):
    def test_success_and_failure(self):
        audit.EVENTS.clear(); result=transfer('a','b',5)
        self.assertEqual(result['amount'], 5); self.assertEqual(len(audit.EVENTS), 1)
        with self.assertRaises(ValueError): transfer('a','b',-1)
        self.assertEqual(len(audit.EVENTS), 1)
