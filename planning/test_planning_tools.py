from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from abilities.registry import create_default_registry
from main import _replan_task, make_commands
from planning.complexity_analyzer import ComplexityAnalyzer
from planning.complexity_assessment import ComplexityAssessment, PlanningPolicy
from planning.task_decomposer import (
    DecomposedTask,
    DecompositionPlan,
    PlannedStep,
    StepPlan,
    TaskDecomposer,
    _to_decomposition_plan,
    _validate_step_plan,
)
from planning.task_planner import Task
from planning.task_tracker import TaskTracker
from pydantic_ai import ModelRetry
from tools.changes import ChangeStore


class StubTaskExecutor:
    def continue_plan(self, task_id: str) -> str:
        return f"Started plan {task_id}."


class AbilityRegistryTests(unittest.TestCase):
    def test_infers_available_and_unavailable_abilities(self) -> None:
        registry = create_default_registry()

        required = registry.infer_required("Search the web and edit a file")

        self.assertIn("web.search", required)
        self.assertIn("workspace.change", required)
        self.assertIn("web.search", registry.missing(required))
        self.assertNotIn("workspace.change", registry.missing(required))


class ComplexityAnalyzerTests(unittest.TestCase):
    def setUp(self) -> None:
        self.registry = create_default_registry()
        self.analyzer = ComplexityAnalyzer(
            repository_root=Path("."),
            ability_registry=self.registry,
        )

    def test_simple_scoped_task_is_recommended_for_execution(self) -> None:
        assessment = self.analyzer.analyze(
            "Fix typo in src/calculator.py",
            expected_files=["src/calculator.py"],
            acceptance_criteria=["The typo is corrected."],
            repository_files=["src/calculator.py", "tests/test_calculator.py"],
        )

        self.assertEqual(assessment.decision, "execute")
        self.assertEqual(assessment.scope, 1)
        self.assertLessEqual(assessment.total_score, 15)

    def test_broad_cross_component_task_is_recommended_for_decomposition(self) -> None:
        assessment = self.analyzer.analyze(
            "Refactor the entire application to microservices, migrate the database, "
            "add authentication, and update API tests.",
            repository_files=[
                "api/routes.py",
                "database/schema.py",
                "auth/tokens.py",
                "tests/test_api.py",
            ],
        )

        self.assertEqual(assessment.decision, "decompose")
        self.assertGreater(assessment.total_score, 15)

    def test_multi_operation_fastapi_chat_request_is_recommended_for_decomposition(self) -> None:
        assessment = self.analyzer.analyze(
            "make a FastAPI app that stores tasks in a local SQLite database with "
            "Pydantic validation: create, list, mark done, delete a task, plus pytest tests",
            repository_files=["main.py", "tests/test_main.py"],
        )

        self.assertEqual(assessment.decision, "decompose")


