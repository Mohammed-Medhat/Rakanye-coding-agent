import unittest
from client import retry_request

class Hidden(unittest.TestCase):
    def test_retry_success_and_exhaustion(self):
        calls=[0]
        def op():
            calls[0]+=1
            if calls[0]<3: raise TimeoutError('temporary')
            return 'ok'
        self.assertEqual(retry_request(op, attempts=3, sleep=lambda _:None), 'ok')
        self.assertEqual(calls[0], 3)
        with self.assertRaises(TimeoutError): retry_request(lambda: (_ for _ in ()).throw(TimeoutError()), attempts=2, sleep=lambda _:None)
