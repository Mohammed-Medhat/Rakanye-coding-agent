import subprocess
import tempfile
import unittest
from pathlib import Path

from tools.changes import ChangeStore
from tools.filesystem import (
    MAX_READ_LINES,
    create_workspace_file,
    edit_workspace_file,
    list_workspace_files,
    outline_workspace_file,
    read_workspace_file,
)
from tools.search import grep
from tools.tool_call_guard import ToolCallGuard


class WorkspaceToolsTest(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary_directory.name)
        subprocess.run(["git", "init", "-q"], cwd=self.root, check=True)
        subprocess.run(
            ["git", "config", "core.autocrlf", "false"],
            cwd=self.root,
            check=True,
        )
        self.store = ChangeStore(self.root)

    def tearDown(self) -> None:
        self.temporary_directory.cleanup()

    def write(self, path: str, content: str | bytes) -> Path:
        target = self.root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(content, bytes):
            target.write_bytes(content)
        else:
            target.write_text(content, encoding="utf-8", newline="")
        return target

    def task_context(self):
        return self.store.task_context("task-1", allow_agent_changes=True)

    def test_read_clamps_range_and_adds_footer(self) -> None:
        self.write("lines.txt", "".join(f"line {number}\n" for number in range(1, 61)))

        result = read_workspace_file(self.root, "lines.txt", 1, 60)

        self.assertIn(f"Requested range limited to {MAX_READ_LINES} lines.", result)
        self.assertIn("01→line 1", result)
        self.assertIn("50→line 50", result)
        self.assertNotIn("line 51", result)
        self.assertTrue(result.endswith("Showing lines 1-50 of 60. Continue with start=51."))

    def test_read_past_end_reports_total_lines(self) -> None:
        self.write("short.txt", "one\ntwo\n")

        result = read_workspace_file(self.root, "short.txt", 3, 5)

        self.assertEqual(
            result,
            "Error: start line 3 is past the end of the file (2 lines).",
        )

    def test_read_truncates_long_lines_and_refuses_large_files(self) -> None:
        self.write("long.txt", "x" * 301 + "\n")
        self.write("large.txt", b"x" * 1_000_001)

        truncated = read_workspace_file(self.root, "long.txt", 1, 1)
        oversized = read_workspace_file(self.root, "large.txt", 1, 1)

        self.assertIn("…[line truncated]", truncated)
        self.assertEqual(len(truncated.splitlines()[0].split("→", 1)[1]), 300 + len("…[line truncated]"))
        self.assertIn("exceeds the 1 MB size limit", oversized)

    def test_edit_and_apply_preserve_crlf(self) -> None:
        target = self.write("sample.txt", b"first\r\nsecond\r\nthird\r\n")

        with self.task_context():
            result = edit_workspace_file(self.root, "sample.txt", "second", "changed", self.store)

        proposal = next(iter(self.store.pending.values()))
        self.assertIn("lines 2-2", result)
        self.assertEqual(proposal.new_content, "first\r\nchanged\r\nthird\r\n")
        self.assertIn("Applied", self.store.apply(proposal.id))
        self.assertEqual(target.read_bytes(), b"first\r\nchanged\r\nthird\r\n")

    def test_edit_preserves_unmatched_mixed_newlines_and_final_state(self) -> None:
        target = self.write("mixed.txt", b"first\r\nsecond\nthird\r\n")

        with self.task_context():
            result = edit_workspace_file(
                self.root, "mixed.txt", "second", "changed", self.store
            )

        proposal = next(iter(self.store.pending.values()))
        self.assertIn("Proposed edit", result)
        self.assertEqual(proposal.new_content, "first\r\nchanged\nthird\r\n")
        self.assertEqual(target.read_bytes(), b"first\r\nsecond\nthird\r\n")

        self.store.pending.clear()
        target.write_bytes(b"first\r\nsecond")
        with self.task_context():
            edit_workspace_file(
                self.root, "mixed.txt", "second", "new\nline\n", self.store
            )
        proposal = next(iter(self.store.pending.values()))
        self.assertEqual(proposal.new_content, "first\r\nnew\r\nline")
        self.assertFalse(proposal.new_content.endswith("\n"))

    def test_edit_errors_do_not_create_proposals(self) -> None:
        self.write("repeated.txt", "repeat\nmiddle\nrepeat\n")

        with self.task_context():
            missing = edit_workspace_file(
                self.root, "repeated.txt", "absent", "new", self.store
            )
            multiple = edit_workspace_file(
                self.root, "repeated.txt", "repeat", "new", self.store
            )
            no_op = edit_workspace_file(
                self.root, "repeated.txt", "middle", "middle", self.store
            )
            numbered = edit_workspace_file(
                self.root, "repeated.txt", "01→repeat", "new", self.store
            )

        self.assertIn("old text was not found", missing)
        self.assertIn("lines 1, 3", multiple)
        self.assertIn("include more surrounding lines", multiple)
        self.assertIn("no-op edits", no_op)
        self.assertEqual(numbered, "Error: old must not include line numbers.")
        self.assertEqual(self.store.pending, {})
        self.assertEqual(
            (self.root / "repeated.txt").read_text(encoding="utf-8"),
            "repeat\nmiddle\nrepeat\n",
        )

    def test_whitespace_mismatch_suggests_actual_lines(self) -> None:
        self.write("space.txt", "if True:\n    value = 1\n")

        with self.task_context():
            result = edit_workspace_file(
                self.root, "space.txt", "if  True:\n value = 1", "pass", self.store
            )

        self.assertIn("no exact match; did you mean:", result)
        self.assertIn("01→if True:", result)
        self.assertEqual(self.store.pending, {})

    def test_sequential_edits_use_pending_overlay(self) -> None:
        self.write("value.py", "VALUE = 1\n")

        with self.task_context():
            first = edit_workspace_file(
                self.root, "value.py", "VALUE = 1", "VALUE = 2", self.store
            )
            second = edit_workspace_file(
                self.root, "value.py", "VALUE = 2", "VALUE = 3", self.store
            )
            read_after_edit = read_workspace_file(
                self.root, "value.py", 1, 10, change_store=self.store
            )
            grep_after_edit = grep(
                self.root, "VALUE = 3", "value.py", change_store=self.store
            )

        self.assertIn("Proposed edit", first)
        self.assertIn("Proposed edit", second)
        self.assertEqual(len(self.store.pending), 1)
        self.assertIn("01→VALUE = 3", read_after_edit)
        self.assertEqual(grep_after_edit, "value.py:1: VALUE = 3")
        self.assertEqual((self.root / "value.py").read_text(encoding="utf-8"), "VALUE = 1\n")

    def test_invalid_source_is_rejected_before_proposal(self) -> None:
        self.write("broken.py", "def value():\n    return 1\n")
        self.write("data.json", '{"value": 1}\n')
        self.write("settings.toml", "[app]\nvalue = 1\n")
        self.write("settings.yaml", "value: 1\n")

        with self.task_context():
            python_result = edit_workspace_file(
                self.root, "broken.py", "return 1", "return (", self.store
            )
            json_result = edit_workspace_file(
                self.root, "data.json", '{"value": 1}', '{"value": }', self.store
            )
            toml_result = edit_workspace_file(
                self.root,
                "settings.toml",
                "value = 1",
                "value = [",
                self.store,
            )
            yaml_result = edit_workspace_file(
                self.root, "settings.yaml", "value: 1", "value: [", self.store
            )

        self.assertIn("Invalid Python at line", python_result)
        self.assertIn("Invalid JSON at line", json_result)
        self.assertIn("Invalid TOML", toml_result)
        self.assertIn("Invalid YAML", yaml_result)
        self.assertEqual(self.store.pending, {})

    def test_secret_files_are_refused(self) -> None:
        self.write(".env", "TOKEN=do-not-read\n")
        self.write("credentials/private.txt", "do-not-read\n")

        result = read_workspace_file(self.root, ".env", 1, 10)
        nested_result = read_workspace_file(
            self.root, "credentials/private.txt", 1, 10
        )

        self.assertEqual(result, "Error: secret files cannot be read or changed.")
        self.assertEqual(nested_result, "Error: secret files cannot be read or changed.")
        self.assertNotIn("do-not-read", result)

    def test_paths_accept_windows_separators(self) -> None:
        self.write("nested\\file.txt", "readable\n")

        result = read_workspace_file(
            self.root, "nested\\file.txt", 1, 1
        )

        self.assertIn("01→readable", result)

    def test_paths_outside_workspace_are_rejected(self) -> None:
        outside = self.root.parent / f"{self.root.name}-outside.txt"
        outside.write_text("not available\n", encoding="utf-8")
        try:
            result = read_workspace_file(self.root, "../" + outside.name, 1, 1)
        finally:
            outside.unlink()

        self.assertEqual(
            result,
            "Error: access is limited to the workspace directory.",
        )

    def test_create_file_only_proposes_new_paths(self) -> None:
        self.write("exists.txt", "existing\n")

        with self.task_context():
            existing = create_workspace_file(
                self.root, "exists.txt", "replacement\n", self.store
            )
            created = create_workspace_file(
                self.root, "new.txt", "new content\n", self.store
            )

        self.assertIn("file already exists", existing)
        self.assertIn("Proposed change", created)
        self.assertEqual(len(self.store.pending), 1)
        self.assertFalse((self.root / "new.txt").exists())

    def test_grep_skips_ignored_binary_and_secret_files(self) -> None:
        self.write(".gitignore", "ignored.txt\n")
        self.write("visible.txt", "needle visible\n")
        self.write("ignored.txt", "needle ignored\n")
        self.write("binary.dat", b"needle\x00binary")
        self.write("id_rsa", "needle secret\n")
        subprocess.run(["git", "add", "-f", "ignored.txt"], cwd=self.root, check=True)

        result = grep(self.root, "needle")

        self.assertEqual(result, "visible.txt:1: needle visible")

    def test_list_dir_is_bounded_and_skips_secret_names(self) -> None:
        for number in range(105):
            self.write(f"files/file-{number:03}.txt", "data\n")
        self.write("files/id_rsa", "private\n")

        result = list_workspace_files(self.root, "files", depth=1)

        self.assertIn("... 5 more entries", result)
        self.assertNotIn("id_rsa", result)

    def test_outline_uses_effective_python_content(self) -> None:
        self.write("outline.py", "def before():\n    pass\n")

        with self.task_context():
            edit_workspace_file(
                self.root,
                "outline.py",
                "def before():\n    pass",
                "class After:\n    def method(self):\n        pass",
                self.store,
            )
            result = outline_workspace_file(self.root, "outline.py", self.store)

        self.assertEqual(result, "class After: 1-3\ndef method: 2-3")


class ToolCallGuardTest(unittest.TestCase):
    def test_repeated_calls_and_budget_warning(self) -> None:
        guard = ToolCallGuard(budget=5)
        arguments = {"path": "src\\main.py", "start": 1, "end": 10}

        self.assertEqual(guard.begin("task", "read_file", arguments), (None, None))
        self.assertEqual(guard.begin("task", "read_file", arguments), (None, None))
        repeated, warning = guard.begin("task", "read_file", arguments)
        self.assertIn("You already did this:", repeated)
        self.assertIsNone(warning)
        self.assertEqual(
            guard.begin("task", "grep", {"pattern": "x"}),
            (None, "Budget nearly used; finish or report what is blocking."),
        )
        guard.begin("task", "grep", {"pattern": "y"})
        exhausted, _ = guard.begin("task", "grep", {"pattern": "z"})
        self.assertIn("Tool-call budget exhausted", exhausted)


if __name__ == "__main__":
    unittest.main()
