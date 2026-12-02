import unittest
from greeting import greeting

class GreetingTests(unittest.TestCase):
    def test_greeting(self):
        self.assertEqual(greeting('Ada'), 'Hi Ada')
