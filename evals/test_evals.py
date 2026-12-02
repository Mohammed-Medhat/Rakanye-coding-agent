from __future__ import annotations

import json
from pathlib import Path
import tempfile
import unittest

from evals.run_evals import _read_trace


ROOT = Path(__file__).resolve().parent


class EvalCatalogTests(unittest.TestCase):
    def test_catalog_has_required_split_and_difficulty_counts(self) -> None:
        catalog = json.loads((ROOT / "catalog.json").read_text(encoding="utf-8"))
        self.assertEqual(len(catalog), 20)
        self.assertEqual(
            sum(case["difficulty"] == "easy" for case in catalog),
            8,
        )
        self.assertEqual(
            sum(case["difficulty"] == "medium" for case in catalog),
            8,
        )
        self.assertEqual(
            sum(case["difficulty"] == "hard" for case in catalog),
            4,
        )
        self.assertEqual(sum(case["split"] == "dev" for case in catalog), 14)
        self.assertEqual(sum(case["split"] == "held-out" for case in catalog), 6)

    def test_hidden_tests_are_separate_from_model_visible_repos(self) -> None:
        catalog = json.loads((ROOT / "catalog.json").read_text(encoding="utf-8"))
        for case in catalog:
            folder = ROOT / case["id"]
            self.assertTrue((folder / "task.txt").is_file())
            self.assertTrue((folder / "repo").is_dir())
            self.assertTrue((folder / "hidden_tests" / "test_eval.py").is_file())
            self.assertFalse((folder / "repo" / "hidden_tests").exists())

    def test_required_task_examples_are_present(self) -> None:
        catalog = json.loads((ROOT / "catalog.json").read_text(encoding="utf-8"))
        requests = "\n".join(case["request"] for case in catalog)
        self.assertIn("Refactor the entire application", requests)
        self.assertIn("FastAPI app that stores tasks", requests)

    def test_malformed_trace_lines_are_reported_without_losing_valid_events(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            trace_dir = Path(temporary) / ".agent" / "traces"
            trace_dir.mkdir(parents=True)
            (trace_dir / "task.jsonl").write_text(
                '{"event":"gate"}\nnot-json\n',
                encoding="utf-8",
            )

            events, errors = _read_trace(Path(temporary))

        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["task_id"], "task")
        self.assertEqual(len(errors), 1)
        self.assertIn("task.jsonl:2", errors[0])


if __name__ == "__main__":
    unittest.main()
