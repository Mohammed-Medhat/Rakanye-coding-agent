import os
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import NamedTuple

os.environ.setdefault("PYDANTIC_AI_NO_BANNER", "1")

from pydantic_ai import Agent

from abilities.registry import AbilityRegistry, create_default_registry
from agent.factory import WORKSPACE_ROOT, create_agent, create_verifier_agent
from agent.orchestrator import AgentOrchestrator, CommandHandler
from agent.tracing import summarize_trace, task_trace
from llm.call_settings import run_agent_sync
from llm.factory import LLMFactory
from planning.complexity_analyzer import ComplexityAnalyzer
from planning.complexity_assessment import PlanningPolicy
from planning.task_decomposer import TaskDecomposer
from planning.task_executor import TaskExecutionOrchestrator
from planning.task_planner import ProjectPlan, Task
from planning.task_tracker import TaskTracker
from repository.scanner import scan_repository
from skills.skill_manager import SkillManager
from tools.agents_md import tracked_files
from tools.changes import ChangeStore

INIT_PROMPT = """Create AGENTS.md at the workspace root for this repository.

Steps:
1. Read the manifest/config files that exist in the file list below (pyproject.toml, requirements.txt, package.json, Makefile, README.md).
2. Read a few key source files to understand the architecture.
3. If CLAUDE.md or AGENTS.md already exist in the list, read them and keep their rules.
4. Propose AGENTS.md with create_file and the full content. Sections: Project overview, Structure, Commands (build/test/run), Code conventions, Rules for agents.

Only state what you verified from files. Do not invent commands.

Tracked files:
{files}
"""


class AppContext(NamedTuple):
    commands: dict[str, CommandHandler]
    tracker: TaskTracker
    change_store: ChangeStore
    agent: Agent
    workspace_root: Path
    complexity_analyzer: ComplexityAnalyzer
    task_executor: TaskExecutionOrchestrator
    task_decomposer: TaskDecomposer
    llm_factory: LLMFactory


