import unittest
from settings import load_port

class Hidden(unittest.TestCase):
    def test_port(self):
        self.assertEqual(load_port({}), 8000)
        self.assertEqual(load_port({'APP_PORT':'9000'}), 9000)
        with self.assertRaises(ValueError): load_port({'APP_PORT':'70000'})
