from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from tools.testing import run_python_tests


class TestOutputTests(unittest.TestCase):
    def test_test_output_keeps_failure_and_last_configured_lines(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            output = (
                "FAIL: test_broken\nTraceback detail\n"
                + "".join(f"tail-{number}\n" for number in range(100))
            )
            result = subprocess.CompletedProcess(
                ["python", "-m", "unittest"],
                1,
                output,
                "",
            )
            with patch("tools.testing._run_local", return_value=result):
                rendered = run_python_tests(root)

        self.assertIn("FAIL: test_broken", rendered)
        self.assertIn("Traceback detail", rendered)
        self.assertIn("tail-99", rendered)
        self.assertNotIn("tail-0\n", rendered)
        self.assertLessEqual(len(rendered.splitlines()), 43)


if __name__ == "__main__":
    unittest.main()