def make_commands(
    store: ChangeStore,
    root,
    task_tracker: TaskTracker,
    ability_registry: AbilityRegistry | None = None,
    complexity_analyzer: ComplexityAnalyzer | None = None,
    task_decomposer: TaskDecomposer | None = None,
    task_executor: TaskExecutionOrchestrator | None = None,
    *,
    interactive_init: bool = True,
) -> dict:
    def cmd_init(agent, args: str) -> str:
        if (root / "AGENTS.md").exists() and "--force" not in args:
            return "AGENTS.md already exists. Use /init --force to regenerate."
        files = "\n".join(tracked_files(root)[:200])
        run_agent_sync(
            agent,
            "chat",
            INIT_PROMPT.format(files=files),
        )  # fresh run, no history
        proposal = next((p for p in store.pending.values() if p.path == "AGENTS.md"), None)
        if proposal is None:
            return "The model did not propose AGENTS.md. Try again."
        if not interactive_init:
            return f"Proposed AGENTS.md as {proposal.id}; review the pending change."
        print(store.review())
        answer = input("Apply AGENTS.md? [y/N] ").strip().lower()
        return store.apply(proposal.id) if answer == "y" else store.reject(proposal.id)

    def _ids(args: str) -> list[str]:
        arg = args.strip()
        if arg == "all":
            return list(store.pending)
        if arg:
            return arg.split()
        return list(store.pending) if len(store.pending) == 1 else []

    def cmd_apply(agent, args: str) -> str:
        ids = _ids(args)
        return "\n".join(store.apply(i) for i in ids) if ids else "Usage: /apply <id|all>"

    def cmd_reject(agent, args: str) -> str:
        ids = _ids(args)
        return "\n".join(store.reject(i) for i in ids) if ids else "Usage: /reject <id|all>"

    def cmd_task_history(agent, args: str) -> str:
        task_id = args.strip()
        if not task_id:
            return "Usage: /task-history <task-id>"
        events = task_tracker.task_history(task_id)
        lines = []
        for event in events:
            line = (
                f"{event['created_at']}: {event['previous_status'] or 'new'} -> "
                f"{event['status']}: {event['message']}"
            )
            if event["result"]:
                line += f"\n  Result: {event['result']}"
            if event["error"]:
                line += f"\n  Error: {event['error']}"
            lines.append(line)
        return "\n".join(lines) or "No history recorded."

    def cmd_task_retry(agent, args: str) -> str:
        task_id = args.strip()
        if not task_id:
            return "Usage: /task-retry <task-id>"
        task = task_tracker.retry(task_id)
        return f"Task '{task.id}' queued for retry."

    def cmd_undo(agent, args: str) -> str:
        del agent
        if not args.strip():
            entries = store.undo_entries()[-10:]
            if not entries:
                return "No applied changes can be undone."
            return "\n".join(
                f"{entry['id']} | task={entry.get('task_id') or '-'} | "
                f"{entry['path']} | {entry['timestamp']}"
                for entry in reversed(entries)
            )
        parts = args.split()
        force = "--force" in parts
        selectors = [part for part in parts if part != "--force"]
        if len(selectors) != 1:
            return "Usage: /undo <change_id|task_id|last> [--force]"
        message, task_changes = store.undo(selectors[0], force=force)
        for task_id, change_ids in task_changes.items():
            task_tracker.record_undo(task_id, change_ids)
        return message

    def cmd_trace(agent, args: str) -> str:
        del agent
        task_id = args.strip()
        if not task_id:
            return "Usage: /trace <task_id>"
        return summarize_trace(root, task_id)

    def cmd_scope_approve(agent, args: str) -> str:
        del agent
        task_id = args.strip()
        if not task_id or task_executor is None:
            return "Usage: /scope-approve <task_id>"
        return task_executor.approve_scope(task_id)

    commands = {
        "/init": cmd_init,
        "/changes": lambda agent, args: store.review(),
        "/apply": cmd_apply,
        "/reject": cmd_reject,
        "/tasks": lambda agent, args: task_tracker.progress(),
        "/task-history": cmd_task_history,
        "/task-retry": cmd_task_retry,
        "/undo": cmd_undo,
        "/trace": cmd_trace,
        "/scope-approve": cmd_scope_approve,
    }

    if task_executor:
        def cmd_execute_plan(agent, args: str) -> str:
            task_id = args.strip()
            if not task_id:
                return "Usage: /execute-plan <task-id>"
            return task_executor.continue_plan(task_id)

        commands["/execute-plan"] = cmd_execute_plan

    if ability_registry and complexity_analyzer and task_decomposer:
        def cmd_plan(agent, args: str) -> str:
            request = args.strip()
            if not request:
                return "Usage: /plan <task description>"

            repository_files = scan_repository(root)
            assessment = complexity_analyzer.analyze(
                request,
                repository_files=repository_files,
            )
            required_abilities = ability_registry.infer_required(request)
            missing = ability_registry.missing(required_abilities)
            task = Task(
                id=f"task-{uuid.uuid4().hex[:8]}",
                title=request[:120],
                description=request,
                required_abilities=required_abilities,
                acceptance_criteria=[f"The requested outcome is achieved: {request}."],
                complexity=assessment,
            )

            if missing:
                task.status = "blocked"
                task.error = f"Missing required abilities: {', '.join(missing)}."
                subtasks = []
            elif assessment.decision in {"investigate", "ask_user"}:
                task.status = "blocked"
                task.error = assessment.explanation
                subtasks = []
            elif assessment.decision == "decompose":
                with task_trace(task.id, root):
                    subtasks = task_decomposer.decompose(
                        task,
                        assessment,
                        repository_files=repository_files,
                    )
            else:
                subtasks = []

            plan = ProjectPlan(
                project_name=task.title,
                goal=request,
                tasks=[task, *subtasks],
            )
            task_tracker.add_plan(plan)
            return (
                f"Plan saved ({len(subtasks)} subtask(s)).\n"
                f"Decision: {assessment.decision}; complexity: {assessment.total_score}/30.\n"
                f"Task ID: {task.id}\n"
                f"{assessment.explanation}\n"
                f"Required abilities: {', '.join(required_abilities) or 'none'}."
                + (f"\nBlocked abilities: {', '.join(missing)}." if missing else "")
                + "\nUse /tasks to review progress."
            )

        commands["/plan"] = cmd_plan
    return commands