class TaskDecomposerTests(unittest.TestCase):
    def test_step_plan_generates_ordered_dependencies_and_ignores_forward_needs(self) -> None:
        plan = StepPlan(
            steps=[
                PlannedStep(
                    title="Inspect",
                    description="Inspect the project.",
                    acceptance_criteria=["The relevant files are identified."],
                ),
                PlannedStep(
                    title="Implement",
                    description="Implement the change.",
                    needs=[1, 2, 9, 1],
                    acceptance_criteria=["The change is implemented."],
                ),
                PlannedStep(
                    title="Verify",
                    description="Verify the change.",
                    needs=[99],
                    acceptance_criteria=["The change passes its checks."],
                ),
            ]
        )

        decomposition = _to_decomposition_plan(plan)

        self.assertEqual([task.id for task in decomposition.tasks], ["s1", "s2", "s3"])
        self.assertEqual(decomposition.tasks[0].dependencies, [])
        self.assertEqual(decomposition.tasks[1].dependencies, ["s1"])
        self.assertEqual(decomposition.tasks[2].dependencies, ["s2"])

    def test_step_plan_output_validation_retries_invalid_plans(self) -> None:
        with self.assertRaises(ModelRetry):
            _validate_step_plan(StepPlan(), max_steps=2)
        with self.assertRaises(ModelRetry):
            _validate_step_plan(
                StepPlan(
                    steps=[
                        PlannedStep(title="One", description="One"),
                        PlannedStep(title="Two", description="Two"),
                        PlannedStep(title="Three", description="Three"),
                    ]
                ),
                max_steps=2,
            )
        with self.assertRaises(ModelRetry):
            _validate_step_plan(
                StepPlan(
                    steps=[PlannedStep(title="One", description="One")]
                ),
                max_steps=2,
            )

    def test_change_step_without_expected_files_is_rejected_with_file_feedback(self) -> None:
        step = PlannedStep(
            title="Implement input validation",
            description="Add validation to calculator.py.",
            acceptance_criteria=["Invalid numbers are rejected."],
        )
        with self.assertRaisesRegex(ModelRetry, "Step 1 edits code: list the files it changes"):
            _validate_step_plan(
                StepPlan(steps=[step]),
                max_steps=3,
                ability_registry=create_default_registry(),
            )

        valid = step.model_copy(update={"expected_files": ["calculator.py"]})
        self.assertEqual(
            _validate_step_plan(
                StepPlan(steps=[valid]),
                max_steps=3,
                ability_registry=create_default_registry(),
            ),
            StepPlan(steps=[valid]),
        )

    def test_custom_decomposition_plan_is_preserved_and_ids_are_namespaced(self) -> None:
        first = DecomposedTask(
            id="inspect",
            title="Inspect calculator",
            description="Read calculator.py.",
            acceptance_criteria=["Current behavior is identified."],
        )
        second = DecomposedTask(
            id="change",
            title="Implement validation",
            description="Add validation to calculator.py.",
            dependencies=["inspect"],
            acceptance_criteria=["Invalid inputs are rejected."],
        )
        decomposer = TaskDecomposer(
            lambda _: DecompositionPlan(tasks=[first, second]),
            create_default_registry(),
        )
        parent = Task(
            id="parent",
            title="Improve calculator",
            description="Improve the calculator.",
        )
        assessment = ComplexityAssessment(
            scope=4,
            dependencies=4,
            reasoning=3,
            uncertainty=2,
            novelty=2,
            verification=3,
            explanation="Large task.",
            decision="decompose",
        )

        children = decomposer.decompose(parent, assessment)

        self.assertEqual([task.id for task in children], ["parent.inspect", "parent.change"])
        self.assertEqual(children[1].dependencies, ["parent.inspect"])

    def test_infers_abilities_for_generated_subtasks(self) -> None:
        generated_tasks = [
            DecomposedTask(
                id="implement-validation",
                title="Implement input validation",
                description="Add validation to calculator.py.",
                acceptance_criteria=["Invalid numeric input is rejected."],
            ),
            DecomposedTask(
                id="update-docs",
                title="Update README usage",
                description="Document accepted calculator input.",
                acceptance_criteria=["README describes supported input."],
            ),
            DecomposedTask(
                id="run-tests",
                title="Run unit tests",
                description="Verify all unit tests pass.",
                acceptance_criteria=["The unit test suite passes."],
            ),
            DecomposedTask(
                id="read-code",
                title="Read calculator.py",
                description="Inspect the calculator implementation.",
                acceptance_criteria=["Current behavior is documented."],
            ),
        ]
        decomposer = TaskDecomposer(
            lambda _: DecompositionPlan(tasks=generated_tasks),
            create_default_registry(),
            PlanningPolicy(),
        )
        parent = Task(
            id="parent",
            title="Refactor calculator",
            description="Refactor the calculator.",
        )
        assessment = ComplexityAssessment(
            scope=4,
            dependencies=4,
            reasoning=3,
            uncertainty=2,
            novelty=2,
            verification=3,
            explanation="Large task.",
            decision="decompose",
        )

        children = decomposer.decompose(parent, assessment)
        abilities_by_id = {
            task.id: task.required_abilities for task in children
        }

        self.assertIn("workspace.change", abilities_by_id["parent.implement-validation"])
        self.assertIn("workspace.change", abilities_by_id["parent.update-docs"])
        self.assertIn("tests.run", abilities_by_id["parent.run-tests"])
        self.assertIn("workspace.read", abilities_by_id["parent.read-code"])

    def test_unknown_ability_blocks_subtask_and_parent_is_assigned(self) -> None:
        child = DecomposedTask(
            id="search-docs",
            title="Search documentation",
            description="Find current online documentation",
            required_abilities=["web.search"],
            acceptance_criteria=["Relevant documentation is identified."],
        )
        fake_planner = lambda _: DecompositionPlan(tasks=[child])
        decomposer = TaskDecomposer(
            fake_planner,
            create_default_registry(),
            PlanningPolicy(),
        )
        parent = Task(
            id="parent",
            title="Build feature",
            description="Build a feature",
        )
        assessment = ComplexityAssessment(
            scope=4,
            dependencies=4,
            reasoning=3,
            uncertainty=2,
            novelty=2,
            verification=3,
            explanation="Large task.",
            decision="decompose",
        )

        children = decomposer.decompose(parent, assessment)

        self.assertEqual(len(children), 1)
        self.assertEqual(children[0].id, "parent.search-docs")
        self.assertEqual(children[0].parent_task_id, parent.id)
        self.assertEqual(children[0].status, "blocked")
        assert children[0].error is not None
        self.assertIn("web.search", children[0].error)


