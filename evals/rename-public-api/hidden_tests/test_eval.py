import unittest
import billing, invoice

class Hidden(unittest.TestCase):
    def test_new_and_old_names(self):
        self.assertEqual(billing.calculate_total([2, 3]), 5)
        self.assertEqual(billing.old_total([2, 3]), 5)
        self.assertEqual(invoice.invoice_total([2, 3]), 5)
