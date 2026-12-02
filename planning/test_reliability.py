from __future__ import annotations

import json
import re
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from abilities.registry import create_default_registry
from agent.tracing import summarize_trace, task_trace
from llm.call_settings import run_agent_sync
from planning.task_executor import (
    AcceptanceCheck,
    TaskExecutionOrchestrator,
    VerificationReport,
)
from planning.task_planner import Task
from planning.task_tracker import TaskTracker
from tools.changes import ChangeStore, Proposal


class ScriptedAgent:
    def __init__(
        self,
        store: ChangeStore,
        proposals: list[list[str]],
        *,
        path: str = "src\\module.py",
        before_proposal=None,
    ) -> None:
        self.store = store
        self.proposals = proposals
        self.path = path
        self.before_proposal = before_proposal
        self.execution_prompts: list[str] = []
        self.execution_settings: list[dict[str, object]] = []
        self.verification_prompts: list[str] = []
        self.verifications = 0

    def run_sync(self, prompt: str, *, output_type=None, **kwargs):
        if output_type is VerificationReport:
            self.verifications += 1
            self.verification_prompts.append(prompt)
            numbers = [
                int(number)
                for number in re.findall(r"(?m)^(\d+)\.\s", prompt)
            ]
            return SimpleNamespace(
                output=VerificationReport(
                    checks=[
                        AcceptanceCheck(
                            criterion_number=number,
                            passed=True,
                            evidence="Confirmed from the proposed diff.",
                        )
                        for number in numbers
                    ],
                    summary="The supplied criteria are supported.",
                )
            )

        self.execution_prompts.append(prompt)
        settings = kwargs.get("model_settings")
        if settings is not None:
            self.execution_settings.append(settings)
        call_number = len(self.execution_prompts)
        if self.before_proposal is not None:
            self.before_proposal(call_number)
        contents = self.proposals[min(call_number - 1, len(self.proposals) - 1)]
        for content in contents:
            self.store.propose(self.path, content, "Scripted test proposal.")
        return SimpleNamespace(output="Prepared the requested change.")


class ReliabilityTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        subprocess.run(["git", "init", "--quiet"], cwd=self.root, check=True)
        self.store = ChangeStore(self.root)
        self.tracker = TaskTracker(self.root / ".agent" / "tasks.sqlite3")

    def tearDown(self) -> None:
        self.temporary.cleanup()

    def _task(self, *, expected_files: list[str] | None = None) -> Task:
        task = Task(
            id="reliability-task",
            title="Update the module",
            description="Implement the requested module change.",
            required_abilities=["workspace.change"],
            expected_files=expected_files or ["src\\module.py"],
            acceptance_criteria=["The module exposes the requested value."],
        )
        self.tracker.add_task(task)
        return task

    def _executor(self, agent, test_runner):
        executor = TaskExecutionOrchestrator(
            agent,
            self.tracker,
            create_default_registry(),
            self.store,
            self.root,
            test_runner=test_runner,
        )
        executor.auto_apply = True
        return executor

    def test_auto_apply_eligibility_requires_every_boundary(self) -> None:
        task = self._task(expected_files=["src\\module.py"])
        proposal = Proposal(
            id="one",
            path="src/module.py",
            new_content="VALUE = 1\n",
            reason="test",
            base_hash=None,
            diff="",
        )
        executor = self._executor(ScriptedAgent(self.store, [["VALUE = 1"]]), lambda *_: "")
        self.assertTrue(executor.eligible_for_auto_apply(task, [proposal]))
        self.assertFalse(executor.eligible_for_auto_apply(task, []))

        outside_expected = Proposal(**{**proposal.__dict__, "path": "src/other.py"})
        self.assertFalse(executor.eligible_for_auto_apply(task, [outside_expected]))
        outside_workspace = Proposal(**{**proposal.__dict__, "path": "..\\outside.py"})
        blocked = Proposal(**{**proposal.__dict__, "path": ".git\\config"})
        self.assertFalse(executor.eligible_for_auto_apply(task, [outside_workspace]))
        self.assertFalse(executor.eligible_for_auto_apply(task, [blocked]))

        executor.auto_apply = False
        self.assertFalse(executor.eligible_for_auto_apply(task, [proposal]))
        executor.auto_apply = True
        self.assertFalse(
            executor.eligible_for_auto_apply(
                task.model_copy(update={"expected_files": []}),
                [proposal],
            )
        )

    def test_missing_expected_files_are_inferred_from_mentioned_existing_paths(self) -> None:
        target = self.root / "src" / "module.py"
        target.parent.mkdir()
        target.write_text("VALUE = 1\n", encoding="utf-8")
        task = Task(
            id="infer-scope",
            title="Update src\\module.py",
            description="Implement the requested change in src\\module.py.",
            required_abilities=["workspace.change"],
            acceptance_criteria=["The module is updated."],
        )
        self.tracker.add_task(task)
        executor = self._executor(
            ScriptedAgent(self.store, [["VALUE = 2\n"]]),
            lambda *_: "Exit code: 0\nOK",
        )

        self.assertIsNone(executor.check_prerequisites(task))
        persisted = self.tracker.get_task(task.id)
        assert persisted is not None
        self.assertEqual(persisted.expected_files, ["src/module.py"])

    def test_scope_approval_lists_paths_and_persists_for_resume(self) -> None:
        task = Task(
            id="scope-approval",
            title="Implement a requested module",
            description="Implement the module without a specified path.",
            required_abilities=["workspace.change"],
            acceptance_criteria=["The requested module is implemented."],
        )
        self.tracker.add_task(task)
        agent = ScriptedAgent(
            self.store,
            [["VALUE = 1\n"], ["VALUE = 1\n"]],
        )
        executor = self._executor(
            agent,
            lambda *_: "Exit code: 0\nAll tests passed.",
        )

        paused = executor.continue_plan(task.id)
        waiting = self.tracker.get_task(task.id)
        assert waiting is not None
        self.assertIn("Paused once for task-scope approval", paused)
        self.assertIn("src/module.py", waiting.error)
        self.assertTrue(waiting.scope_approval_requested)

        approved = executor.approve_scope(task.id)
        persisted = self.tracker.get_task(task.id)
        assert persisted is not None
        self.assertIn("src/module.py", approved)
        self.assertEqual(persisted.expected_files, ["src/module.py"])
        self.assertTrue(persisted.scope_approved)

        resumed = executor.continue_plan(task.id)
        completed = self.tracker.get_task(task.id)
        assert completed is not None
        self.assertIn("Plan completed.", resumed)
        self.assertEqual(completed.status, "completed")

    def test_model_calls_and_tool_summary_are_persisted_to_task_trace(self) -> None:
        class CaptureAgent:
            def run_sync(self, prompt, **kwargs):
                del prompt, kwargs
                return SimpleNamespace(output="finished")

        with task_trace("traced-task", self.root):
            run_agent_sync(CaptureAgent(), "executor", "Do the task.")

        trace_path = self.root / ".agent" / "traces" / "traced-task.jsonl"
        entries = [
            json.loads(line)
            for line in trace_path.read_text(encoding="utf-8").splitlines()
        ]
        call = entries[0]
        self.assertEqual(call["event"], "model_call")
        self.assertEqual(call["call_type"], "executor")
        self.assertEqual(call["thinking"], "off")
        self.assertIn("prompt_tokens", call)
        self.assertIn("completion_tokens", call)
        self.assertIn("seconds", call)
        self.assertIn("1 model calls", summarize_trace(self.root, "traced-task"))

    def test_syntax_gate_restores_bytes_and_retries_without_another_attempt(self) -> None:
        target = self.root / "src" / "module.py"
        target.parent.mkdir()
        original = b"ORIGINAL = 'before'\r\n"
        target.write_bytes(original)
        observed_before_retry: list[bytes | None] = []

        def observe(call_number: int) -> None:
            if call_number == 2:
                observed_before_retry.append(
                    target.read_bytes() if target.exists() else None
                )

        task = self._task()
        agent = ScriptedAgent(
            self.store,
            [["def invalid(:\n"], ["VALUE = 2\n"]],
            before_proposal=observe,
        )
        executor = self._executor(
            agent,
            lambda *_: "Exit code: 0\nAll tests passed.",
        )
        with patch("planning.task_executor.importlib.util.find_spec", return_value=None):
            result = executor.continue_plan(task.id)

        completed = self.tracker.get_task(task.id)
        assert completed is not None
        self.assertIn("Plan completed.", result)
        self.assertEqual(completed.attempts, 1)
        self.assertEqual(observed_before_retry, [original])
        self.assertIn("lint skipped (ruff not installed)", executor.gate_results[task.id].summary)
        self.assertTrue(
            any("Gate retry 1/2" in str(event["message"]) for event in self.tracker.task_history(task.id))
        )
        self.assertEqual(target.read_text(encoding="utf-8"), "VALUE = 2\n")

    def test_lint_failure_restores_then_retries_with_selected_ruff_rules(self) -> None:
        target = self.root / "src" / "module.py"
        target.parent.mkdir()
        original = b"ORIGINAL = 1\n"
        target.write_bytes(original)
        observed: list[bytes | None] = []

        def observe(call_number: int) -> None:
            if call_number == 2:
                observed.append(target.read_bytes() if target.exists() else None)

        agent = ScriptedAgent(
            self.store,
            [["def broken():\n    return missing_name\n"], ["VALUE = 3\n"]],
            before_proposal=observe,
        )
        executor = self._executor(
            agent,
            lambda *_: "Exit code: 0\nAll tests passed.",
        )
        lint_results = iter(
            [
                subprocess.CompletedProcess([], 1, "F821 undefined name", ""),
                subprocess.CompletedProcess([], 0, "All checks passed", ""),
            ]
        )
        lint_calls: list[list[str]] = []
        real_run = subprocess.run

        def lint_runner(command, **kwargs):
            if command and command[0] == "git":
                return real_run(command, **kwargs)
            lint_calls.append(command)
            return next(lint_results)

        task = self._task()
        with (
            patch("planning.task_executor.importlib.util.find_spec", return_value=object()),
            patch("planning.task_executor.subprocess.run", side_effect=lint_runner),
        ):
            executor.continue_plan(task.id)

        self.assertEqual(observed, [original])
        self.assertIn("Lint failed (ruff)", agent.execution_prompts[1])
        self.assertEqual(
            lint_calls[0][4:6],
            ["--select", "E9,F63,F7,F82"],
        )
        self.assertIn("E9,F63,F7,F82", lint_calls[0])
        self.assertEqual((self.root / "src" / "module.py").read_text(), "VALUE = 3\n")

    def test_failing_related_test_restores_then_retries_with_trimmed_feedback(self) -> None:
        target = self.root / "src" / "module.py"
        target.parent.mkdir()
        original = b"ORIGINAL = 1\n"
        target.write_bytes(original)
        tests = self.root / "tests"
        tests.mkdir()
        (tests / "__init__.py").write_text("", encoding="utf-8")
        (tests / "test_module.py").write_text("", encoding="utf-8")
        observed: list[bytes | None] = []

        def observe(call_number: int) -> None:
            if call_number == 2:
                observed.append(target.read_bytes() if target.exists() else None)

        agent = ScriptedAgent(
            self.store,
            [["VALUE = 2\n"], ["VALUE = 3\n"]],
            before_proposal=observe,
        )
        outputs = iter(
            [
                "Exit code: 1\n" + "".join(f"failure line {i}\n" for i in range(50)),
                "Exit code: 0\nAll tests passed.",
                "Exit code: 0\nAll tests passed.",
            ]
        )
        commands: list[str] = []

        def runner(_root: Path, command: str) -> str:
            commands.append(command)
            return next(outputs)

        task = self._task()
        executor = self._executor(agent, runner)
        with patch("planning.task_executor.importlib.util.find_spec", return_value=None):
            executor.continue_plan(task.id)

        self.assertEqual(observed, [original])
        self.assertEqual(commands[0], "python -m unittest tests.test_module")
        feedback = agent.execution_prompts[1].split(
            "Previous acceptance-gate feedback:\n", 1
        )[1].split("\n\nInstructions:", 1)[0]
        self.assertLessEqual(len(feedback), 1500)
        self.assertLessEqual(len(feedback.splitlines()), 20)
        self.assertEqual(self.tracker.get_task(task.id).attempts, 1)

    def test_gate_retries_use_executor_then_escalation_and_restore_after_final_failure(self) -> None:
        target = self.root / "src" / "module.py"
        target.parent.mkdir()
        original = b"VALUE = 0\n"
        target.write_bytes(original)
        task = self._task()
        agent = ScriptedAgent(
            self.store,
            [["VALUE = 1\n"], ["VALUE = 2\n"], ["VALUE = 3\n"]],
        )
        executor = self._executor(
            agent,
            lambda *_: "Exit code: 1\nFAIL: test_value\n",
        )
        with patch("planning.task_executor.importlib.util.find_spec", return_value=None):
            result = executor.continue_plan(task.id)

        failed = self.tracker.get_task(task.id)
        assert failed is not None
        self.assertIn("failed its executable gate", result)
        self.assertEqual(failed.status, "failed")
        self.assertEqual(failed.attempts, 1)
        self.assertEqual(target.read_bytes(), original)
        self.assertEqual(len(agent.execution_prompts), 3)
        self.assertEqual(
            [settings["openai_reasoning_effort"] for settings in agent.execution_settings],
            ["none", "none", "high"],
        )
        retries = [
            event for event in self.tracker.task_history(task.id)
            if str(event["message"]).startswith("Gate retry")
        ]
        self.assertEqual(len(retries), 2)
        self.assertEqual(agent.verifications, 0)

    def test_superseded_proposal_is_not_applied(self) -> None:
        task = self._task()
        agent = ScriptedAgent(
            self.store,
            [["VALUE = 1\n", "VALUE = 2\n"]],
        )
        executor = self._executor(
            agent,
            lambda *_: "Exit code: 0\nAll tests passed.",
        )
        self.tracker.transition(
            task.id,
            "ready",
            message="Ready for execution.",
        )
        with self.store.task_context(
            task.id,
            allow_agent_changes=True,
        ):
            agent.run_sync("task")
        proposals = self.store.pending_for_task(task.id)
        self.assertEqual(len(proposals), 1)
        self.assertEqual(proposals[0].new_content, "VALUE = 2\n")
        self.assertEqual(self.store.decision_status("unknown"), None)
        self.assertTrue(executor.eligible_for_auto_apply(task, proposals))

    def test_crash_recovery_restores_an_in_progress_gate_backup(self) -> None:
        target = self.root / "src" / "module.py"
        target.parent.mkdir()
        original = b"ORIGINAL = 1\r\n"
        target.write_bytes(original)
        with self.store.task_context("crash", allow_agent_changes=True):
            self.store.propose("src\\module.py", "VALUE = 2\n", "crash test")
        proposal = next(iter(self.store.pending.values()))

        self.assertTrue(self.store.apply(proposal.id, for_gate=True).startswith("Applied"))
        index = json.loads(
            (self.root / ".agent" / "backups" / "index.json").read_text(
                encoding="utf-8"
            )
        )
        self.assertEqual(index["changes"][0]["status"], "in_progress")
        self.assertEqual(target.read_text(encoding="utf-8"), "VALUE = 2\n")

        restarted = ChangeStore(self.root)

        self.assertEqual(target.read_bytes(), original)
        recovered = json.loads(
            (self.root / ".agent" / "backups" / "index.json").read_text(
                encoding="utf-8"
            )
        )
        self.assertEqual(recovered["changes"][0]["status"], "recovered")
        self.assertEqual(restarted.recover_interrupted_backups(), [])

    def test_undo_restores_existing_and_new_files_across_restart(self) -> None:
        edited = self.root / "src" / "edited.py"
        edited.parent.mkdir()
        original = b"VALUE = 1\r\n"
        edited.write_bytes(original)
        with self.store.task_context("edit", allow_agent_changes=True):
            self.store.propose("src\\edited.py", "VALUE = 2\n", "edit")
        edit_id = next(iter(self.store.pending))
        self.store.apply(edit_id)

        restarted = ChangeStore(self.root)
        message, task_changes = restarted.undo(edit_id)

        self.assertIn("Restored", message)
        self.assertEqual(task_changes, {"edit": [edit_id]})
        self.assertEqual(edited.read_bytes(), original)

        with restarted.task_context("new", allow_agent_changes=True):
            restarted.propose("new_file.py", "VALUE = 3\n", "new file")
        new_id = next(
            proposal.id for proposal in restarted.pending.values()
            if proposal.path == "new_file.py"
        )
        restarted.apply(new_id)
        ChangeStore(self.root).undo("last")
        self.assertFalse((self.root / "new_file.py").exists())

    def test_undo_refuses_edited_file_and_force_restores_it(self) -> None:
        target = self.root / "edited.py"
        original = b"VALUE = 1\r\n"
        target.write_bytes(original)
        with self.store.task_context("task-edit", allow_agent_changes=True):
            self.store.propose("edited.py", "VALUE = 2\n", "edit")
        change_id = next(iter(self.store.pending))
        self.store.apply(change_id)
        target.write_text("someone else's edit\n", encoding="utf-8")

        refused, _ = self.store.undo(change_id)
        self.assertIn("Refused to undo", refused)
        self.assertEqual(target.read_text(encoding="utf-8"), "someone else's edit\n")

        forced, _ = ChangeStore(self.root).undo(change_id, force=True)
        self.assertIn("Restored", forced)
        self.assertEqual(target.read_bytes(), original)

    def test_verifier_is_skipped_when_all_criteria_are_mechanical(self) -> None:
        task = Task(
            id="mechanical",
            title="Check tests and compilation",
            description="Check the module.",
            expected_files=["src\\module.py"],
            acceptance_criteria=[
                "The Python module compiles.",
                "All pytest tests pass.",
            ],
            status="verifying",
        )
        self.tracker.add_task(task)
        target = self.root / "src" / "module.py"
        target.parent.mkdir()
        target.write_text("VALUE = 1\n", encoding="utf-8")
        agent = ScriptedAgent(self.store, [["VALUE = 1\n"]])
        executor = self._executor(agent, lambda *_: "Exit code: 0\n2 passed")
        executor.gate_results[task.id] = executor.run_gate(task.expected_files)

        report, _ = executor.verify_task(task)

        self.assertTrue(all(check.passed for check in report.checks))
        self.assertEqual(agent.verifications, 0)
        self.assertEqual([check.criterion_number for check in report.checks], [1, 2])

    def test_verifier_cannot_override_a_failed_gate(self) -> None:
        target = self.root / "src" / "module.py"
        target.parent.mkdir()
        original = b"ORIGINAL = 1\n"
        target.write_bytes(original)
        task = self._task()
        agent = ScriptedAgent(
            self.store,
            [["VALUE = 1\n"], ["VALUE = 2\n"], ["VALUE = 3\n"]],
        )
        executor = self._executor(agent, lambda *_: "Exit code: 1\nFAIL: test_value")
        with patch("planning.task_executor.importlib.util.find_spec", return_value=None):
            executor.continue_plan(task.id)

        self.assertEqual(agent.verifications, 0)
        self.assertEqual(target.read_bytes(), original)


if __name__ == "__main__":
    unittest.main()
