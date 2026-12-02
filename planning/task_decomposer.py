from collections.abc import Callable

from pydantic import BaseModel, Field
from pydantic_ai import Agent, ModelRetry

from abilities.registry import AbilityRegistry
from llm.call_settings import run_agent_sync
from llm.factory import LLMFactory
from planning.complexity_assessment import ComplexityAssessment, PlanningPolicy
from planning.task_planner import Task, TaskPlan


class DecomposedTask(BaseModel):
    id: str
    title: str
    description: str
    dependencies: list[str] = Field(default_factory=list)
    required_abilities: list[str] = Field(default_factory=list)
    expected_files: list[str] = Field(default_factory=list)
    acceptance_criteria: list[str] = Field(default_factory=list)


class DecompositionPlan(BaseModel):
    tasks: list[DecomposedTask] = Field(default_factory=list)


class PlannedStep(BaseModel):
    title: str
    description: str
    expected_files: list[str] = Field(default_factory=list)
    acceptance_criteria: list[str] = Field(default_factory=list)
    needs: list[int] | None = None


class StepPlan(BaseModel):
    steps: list[PlannedStep] = Field(default_factory=list)


def _validate_step_plan(
    plan: StepPlan,
    max_steps: int,
    ability_registry: AbilityRegistry | None = None,
) -> StepPlan:
    if not plan.steps:
        raise ModelRetry("Return at least one concrete implementation step.")
    if len(plan.steps) > max_steps:
        raise ModelRetry(f"Return no more than {max_steps} steps.")
    for index, step in enumerate(plan.steps, start=1):
        if not step.acceptance_criteria:
            raise ModelRetry(f"Step {index} needs at least one acceptance criterion.")
        if ability_registry is not None:
            step_text = " ".join(
                (step.title, step.description, *step.acceptance_criteria)
            )
            abilities = ability_registry.infer_required(step_text)
            if "workspace.change" in abilities and not step.expected_files:
                raise ModelRetry(
                    f"Step {index} edits code: list the files it changes."
                )
    return plan


def _to_decomposition_plan(plan: StepPlan) -> DecompositionPlan:
    tasks = []
    for index, step in enumerate(plan.steps, start=1):
        earlier_needs = list(dict.fromkeys(
            dependency
            for dependency in step.needs or []
            if 1 <= dependency < index
        ))
        if not earlier_needs and index > 1:
            earlier_needs = [index - 1]
        tasks.append(
            DecomposedTask(
                id=f"s{index}",
                title=step.title,
                description=step.description,
                dependencies=[f"s{dependency}" for dependency in earlier_needs],
                expected_files=step.expected_files,
                acceptance_criteria=step.acceptance_criteria,
            )
        )
    return DecompositionPlan(tasks=tasks)


