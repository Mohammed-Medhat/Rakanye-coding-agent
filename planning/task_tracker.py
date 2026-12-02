from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

from planning.task_planner import ProjectPlan, Task, TaskPlan, TaskStatus
from planning.task_repository import TaskRepository

_MAX_RESULT_LENGTH = 300
_MAX_ERROR_LENGTH = 2000


def _bounded_text(value: str, limit: int) -> str:
    if len(value) <= limit:
        return value
    marker = " [truncated]"
    return value[: limit - len(marker)] + marker


ALLOWED_TRANSITIONS: dict[TaskStatus, set[TaskStatus]] = {
    "pending": {"ready", "blocked", "failed"},
    "ready": {"pending", "running", "awaiting_approval", "blocked"},
    "running": {"awaiting_approval", "verifying", "failed", "blocked"},
    "awaiting_approval": {"ready", "verifying", "failed", "blocked"},
    "verifying": {"running", "completed", "failed", "blocked"},
    "completed": {"pending"},
    "blocked": {"pending", "ready"},
    "failed": {"pending", "ready"},
}


class TaskTracker:
    """Manage task status, dependencies, progress, and restart recovery."""

    def __init__(self, database_path: Path) -> None:
        self.repository = TaskRepository(database_path)

    def add_task(self, task: Task) -> Task:
        if self.repository.get(task.id) is not None:
            raise ValueError(f"Task '{task.id}' already exists.")
        self.repository.save(task, message="Task created.")
        return task

    def add_plan(self, project_plan: ProjectPlan) -> list[Task]:
        plan = TaskPlan(project_plan.tasks)
        plan.validate()
        existing_ids = {task.id for task in self.repository.list()}
        duplicate_ids = existing_ids.intersection(task.id for task in project_plan.tasks)
        if duplicate_ids:
            raise ValueError(
                f"Task IDs already exist: {', '.join(sorted(duplicate_ids))}."
            )
        self.repository.save_many(
            project_plan.tasks,
            message=f"Added from plan: {project_plan.project_name}.",
        )
        return list(project_plan.tasks)

    def record_replan(self, task_id: str, children: list[Task]) -> Task:
        parent = self.repository.get(task_id)
        if parent is None:
            raise ValueError(f"Task '{task_id}' does not exist.")
        if parent.status not in {"failed", "blocked"}:
            raise ValueError(
                f"Only failed or blocked tasks can be re-planned; "
                f"'{task_id}' is {parent.status}."
            )
        if not children:
            raise ValueError("A re-plan must contain at least one subtask.")
        if any(child.parent_task_id != task_id for child in children):
            raise ValueError("Every re-planned subtask must belong to the target task.")

        all_tasks = self.repository.list()
        existing_ids = {task.id for task in all_tasks}
        duplicate_ids = existing_ids.intersection(child.id for child in children)
        if duplicate_ids:
            raise ValueError(
                f"Re-planned task IDs already exist: {', '.join(sorted(duplicate_ids))}."
            )
        TaskPlan(all_tasks + children).validate()

        previous_status = parent.status
        parent.status = "pending"
        parent.replanning_attempts += 1
        parent.result = f"Re-planned into {len(children)} subtasks after repeated failure."
        parent.error = None
        parent.pending_change_ids = []
        parent.updated_at = datetime.now(timezone.utc)
        self.repository.save_replan(
            parent,
            children,
            previous_status=previous_status,
            message=parent.result,
        )
        return parent

    def get_task(self, task_id: str) -> Task | None:
        return self.repository.get(task_id)

    def list_tasks(self) -> list[Task]:
        return self.repository.list()

    def task_history(self, task_id: str) -> list[dict[str, object]]:
        if self.repository.get(task_id) is None:
            raise ValueError(f"Task '{task_id}' does not exist.")
        return self.repository.events(task_id)

    def transition(
        self,
        task_id: str,
        status: TaskStatus,
        *,
        message: str,
        result: str | None = None,
        error: str | None = None,
        pending_change_ids: list[str] | None = None,
        reset_attempts: bool = False,
    ) -> Task:
        task = self.repository.get(task_id)
        if task is None:
            raise ValueError(f"Task '{task_id}' does not exist.")
        if status not in ALLOWED_TRANSITIONS[task.status]:
            raise ValueError(
                f"Invalid task transition: {task.status} -> {status} for '{task_id}'."
            )

        previous_status = task.status
        task.status = status
        task.updated_at = datetime.now(timezone.utc)
        if status in {"pending", "running"}:
            task.error = None
            task.result = None
        if pending_change_ids is not None:
            task.pending_change_ids = pending_change_ids
        elif status in {"pending", "completed"}:
            task.pending_change_ids = []
        if status == "running":
            task.attempts += 1
        if reset_attempts:
            task.attempts = 0
            task.thinking_escalations = 0
        if result is not None:
            task.result = _bounded_text(
                " ".join(result.split()),
                _MAX_RESULT_LENGTH,
            )
        if error is not None:
            task.error = _bounded_text(error, _MAX_ERROR_LENGTH)

        self.repository.save(
            task,
            previous_status=previous_status,
            message=message,
        )
        return task

    def annotate(self, task_id: str, *, message: str, error: str) -> Task:
        task = self.repository.get(task_id)
        if task is None:
            raise ValueError(f"Task '{task_id}' does not exist.")
        task.error = _bounded_text(error, _MAX_ERROR_LENGTH)
        task.updated_at = datetime.now(timezone.utc)
        self.repository.save(
            task,
            previous_status=task.status,
            message=message,
        )
        return task

    def set_expected_files(
        self,
        task_id: str,
        paths: list[str],
        *,
        scope_approved: bool = False,
        message: str = "Task scope updated.",
    ) -> Task:
        task = self.repository.get(task_id)
        if task is None:
            raise ValueError(f"Task '{task_id}' does not exist.")
        task.expected_files = list(dict.fromkeys(paths))
        if scope_approved:
            task.scope_approved = True
        task.scope_approval_requested = task.scope_approval_requested or scope_approved
        task.updated_at = datetime.now(timezone.utc)
        self.repository.save(
            task,
            previous_status=task.status,
            message=message,
        )
        return task

    def request_scope_approval(self, task_id: str, paths: list[str]) -> Task:
        task = self.repository.get(task_id)
        if task is None:
            raise ValueError(f"Task '{task_id}' does not exist.")
        task.scope_approval_requested = True
        task.updated_at = datetime.now(timezone.utc)
        self.repository.save(
            task,
            previous_status=task.status,
            message=f"Scope approval requested for: {', '.join(paths)}.",
        )
        return task

    def record_undo(self, task_id: str, change_ids: list[str]) -> Task:
        task = self.repository.get(task_id)
        if task is None:
            raise ValueError(f"Task '{task_id}' does not exist.")
        message = f"Undid applied change(s): {', '.join(change_ids)}."
        if task.status == "completed":
            return self.transition(
                task_id,
                "pending",
                message=message + " Task returned to pending.",
            )
        return self.annotate(
            task_id,
            message=message,
            error="Applied workspace changes were undone.",
        )

    def mark_thinking_escalation(self, task_id: str) -> Task:
        task = self.repository.get(task_id)
        if task is None:
            raise ValueError(f"Task '{task_id}' does not exist.")
        if task.thinking_escalations >= 1:
            raise ValueError(f"Task '{task_id}' already used its thinking escalation.")
        task.thinking_escalations += 1
        task.updated_at = datetime.now(timezone.utc)
        self.repository.save(
            task,
            previous_status=task.status,
            message="Escalated one executor retry to higher reasoning.",
        )
        return task

    def complete_container(self, task_id: str) -> Task:
        task = self.repository.get(task_id)
        if task is None:
            raise ValueError(f"Task '{task_id}' does not exist.")
        children = [
            item for item in self.repository.list()
            if item.parent_task_id == task_id
        ]
        if not children or any(child.status != "completed" for child in children):
            raise ValueError(
                f"Task '{task_id}' can be completed only after all subtasks complete."
            )
        if task.status not in {"pending", "ready", "blocked"}:
            raise ValueError(
                f"Container task '{task_id}' cannot be completed from {task.status}."
            )

        previous_status = task.status
        task.status = "completed"
        task.result = f"All {len(children)} subtasks completed."
        task.error = None
        task.pending_change_ids = []
        task.updated_at = datetime.now(timezone.utc)
        self.repository.save(
            task,
            previous_status=previous_status,
            message=task.result,
        )
        return task

    def ready_tasks(self, task_ids: set[str] | None = None) -> list[Task]:
        all_tasks = self.repository.list()
        tasks = [
            task for task in all_tasks
            if task_ids is None or task.id in task_ids
        ]
        completed_ids = {
            task.id for task in all_tasks if task.status == "completed"
        }
        parent_ids = {
            task.parent_task_id
            for task in all_tasks
            if task.parent_task_id is not None
        }

        for task in tasks:
            dependencies_complete = all(
                dependency in completed_ids for dependency in task.dependencies
            )
            if (
                task.status == "pending"
                and task.id not in parent_ids
                and dependencies_complete
            ):
                self.transition(
                    task.id,
                    "ready",
                    message="All dependencies are complete.",
                )

        return [
            task
            for task in self.repository.list()
            if (task_ids is None or task.id in task_ids)
            and task.status == "ready"
            and task.id not in parent_ids
        ]

    def retry(self, task_id: str) -> Task:
        task = self.repository.get(task_id)
        if task is None:
            raise ValueError(f"Task '{task_id}' does not exist.")
        if task.status not in {"failed", "blocked"}:
            raise ValueError(
                f"Only failed or blocked tasks can be retried; '{task_id}' is {task.status}."
            )
        return self.transition(
            task_id,
            "pending",
            message="Task queued for retry; execution attempt budget reset.",
            reset_attempts=True,
        )

    def recover_interrupted(self) -> list[Task]:
        """Mark interrupted work as failed; leave verification for explicit review."""
        recovered = []
        for task in self.repository.list():
            if task.status == "running":
                recovered.append(
                    self.transition(
                        task.id,
                        "failed",
                        message="Agent stopped while this task was running.",
                        error="Interrupted; inspect the result before retrying.",
                    )
                )
            elif task.status == "verifying":
                if task.error is None:
                    task.error = "Interrupted during verification; verify before completion."
                    task.updated_at = datetime.now(timezone.utc)
                    self.repository.save(
                        task,
                        previous_status="verifying",
                        message="Agent restarted; verification is still required.",
                    )
                recovered.append(task)
        return recovered

    def progress(self) -> str:
        self.ready_tasks()
        tasks = self.repository.list()
        if not tasks:
            return "No tasks are being tracked."

        counts = Counter(task.status for task in tasks)
        completed = counts["completed"]
        lines = [f"Progress: {completed}/{len(tasks)} tasks completed."]
        lines.extend(
            f"{status.replace('_', ' ').upper()}: {count}"
            for status, count in sorted(counts.items())
        )
        for task in tasks:
            lines.append(f"- [{task.status.upper()}] {task.id}: {task.title}")
        return "\n".join(lines)
