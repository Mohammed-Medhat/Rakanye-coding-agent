import tempfile
import unittest
from pathlib import Path

from planning.task_planner import ProjectPlan, Task
from planning.task_tracker import TaskTracker


class TaskTrackerTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.database_path = Path(self.temp_dir.name) / "tasks.sqlite3"
        self.tracker = TaskTracker(self.database_path)

    def tearDown(self) -> None:
        self.temp_dir.cleanup()

    def test_persists_task_status_attempts_and_history(self) -> None:
        task = Task(id="task-1", title="Inspect", description="Inspect the project")
        self.tracker.add_task(task)
        self.tracker.transition(task.id, "ready", message="Dependencies complete.")
        self.tracker.transition(task.id, "running", message="Starting work.")

        reopened = TaskTracker(self.database_path)
        stored = reopened.get_task(task.id)

        self.assertIsNotNone(stored)
        assert stored is not None
        self.assertEqual(stored.status, "running")
        self.assertEqual(stored.attempts, 1)
        self.assertEqual(len(reopened.task_history(task.id)), 3)

    def test_scheduler_releases_tasks_after_dependencies_complete(self) -> None:
        first = Task(id="first", title="First", description="First task")
        second = Task(
            id="second",
            title="Second",
            description="Depends on the first task",
            dependencies=["first"],
        )
        self.tracker.add_task(first)
        self.tracker.add_task(second)

        self.assertEqual([task.id for task in self.tracker.ready_tasks()], ["first"])
        self.tracker.transition("first", "running", message="Started.")
        self.tracker.transition(
            "first",
            "verifying",
            message="Implementation finished.",
        )
        self.tracker.transition(
            "first",
            "completed",
            message="Acceptance criteria passed.",
        )

        self.assertEqual([task.id for task in self.tracker.ready_tasks()], ["second"])

    def test_plan_is_saved_atomically_and_parent_tasks_are_not_scheduled(self) -> None:
        parent = Task(
            id="parent",
            title="Build feature",
            description="Parent task",
        )
        child = Task(
            id="child",
            title="Inspect code",
            description="First subtask",
            parent_task_id="parent",
        )
        project = ProjectPlan(
            project_name="Example",
            goal="Build a feature",
            tasks=[parent, child],
        )

        self.tracker.add_plan(project)

        self.assertEqual([task.id for task in self.tracker.ready_tasks()], ["child"])
        stored_parent = self.tracker.get_task("parent")
        assert stored_parent is not None
        self.assertEqual(stored_parent.status, "pending")

    def test_recovery_marks_running_task_failed_for_review(self) -> None:
        task = Task(id="interrupted", title="Work", description="Can be interrupted")
        self.tracker.add_task(task)
        self.tracker.transition(task.id, "ready", message="Ready.")
        self.tracker.transition(task.id, "running", message="Started.")

        recovered = self.tracker.recover_interrupted()

        self.assertEqual([item.status for item in recovered], ["failed"])
        stored = self.tracker.get_task(task.id)
        assert stored is not None
        self.assertEqual(stored.status, "failed")
        assert stored.error is not None
        self.assertIn("Interrupted", stored.error)
        history = self.tracker.task_history(task.id)
        self.assertIn("Interrupted", history[-1]["error"])

        self.tracker.retry(task.id)
        retried = self.tracker.get_task(task.id)
        assert retried is not None
        self.assertEqual(retried.status, "pending")
        self.assertEqual(retried.attempts, 0)
        self.assertIsNone(retried.error)

    def test_records_replan_atomically_and_increments_replanning_attempts(self) -> None:
        parent = Task(
            id="parent",
            title="Implement feature",
            description="Implement a feature.",
            status="failed",
            error="Original task failed repeatedly.",
        )
        self.tracker.add_task(parent)
        child = Task(
            id="parent.s1",
            title="Implement a smaller part",
            description="Implement one part of the feature.",
            parent_task_id=parent.id,
            acceptance_criteria=["The part is implemented."],
        )

        updated = self.tracker.record_replan(parent.id, [child])

        self.assertEqual(updated.status, "pending")
        self.assertEqual(updated.replanning_attempts, 1)
        self.assertEqual(self.tracker.get_task(child.id), child)
        history = self.tracker.task_history(parent.id)
        self.assertIn("Re-planned into 1 subtasks", history[-1]["message"])

    def test_bounds_stored_result_and_error_text(self) -> None:
        task = Task(id="task", title="Work", description="Work.")
        self.tracker.add_task(task)
        self.tracker.transition(
            task.id,
            "ready",
            message="Ready.",
        )
        self.tracker.transition(
            task.id,
            "running",
            message="Started.",
            result="r" * 5000,
            error="e" * 3000,
        )

        stored = self.tracker.get_task(task.id)
        assert stored is not None
        self.assertEqual(len(stored.result), 300)
        self.assertNotIn("\n", stored.result)
        self.assertTrue(stored.result.endswith("[truncated]"))
        self.assertEqual(len(stored.error), 2000)
        self.assertTrue(stored.error.endswith("[truncated]"))

    def test_invalid_status_transition_is_rejected(self) -> None:
        task = Task(id="task-1", title="Inspect", description="Inspect the project")
        self.tracker.add_task(task)

        with self.assertRaises(ValueError):
            self.tracker.transition(task.id, "completed", message="Not verified.")


if __name__ == "__main__":
    unittest.main()
