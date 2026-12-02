from collections import Counter
from datetime import datetime, timezone
from typing import Literal

from pydantic import BaseModel, Field

from planning.complexity_assessment import (
    ComplexityAssessment,
    Decision,
    PlanningPolicy,
)

TaskStatus = Literal[
    "pending",
    "ready",
    "running",
    "awaiting_approval",
    "verifying",
    "completed",
    "blocked",
    "failed",
]


class Task(BaseModel):
    id: str = Field(min_length=1)
    title: str = Field(min_length=1)
    description: str = Field(min_length=1)

    parent_task_id: str | None = None

    required_abilities: list[str] = Field(default_factory=list)
    dependencies: list[str] = Field(default_factory=list)

    expected_files: list[str] = Field(default_factory=list)
    scope_approved: bool = False
    scope_approval_requested: bool = False
    acceptance_criteria: list[str] = Field(default_factory=list)
    pending_change_ids: list[str] = Field(default_factory=list)

    complexity: ComplexityAssessment | None = None

    status: TaskStatus = "pending"
    attempts: int = Field(default=0, ge=0)
    replanning_attempts: int = Field(default=0, ge=0)
    thinking_escalations: int = Field(default=0, ge=0)
    result: str | None = None
    error: str | None = None
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    updated_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))


class ProjectPlan(BaseModel):
    project_name: str
    goal: str
    tasks: list[Task] = Field(default_factory=list)


class TaskPlan:
    def __init__(
        self,
        tasks: list[Task] | None = None,
        policy: PlanningPolicy | None = None,
    ) -> None:
        self.tasks = list(tasks or [])
        self.policy = policy or PlanningPolicy()

    def add(self, task: Task) -> None:
        if any(existing.id == task.id for existing in self.tasks):
            raise ValueError(f"Duplicate task id: {task.id}")
        self.tasks.append(task)

    def validate(self) -> None:
        task_ids = {task.id for task in self.tasks}
        if len(task_ids) != len(self.tasks):
            raise ValueError("Task IDs must be unique.")

        for task in self.tasks:
            if task.parent_task_id and task.parent_task_id not in task_ids:
                raise ValueError(
                    f"Task '{task.id}' references unknown parent '{task.parent_task_id}'."
                )
            for dependency in task.dependencies:
                if dependency not in task_ids:
                    raise ValueError(
                        f"Task '{task.id}' references unknown dependency '{dependency}'."
                    )
                if dependency == task.id:
                    raise ValueError(f"Task '{task.id}' cannot depend on itself.")

        by_id = {task.id: task for task in self.tasks}
        child_counts = Counter(
            task.parent_task_id for task in self.tasks if task.parent_task_id is not None
        )
        for parent_id, child_count in child_counts.items():
            if child_count > self.policy.max_subtasks:
                raise ValueError(
                    f"Task '{parent_id}' exceeds the maximum of "
                    f"{self.policy.max_subtasks} subtasks."
                )

        completed: set[str] = set()
        visiting: set[str] = set()

        def visit(task_id: str) -> None:
            if task_id in completed:
                return
            if task_id in visiting:
                raise ValueError(f"Task dependencies contain a cycle at '{task_id}'.")
            visiting.add(task_id)
            for dependency in by_id[task_id].dependencies:
                visit(dependency)
            visiting.remove(task_id)
            completed.add(task_id)

        for task_id in by_id:
            visit(task_id)

        for task in self.tasks:
            depth = 0
            parent_id = task.parent_task_id
            visited_parents: set[str] = set()
            while parent_id is not None:
                if parent_id in visited_parents or parent_id == task.id:
                    raise ValueError(f"Task parents contain a cycle at '{parent_id}'.")
                visited_parents.add(parent_id)
                depth += 1
                if depth > self.policy.max_decomposition_depth:
                    raise ValueError(
                        f"Task '{task.id}' exceeds the maximum decomposition depth "
                        f"of {self.policy.max_decomposition_depth}."
                    )
                parent_id = by_id[parent_id].parent_task_id

    def recommended_decision(self, task: Task) -> Decision:
        if task.complexity is None:
            return "investigate"
        return self.policy.recommend(task.complexity, len(task.expected_files))

    def ready_tasks(self) -> list[Task]:
        completed = {task.id for task in self.tasks if task.status == "completed"}
        return [
            task
            for task in self.tasks
            if task.status in {"pending", "ready"}
            and all(dependency in completed for dependency in task.dependencies)
        ]
