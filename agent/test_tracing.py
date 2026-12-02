import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import tempfile
import unittest

from agent.tracing import append_trace


class TraceTests(unittest.TestCase):
    def test_concurrent_events_remain_valid_jsonl(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)

            def write_event(index: int) -> None:
                append_trace(
                    "concurrent",
                    root,
                    {"event": "tool_call", "index": index},
                )

            with ThreadPoolExecutor(max_workers=8) as pool:
                list(pool.map(write_event, range(100)))

            records = [
                json.loads(line)
                for line in (
                    root / ".agent" / "traces" / "concurrent.jsonl"
                ).read_text(encoding="utf-8").splitlines()
            ]

        self.assertEqual(len(records), 100)
        self.assertEqual({record["index"] for record in records}, set(range(100)))


if __name__ == "__main__":
    unittest.main()
