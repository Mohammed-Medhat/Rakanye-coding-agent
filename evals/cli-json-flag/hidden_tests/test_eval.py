import contextlib, io, json, unittest
from cli import main

class Hidden(unittest.TestCase):
    def test_json_flag(self):
        output = io.StringIO()
        with contextlib.redirect_stdout(output): main(['Ada', '--json'])
        self.assertEqual(json.loads(output.getvalue())['message'], 'Hello, Ada!')
