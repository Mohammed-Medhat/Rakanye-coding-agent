import unittest
from users import validate_username

class Hidden(unittest.TestCase):
    def test_valid(self):
        self.assertEqual(validate_username('User_9'), 'User_9')
    def test_invalid(self):
        for item in ('ab', 'a'*21, 'bad-name', None):
            with self.assertRaises(ValueError): validate_username(item)