def build_app_context(
    *,
    skills: SkillManager | None = None,
    workspace_root: Path | None = None,
    agent_factory: Callable[[str, str, SkillManager, ChangeStore], Agent] | None = None,
    llm_factory: LLMFactory | None = None,
    interactive_init: bool = True,
    report_recovery: bool = True,
) -> AppContext:
    model_factory = llm_factory or LLMFactory.from_env()
    model_name = model_factory.model_for("chat")
    base_url = model_factory.config.base_url
    root = workspace_root or WORKSPACE_ROOT
    if skills is None:
        skills = SkillManager(root / "skills")
    store = ChangeStore(root)
    task_tracker = TaskTracker(root / ".agent" / "tasks.sqlite3")
    ability_registry = create_default_registry()
    planning_policy = PlanningPolicy()
    complexity_analyzer = ComplexityAnalyzer(
        root,
        ability_registry,
        planning_policy,
    )
    task_decomposer = TaskDecomposer.from_ollama(
        model_name,
        base_url,
        ability_registry,
        planning_policy,
        llm_factory=model_factory,
    )
    recovered = task_tracker.recover_interrupted()
    if recovered and report_recovery:
        print(f"Recovered {len(recovered)} interrupted or unverified task(s).")
    if agent_factory is None:
        def factory(
            name: str,
            url: str,
            agent_skills: SkillManager,
            change_store: ChangeStore,
        ) -> Agent:
            return create_agent(
                name,
                url,
                agent_skills,
                change_store,
                llm_factory=model_factory,
            )
    else:
        factory = agent_factory
    agent = factory(model_name, base_url, skills, store)
    executor_model_name = model_factory.model_for("executor")
    executor_agent = (
        factory(executor_model_name, base_url, skills, store)
        if executor_model_name != model_name
        else agent
    )
    verifier_agent = (
        create_verifier_agent(
            model_factory.model_for("verifier"),
            base_url,
            store,
            llm_factory=model_factory,
        )
        if agent_factory is None
        else agent
    )
    task_executor = TaskExecutionOrchestrator(
        executor_agent,
        task_tracker,
        ability_registry,
        store,
        root,
        verifier_agent=verifier_agent,
        skills=skills,
        replanner=lambda task: _replan_task(
            task,
            task_tracker,
            task_decomposer,
            complexity_analyzer,
            root,
        ),
        max_replanning_attempts=planning_policy.max_replanning_attempts,
    )
    commands = make_commands(
        store,
        root,
        task_tracker,
        ability_registry,
        complexity_analyzer,
        task_decomposer,
        task_executor,
        interactive_init=interactive_init,
    )
    return AppContext(
        commands,
        task_tracker,
        store,
        agent,
        root,
        complexity_analyzer,
        task_executor,
        task_decomposer,
        model_factory,
    )


def main() -> None:
    model_name = LLMFactory.from_env().model_for("chat")
    skills = SkillManager(WORKSPACE_ROOT / "skills")
    context = build_app_context(skills=skills)
    AgentOrchestrator(
        context.agent,
        model_name,
        context.workspace_root,
        commands=context.commands,
        skills=skills,
        store=context.change_store,
        complexity_analyzer=context.complexity_analyzer,
    ).run()


def _replan_task(
    task: Task,
    tracker: TaskTracker,
    decomposer: TaskDecomposer,
    analyzer: ComplexityAnalyzer,
    workspace_root: Path | None = None,
) -> list[Task]:
    workspace_root = workspace_root or WORKSPACE_ROOT
    files = scan_repository(workspace_root)
    feedback = "\n".join(
        part
        for part in (
            f"Previous result: {task.result}" if task.result else "",
            f"Failure: {task.error}" if task.error else "",
        )
        if part
    )
    request = "\n".join(part for part in (task.title, task.description, feedback) if part)
    assessment = analyzer.analyze(
        request,
        expected_files=task.expected_files,
        acceptance_criteria=task.acceptance_criteria,
        repository_files=files,
    ).model_copy(update={"decision": "decompose"})
    task_for_decomposition = task.model_copy(
        update={"description": "\n".join((task.description, feedback)).strip()}
    )
    return decomposer.decompose(
        task_for_decomposition,
        assessment,
        repository_files=files,
        existing_tasks=tracker.list_tasks(),
    )


if __name__ == "__main__":
    main()