class TaskDecomposer:
    """Generate bounded, structured subtasks and validate them before use."""

    def __init__(
        self,
        planner: Callable[[str], DecompositionPlan],
        ability_registry: AbilityRegistry,
        policy: PlanningPolicy | None = None,
    ) -> None:
        self.planner = planner
        self.ability_registry = ability_registry
        self.policy = policy or PlanningPolicy()
        self.agent: Agent | None = None

    def set_model(self, llm_factory: LLMFactory) -> None:
        if self.agent is None:
            raise RuntimeError("This task decomposer has no replaceable model agent.")
        self.agent.model = llm_factory.create_model("planner")

    @classmethod
    def from_ollama(
        cls,
        model_name: str,
        base_url: str,
        ability_registry: AbilityRegistry,
        policy: PlanningPolicy | None = None,
        *,
        llm_factory: LLMFactory | None = None,
    ) -> "TaskDecomposer":
        planning_policy = policy or PlanningPolicy()
        model_factory = llm_factory or LLMFactory.from_env()
        agent = Agent(
            model_factory.create_model_for_name(model_name, base_url),
            output_type=StepPlan,
            retries=3,
            system_prompt=(
                "Plan the supplied task as concise ordered StepPlan steps. Use supplied paths "
                "and measurable criteria. Represent dependencies as arrays of earlier steps."
            ),
        )

        @agent.output_validator
        def validate_step_plan(plan: StepPlan) -> StepPlan:
            return _validate_step_plan(
                plan,
                planning_policy.max_subtasks,
                ability_registry,
            )

        def plan_steps(prompt: str) -> DecompositionPlan:
            result = run_agent_sync(agent, "planner", prompt).output
            return _to_decomposition_plan(result)

        decomposer = cls(
            plan_steps,
            ability_registry,
            planning_policy,
        )
        decomposer.agent = agent
        return decomposer

    def decompose(
        self,
        parent: Task,
        assessment: ComplexityAssessment,
        *,
        repository_files: list[str] | None = None,
        existing_tasks: list[Task] | None = None,
    ) -> list[Task]:
        if assessment.decision != "decompose":
            raise ValueError("Only tasks assessed for decomposition can be decomposed.")

        known_tasks = {task.id: task for task in existing_tasks or []}
        known_tasks[parent.id] = parent
        files = (repository_files or [])[:30]
        parent_criteria = "\n".join(
            f"- {criterion}" for criterion in parent.acceptance_criteria
        ) or "(none provided)"
        expected_files = ", ".join(parent.expected_files) or "(not specified)"
        prompt = (
            f"Task title: {parent.title}\n"
            f"Description: {parent.description}\n"
            f"Parent acceptance criteria:\n{parent_criteria}\n"
            f"Parent expected files: {expected_files}\n"
            f"Relevant files:\n{chr(10).join(files) or '(not provided)'}\n"
            f"Create the fewest useful ordered StepPlan steps (usually 3-6, maximum "
            f"{self.policy.max_subtasks}). Cover every parent requirement across the steps. "
            "Preserve existing behavior unless a requirement changes it. "
            "Give each step one objective, relevant supplied "
            "files, and one short measurable acceptance criterion. Use a short title and "
            "one-sentence description. needs contains earlier 1-based step indexes, "
            "such as [1]; omit it to use the previous step as dependency."
        )

        decomposition = self.planner(prompt)
        if not decomposition.tasks:
            raise ValueError("The planner returned no subtasks.")
        if len(decomposition.tasks) > self.policy.max_subtasks:
            raise ValueError(
                f"The planner returned more than {self.policy.max_subtasks} subtasks."
            )

        local_ids = {generated.id for generated in decomposition.tasks}
        if len(local_ids) != len(decomposition.tasks):
            raise ValueError("The planner returned duplicate task IDs.")
        namespaced_ids = {
            generated.id: f"{parent.id}.{generated.id}"
            for generated in decomposition.tasks
        }

        children = []
        for generated in decomposition.tasks:
            child_id = namespaced_ids[generated.id]
            if child_id in known_tasks:
                raise ValueError(f"Duplicate task ID in decomposition: {child_id}.")
            if not generated.acceptance_criteria:
                raise ValueError(
                    f"Subtask '{generated.id}' needs acceptance criteria."
                )
            if parent.id in generated.dependencies:
                raise ValueError(
                    f"Subtask '{generated.id}' cannot depend on its parent task."
                )

            task_text = " ".join(
                [generated.title, generated.description, *generated.acceptance_criteria]
            )
            required_abilities = sorted(
                set(generated.required_abilities)
                | set(self.ability_registry.infer_required(task_text))
            )
            dependencies = [
                namespaced_ids.get(dependency, dependency)
                for dependency in generated.dependencies
            ]
            missing = self.ability_registry.missing(required_abilities)
            child = Task(
                **generated.model_dump(
                    exclude={"id", "dependencies", "required_abilities"}
                ),
                id=child_id,
                dependencies=dependencies,
                parent_task_id=parent.id,
                required_abilities=required_abilities,
                status="blocked" if missing else "pending",
                error=(
                    f"Missing required abilities: {', '.join(missing)}."
                    if missing
                    else None
                ),
            )
            children.append(child)

        combined_tasks = list(known_tasks.values()) + children
        TaskPlan(combined_tasks, self.policy).validate()
        return children