class TaskReplanningTests(unittest.TestCase):
    def test_replanning_reanalyzes_failure_and_sends_context_to_step_planner(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            subprocess.run(["git", "init", "-q"], cwd=root, check=True)
            registry = create_default_registry()
            policy = PlanningPolicy()
            analyzer = ComplexityAnalyzer(root, registry, policy)
            prompts: list[str] = []
            decomposer = TaskDecomposer(
                lambda prompt: (
                    prompts.append(prompt)
                    or DecompositionPlan(
                        tasks=[
                            DecomposedTask(
                                id="smaller-step",
                                title="Implement a smaller part",
                                description="Implement one part.",
                                acceptance_criteria=["The part is implemented."],
                            )
                        ]
                    )
                ),
                registry,
                policy,
            )
            tracker = TaskTracker(root / ".agent" / "tasks.sqlite3")
            task = Task(
                id="parent",
                title="Implement feature",
                description="Implement the full feature.",
                acceptance_criteria=["The feature is implemented."],
                status="failed",
                result="The first attempt could not complete the task.",
                error="The implementation depended on an unavailable field.",
            )
            tracker.add_task(task)

            with patch("main.WORKSPACE_ROOT", root):
                children = _replan_task(task, tracker, decomposer, analyzer)

            self.assertIn("unavailable field", prompts[0])
            self.assertIn("The feature is implemented.", prompts[0])
            self.assertIn(
                "Cover every parent requirement across the steps.",
                prompts[0],
            )
            self.assertEqual(children[0].id, "parent.smaller-step")
            self.assertEqual(children[0].parent_task_id, task.id)


class PlanCommandTests(unittest.TestCase):
    def test_plan_command_analyzes_and_tracks_a_small_request(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            subprocess.run(["git", "init", "-q"], cwd=root, check=True)
            registry = create_default_registry()
            policy = PlanningPolicy()
            analyzer = ComplexityAnalyzer(root, registry, policy)
            decomposer = TaskDecomposer(
                lambda _: DecompositionPlan(),
                registry,
                policy,
            )
            tracker = TaskTracker(root / ".agent" / "tasks.sqlite3")
            commands = make_commands(
                ChangeStore(root),
                root,
                tracker,
                registry,
                analyzer,
                decomposer,
                StubTaskExecutor(),
            )

            response = commands["/plan"](None, "Fix typo in src/calculator.py")

            self.assertIn("Decision: execute", response)
            self.assertIn("Task ID: task-", response)
            self.assertEqual(len(tracker.list_tasks()), 1)
            self.assertTrue(tracker.list_tasks()[0].acceptance_criteria)
            self.assertIn("[READY]", tracker.progress())
            self.assertIn(
                "Started plan",
                commands["/execute-plan"](None, tracker.list_tasks()[0].id),
            )


if __name__ == "__main__":
    unittest.main()
