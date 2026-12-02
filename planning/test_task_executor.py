from pathlib import Path
import subprocess
from types import SimpleNamespace
import tempfile
import unittest
from unittest.mock import Mock

from abilities.registry import create_default_registry
from planning.task_executor import (
    AcceptanceCheck,
    TaskExecutionOrchestrator,
    VerificationReport,
)
from planning.task_planner import ProjectPlan, Task
from planning.task_tracker import TaskTracker
from tools.changes import ChangeStore


class FakeAgent:
    def __init__(
        self,
        store: ChangeStore,
        *,
        propose_change: bool = False,
        verification_passed: bool = True,
        verification_results: list[bool] | None = None,
        invalid_verification_responses: int = 0,
        additional_verification_checks: list[AcceptanceCheck] | None = None,
    ) -> None:
        self.store = store
        self.propose_change = propose_change
        self.verification_passed = verification_passed
        self.verification_results = list(verification_results or [])
        self.invalid_verification_responses = invalid_verification_responses
        self.additional_verification_checks = list(
            additional_verification_checks or []
        )
        self.executed_tasks: list[str] = []
        self.execution_prompts: list[str] = []
        self.model_settings: list[dict[str, object] | None] = []
        self.verification_prompts: list[str] = []

    def run_sync(
        self,
        prompt: str,
        *,
        output_type=None,
        model_settings=None,
        event_stream_handler=None,
    ):
        del event_stream_handler
        self.model_settings.append(model_settings)
        if output_type is VerificationReport:
            self.verification_prompts.append(prompt)
            if self.invalid_verification_responses:
                self.invalid_verification_responses -= 1
                return SimpleNamespace(
                    output=VerificationReport(
                        checks=[],
                        summary="The verifier omitted the required checks.",
                    )
                )
            verification_passed = (
                self.verification_results.pop(0)
                if self.verification_results
                else self.verification_passed
            )
            criterion_count = sum(
                line.split(". ", 1)[0].isdigit()
                for line in prompt.split("Acceptance criteria:\n", 1)[1]
                .split("\n\n", 1)[0]
                .splitlines()
            )
            return SimpleNamespace(
                output=VerificationReport(
                    checks=[
                        AcceptanceCheck(
                            criterion_number=index,
                            passed=verification_passed,
                            evidence=(
                                "Verified by the test agent."
                                if verification_passed
                                else "test output: the criterion is not satisfied."
                            ),
                        )
                        for index in range(1, criterion_count + 1)
                    ]
                    + self.additional_verification_checks,
                    summary=(
                        "All criteria passed."
                        if verification_passed
                        else "One or more criteria failed."
                    ),
                )
            )
        task_id = self.store.active_task_id
        assert task_id is not None
        self.execution_prompts.append(prompt)
        self.executed_tasks.append(task_id)
        if self.propose_change:
            self.store.propose(
                "sample.py",
                "VALUE = 1\n",
                "Implement the requested value.",
            )
        return SimpleNamespace(output="Task implementation prepared.")


class TaskExecutionOrchestratorTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.root = Path(self.temp_dir.name)
        subprocess.run(["git", "init", "-q"], cwd=self.root, check=True)
        self.tracker = TaskTracker(self.root / ".agent" / "tasks.sqlite3")
        self.store = ChangeStore(self.root)

    def tearDown(self) -> None:
        self.temp_dir.cleanup()

    def test_task_context_disables_agent_test_tool_until_orchestrator_verifies(self) -> None:
        with self.store.task_context("task-1"):
            self.assertEqual(self.store.active_task_id, "task-1")
            self.assertFalse(self.store.agent_changes_allowed)
            self.assertFalse(self.store.agent_tests_allowed)
            self.assertTrue(
                self.store.propose("sample.py", "x = 1\n", "test").startswith("Refused:")
            )
        self.assertIsNone(self.store.active_task_id)
        self.assertTrue(self.store.agent_changes_allowed)
        self.assertTrue(self.store.agent_tests_allowed)

    def test_inspecting_test_files_does_not_run_the_test_suite(self) -> None:
        task = Task(
            id="inspect-tests",
            title="Inspect test_calculator.py current tests",
            description="Read the existing test file and document its patterns.",
            acceptance_criteria=[
                "test_calculator.py is read",
                "existing test patterns identified",
            ],
        )
        self.tracker.add_task(task)
        agent = FakeAgent(self.store)
        test_runner = Mock(return_value="Exit code: 5\nNO TESTS RAN")
        executor = TaskExecutionOrchestrator(
            agent,
            self.tracker,
            create_default_registry(),
            self.store,
            self.root,
            test_runner=test_runner,
        )

        result = executor.continue_plan(task.id)

        completed = self.tracker.get_task(task.id)
        assert completed is not None
        self.assertIn("Plan completed.", result)
        self.assertEqual(completed.status, "completed")
        test_runner.assert_not_called()
        self.assertIn("Read the relevant implementation and tests first.", agent.execution_prompts[0])
        self.assertIn("Preserve existing behavior unless a requirement changes it.", agent.execution_prompts[0])

    def test_python_syntax_failure_is_caught_without_llm_verification(self) -> None:
        (self.root / "broken.py").write_text("def unfinished(:\n", encoding="utf-8")
        task = Task(
            id="syntax",
            title="Update Python module",
            description="Update broken.py.",
            expected_files=["broken.py"],
            acceptance_criteria=["The Python module is valid."],
            status="verifying",
        )
        self.tracker.add_task(task)
        agent = FakeAgent(self.store)
        executor = TaskExecutionOrchestrator(
            agent,
            self.tracker,
            create_default_registry(),
            self.store,
            self.root,
        )

        executor.gate_results[task.id] = executor.run_gate(task.expected_files)
        report, _ = executor.verify_task(task)

        self.assertFalse(report.checks[0].passed)
        self.assertIn("Syntax/parse failed", report.checks[0].evidence)
        self.assertEqual(agent.verification_prompts, [])

    def test_verifier_receives_findings_and_accepts_absent_features_for_inspection(self) -> None:
        task = Task(
            id="inspect-validation",
            title="Inspect calculator validation",
            description="Report whether calculator.py validates numeric input.",
            acceptance_criteria=[
                "The current validation behavior is accurately reported."
            ],
            status="verifying",
            result="calculator.py converts with float() and has no explicit validation.",
        )
        self.tracker.add_task(task)
        agent = FakeAgent(self.store)
        executor = TaskExecutionOrchestrator(
            agent,
            self.tracker,
            create_default_registry(),
            self.store,
            self.root,
        )

        report, _ = executor.verify_task(task)

        self.assertTrue(report.checks[0].passed)
        self.assertIn(task.result, agent.verification_prompts[0])
        self.assertIn("Task: Inspect calculator validation", agent.verification_prompts[0])
        self.assertIn("Gate outputs:", agent.verification_prompts[0])

    def test_mechanical_test_criterion_uses_gate_without_verifier(self) -> None:
        task = Task(
            id="verify-large-test-output",
            title="Run unit tests",
            description="Verify the implementation with the project tests.",
            acceptance_criteria=["All unit tests pass."],
            status="verifying",
            result="The implementation was completed and reviewed.",
        )
        self.tracker.add_task(task)
        agent = FakeAgent(self.store)
        test_output = "Exit code: 0\nOK"
        test_runner = Mock(return_value=test_output)
        executor = TaskExecutionOrchestrator(
            agent,
            self.tracker,
            create_default_registry(),
            self.store,
            self.root,
            test_runner=test_runner,
        )

        executor.gate_results[task.id] = executor.run_gate(task.expected_files)
        report, _ = executor.verify_task(task)

        self.assertTrue(report.checks[0].passed)
        self.assertEqual(agent.verification_prompts, [])
        test_runner.assert_called_once()

    def test_analysis_result_satisfies_documentation_without_unrequested_file(self) -> None:
        task = Task(
            id="design-validation",
            title="Design input validation",
            description="Document the validation approach in analysis.",
            acceptance_criteria=["The validation approach is documented in analysis."],
            status="verifying",
            result="Validate numeric strings during conversion and surface ValueError.",
        )
        self.tracker.add_task(task)
        agent = FakeAgent(self.store)
        executor = TaskExecutionOrchestrator(
            agent,
            self.tracker,
            create_default_registry(),
            self.store,
            self.root,
        )

        report, _ = executor.verify_task(task)

        self.assertTrue(report.checks[0].passed)
        self.assertIn(task.result, agent.verification_prompts[0])
        self.assertIn("Executor result:", agent.verification_prompts[0])
        self.assertIn(
            "Assess the executor result as the deliverable for analysis/report criteria.",
            agent.verification_prompts[0],
        )
        self.assertIn(
            "A failed check must cite path:line or exact test output.",
            agent.verification_prompts[0],
        )

    def test_passing_test_criterion_uses_the_executable_gate(self) -> None:
        test_file = self.root / "tests" / "test_calculator.py"
        test_file.parent.mkdir()
        test_file.write_text("import unittest\n", encoding="utf-8")
        task = Task(
            id="passing-tests",
            title="Verify the test suite",
            description="Run the unit tests.",
            required_abilities=["tests.run"],
            expected_files=["tests/test_calculator.py"],
            acceptance_criteria=[
                "All unit tests show passing status with zero failures in test output."
            ],
        )
        self.tracker.add_task(task)
        agent = FakeAgent(self.store)
        test_runner = Mock(return_value="Exit code: 0\nRan 3 tests\nOK")
        executor = TaskExecutionOrchestrator(
            agent,
            self.tracker,
            create_default_registry(),
            self.store,
            self.root,
            test_runner=test_runner,
        )

        result = executor.continue_plan(task.id)
        completed = self.tracker.get_task(task.id)
        assert completed is not None

        self.assertIn("Plan completed.", result)
        self.assertEqual(completed.status, "completed")
        self.assertEqual(agent.verification_prompts, [])
        test_runner.assert_called_once()

    def test_mechanical_criterion_without_gate_is_sent_to_verifier(self) -> None:
        task = Task(
            id="un-gated-tests",
            title="Check tests",
            description="Report whether tests pass.",
            acceptance_criteria=["All unit tests pass."],
            status="verifying",
            result="The code looks ready.",
        )
        self.tracker.add_task(task)
        agent = FakeAgent(self.store)
        test_runner = Mock()
        executor = TaskExecutionOrchestrator(
            agent,
            self.tracker,
            create_default_registry(),
            self.store,
            self.root,
            test_runner=test_runner,
        )

        report, _ = executor.verify_task(task)

        self.assertTrue(report.checks[0].passed)
        self.assertEqual(len(agent.verification_prompts), 1)
        test_runner.assert_not_called()

    def test_syntax_criterion_without_a_syntax_gate_is_sent_to_verifier(self) -> None:
        (self.root / "README.md").write_text("Notes\n", encoding="utf-8")
        task = Task(
            id="non-python-syntax-claim",
            title="Check module syntax",
            description="Check the module.",
            expected_files=["README.md"],
            acceptance_criteria=["The Python module compiles."],
            status="verifying",
            result="The source is ready.",
        )
        self.tracker.add_task(task)
        agent = FakeAgent(self.store)
        executor = TaskExecutionOrchestrator(
            agent,
            self.tracker,
            create_default_registry(),
            self.store,
            self.root,
            test_runner=Mock(return_value="Exit code: 0\nRan 1 test\nOK"),
        )
        executor.gate_results[task.id] = executor.run_gate(task.expected_files)

        report, _ = executor.verify_task(task)

        self.assertTrue(report.checks[0].passed)
        self.assertEqual(len(agent.verification_prompts), 1)
        self.assertIn("syntax/parse skipped", agent.verification_prompts[0])

    def test_workspace_change_task_with_no_applied_changes_fails(self) -> None:
        task = Task(
            id="no-op-change",
            title="Update the module",
            description="Make a meaningful module change.",
            required_abilities=["workspace.change"],
            expected_files=["module.py"],
            acceptance_criteria=["The module is updated."],
        )
        self.tracker.add_task(task)
        agent = FakeAgent(self.store)
        executor = TaskExecutionOrchestrator(
            agent,
            self.tracker,
            create_default_registry(),
            self.store,
            self.root,
        )
        executor.auto_apply = True

        result = executor.continue_plan(task.id)
        failed = self.tracker.get_task(task.id)
        assert failed is not None

        self.assertIn("verification failed", result)
        self.assertEqual(failed.status, "failed")
        self.assertIn("proposed no applied file changes", failed.error or "")
        self.assertEqual(agent.verification_prompts, [])

    def test_verifier_retries_once_when_check_numbers_are_incomplete(self) -> None:
        task = Task(
            id="verify-two",
            title="Verify two findings",
            description="Check both findings.",
            acceptance_criteria=["First finding is correct.", "Second finding is correct."],
            status="verifying",
            result="Both findings were recorded.",
        )
        self.tracker.add_task(task)
        agent = FakeAgent(
            self.store,
            invalid_verification_responses=1,
        )
        executor = TaskExecutionOrchestrator(
            agent,
            self.tracker,
            create_default_registry(),
            self.store,
            self.root,
        )

        report, _ = executor.verify_task(task)

        self.assertEqual(
            [check.criterion_number for check in report.checks],
            [1, 2],
        )
        self.assertEqual(len(agent.verification_prompts), 2)
        self.assertIn(
            "expected [1, 2], got []",
            agent.verification_prompts[1],
        )

    def test_verifier_extra_checks_are_ignored(self) -> None:
        task = Task(
            id="verify-extra",
            title="Verify one finding",
            description="Check the finding.",
            acceptance_criteria=["The finding is correct."],
            status="verifying",
            result="The finding was recorded.",
        )
        self.tracker.add_task(task)
        agent = FakeAgent(
            self.store,
            additional_verification_checks=[
                AcceptanceCheck(
                    criterion_number=2,
                    passed=False,
                    evidence="module.py:99 contradicts another criterion.",
                )
            ],
        )
        executor = TaskExecutionOrchestrator(
            agent,
            self.tracker,
            create_default_registry(),
            self.store,
            self.root,
        )

        report, _ = executor.verify_task(task)

        self.assertEqual([check.criterion_number for check in report.checks], [1])
        self.assertTrue(report.checks[0].passed)
        self.assertEqual(len(agent.verification_prompts), 1)

    def test_executes_dependencies_in_order_and_completes_parent(self) -> None:
        parent = Task(
            id="parent",
            title="Build feature",
            description="Build a feature",
        )
        first = Task(
            id="first",
            title="Create value",
            description="Create the value",
            parent_task_id="parent",
            acceptance_criteria=["The value is defined."],
        )
        second = Task(
            id="second",
            title="Use value",
            description="Use the value",
            parent_task_id="parent",
            dependencies=["first"],
            acceptance_criteria=["The value is used."],
        )
        self.tracker.add_plan(
            ProjectPlan(project_name="Example", goal="Build a feature", tasks=[parent, first, second])
        )
        agent = FakeAgent(self.store)
        executor = TaskExecutionOrchestrator(
            agent,
            self.tracker,
            create_default_registry(),
            self.store,
            self.root,
        )

        result = executor.continue_plan("parent")

        self.assertIn("Plan completed.", result)
        self.assertEqual(agent.executed_tasks, ["first", "second"])
        self.assertEqual(
            [settings["max_tokens"] for settings in agent.model_settings],
            [4096, 512, 4096, 512],
        )
        self.assertTrue(
            all(
                settings["openai_reasoning_effort"] == "none"
                for settings in agent.model_settings
            )
        )
        self.assertEqual(self.tracker.get_task("parent").status, "completed")

    def test_verifier_failure_marks_task_failed_without_executor_retry(self) -> None:
        task = Task(
            id="escalate",
            title="Implement a small feature",
            description="Implement a small feature.",
            acceptance_criteria=["The feature is implemented."],
        )
        self.tracker.add_task(task)
        agent = FakeAgent(self.store, verification_results=[False, True])
        executor = TaskExecutionOrchestrator(
            agent,
            self.tracker,
            create_default_registry(),
            self.store,
            self.root,
        )

        result = executor.continue_plan(task.id)

        completed = self.tracker.get_task(task.id)
        assert completed is not None
        self.assertIn("verification failed", result.casefold())
        self.assertEqual(completed.status, "failed")
        self.assertEqual(completed.thinking_escalations, 0)
        self.assertEqual(agent.executed_tasks, ["escalate"])

    def test_pauses_for_approval_and_resumes_after_restart(self) -> None:
        task = Task(
            id="edit",
            title="Create sample value",
            description="Create a sample value.",
            required_abilities=["workspace.change"],
            expected_files=["sample.py"],
            acceptance_criteria=["sample.py defines VALUE."],
        )
        self.tracker.add_task(task)
        agent = FakeAgent(self.store, propose_change=True)
        executor = TaskExecutionOrchestrator(
            agent,
            self.tracker,
            create_default_registry(),
            self.store,
            self.root,
        )

        paused = executor.continue_plan(task.id)

        awaiting = self.tracker.get_task(task.id)
        assert awaiting is not None
        self.assertEqual(awaiting.status, "awaiting_approval")
        self.assertEqual(len(awaiting.pending_change_ids), 1)
        self.assertIn("Paused", paused)

        restarted_store = ChangeStore(self.root)
        proposal_id = awaiting.pending_change_ids[0]
        proposal = restarted_store.pending[proposal_id]
        self.assertEqual(proposal.task_id, task.id)
        self.assertIn("Applied", restarted_store.apply(proposal_id))

        resumed = TaskExecutionOrchestrator(
            agent,
            self.tracker,
            create_default_registry(),
            ChangeStore(self.root),
            self.root,
        ).continue_plan(task.id)

        completed = self.tracker.get_task(task.id)
        assert completed is not None
        self.assertIn("Plan completed.", resumed)
        self.assertEqual(completed.status, "completed")
        self.assertEqual((self.root / "sample.py").read_text(encoding="utf-8"), "VALUE = 1\n")

    def test_rejected_proposal_is_recorded_before_task_retries(self) -> None:
        task = Task(
            id="edit",
            title="Create sample value",
            description="Create a sample value.",
            required_abilities=["workspace.change"],
            expected_files=["sample.py"],
            acceptance_criteria=["sample.py defines VALUE."],
        )
        self.tracker.add_task(task)
        agent = FakeAgent(self.store, propose_change=True)
        executor = TaskExecutionOrchestrator(
            agent,
            self.tracker,
            create_default_registry(),
            self.store,
            self.root,
        )
        executor.continue_plan(task.id)
        awaiting = self.tracker.get_task(task.id)
        assert awaiting is not None
        proposal_id = awaiting.pending_change_ids[0]

        self.assertIn("Rejected", self.store.reject(proposal_id))
        resumed = executor.continue_plan(task.id)

        retried = self.tracker.get_task(task.id)
        assert retried is not None
        self.assertIn("Paused", resumed)
        self.assertEqual(retried.status, "awaiting_approval")
        self.assertEqual(retried.attempts, 2)
        self.assertEqual(len(agent.executed_tasks), 2)

    def test_failed_tests_fail_the_task_without_claiming_completion(self) -> None:
        task = Task(
            id="tests",
            title="Add tests",
            description="Add tests",
            required_abilities=["tests.run"],
            acceptance_criteria=["Tests pass."],
        )
        self.tracker.add_task(task)
        agent = FakeAgent(self.store)
        executor = TaskExecutionOrchestrator(
            agent,
            self.tracker,
            create_default_registry(),
            self.store,
            self.root,
            test_runner=Mock(return_value="Exit code: 1\nFailure"),
        )

        result = executor.continue_plan(task.id)

        failed = self.tracker.get_task(task.id)
        assert failed is not None
        self.assertEqual(failed.status, "failed")
        self.assertIn("verification failed", result.casefold())
        self.assertIn("Failure", failed.error)
        self.assertEqual(len(agent.executed_tasks), 1)

    def test_failed_verification_blocks_parent_and_does_not_repeat_automatically(self) -> None:
        parent = Task(
            id="parent",
            title="Implement feature",
            description="Implement a feature.",
        )
        child = Task(
            id="child",
            title="Create feature",
            description="Create the feature.",
            parent_task_id="parent",
            acceptance_criteria=["The feature is implemented."],
        )
        self.tracker.add_plan(
            ProjectPlan(
                project_name="Example",
                goal="Implement a feature",
                tasks=[parent, child],
            )
        )
        agent = FakeAgent(self.store, verification_passed=False)
        executor = TaskExecutionOrchestrator(
            agent,
            self.tracker,
            create_default_registry(),
            self.store,
            self.root,
        )

        result = executor.continue_plan(parent.id)

        failed_child = self.tracker.get_task(child.id)
        blocked_parent = self.tracker.get_task(parent.id)
        assert failed_child is not None
        assert blocked_parent is not None
        self.assertEqual(failed_child.status, "failed")
        self.assertEqual(blocked_parent.status, "blocked")
        self.assertIn("/task-history child", result)
        self.assertIn("/task-retry child", result)
        self.assertEqual(agent.executed_tasks, ["child"])

        resumed = executor.continue_plan(parent.id)

        self.assertIn("Plan paused on a failed or blocked task.", resumed)
        self.assertEqual(agent.executed_tasks, ["child"])

    def test_repeated_failure_replans_into_nested_subtasks_and_completes(self) -> None:
        parent = Task(
            id="parent",
            title="Implement feature",
            description="Implement a feature.",
        )
        child = Task(
            id="child",
            title="Create feature",
            description="Create the feature.",
            parent_task_id="parent",
            acceptance_criteria=["The feature is implemented."],
        )
        self.tracker.add_plan(
            ProjectPlan(project_name="Example", goal="Implement a feature", tasks=[parent, child])
        )
        agent = FakeAgent(
            self.store,
            verification_results=[False, False, True],
        )
        replanned: list[str] = []

        def replan(failed_task: Task) -> list[Task]:
            replanned.append(failed_task.id)
            return [
                Task(
                    id=f"{failed_task.id}.s1",
                    title="Implement a smaller part",
                    description="Implement one part of the feature.",
                    parent_task_id=failed_task.id,
                    acceptance_criteria=["The part is implemented."],
                )
            ]

        executor = TaskExecutionOrchestrator(
            agent,
            self.tracker,
            create_default_registry(),
            self.store,
            self.root,
            replanner=replan,
            max_replanning_attempts=1,
        )

        first_result = executor.continue_plan(parent.id)
        self.assertIn("verification failed", first_result.casefold())

        self.tracker.retry(child.id)
        result = executor.continue_plan(parent.id)

        self.assertIn("Plan completed.", result)
        self.assertEqual(replanned, ["child"])
        self.assertEqual(
            agent.executed_tasks,
            ["child", "child", "child.s1"],
        )
        replanned_task = self.tracker.get_task(child.id)
        assert replanned_task is not None
        self.assertEqual(replanned_task.replanning_attempts, 1)


if __name__ == "__main__":
    unittest.main()
