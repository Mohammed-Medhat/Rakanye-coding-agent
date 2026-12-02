import importlib.util
import re
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path
from collections.abc import Callable
from typing import Protocol

from pydantic import BaseModel, Field
from pydantic_ai import Agent
from pydantic_ai.exceptions import AgentRunError, UserError

from abilities.registry import AbilityRegistry
from agent.tracing import append_trace, task_trace
from llm.call_settings import (
    EXECUTOR_ESCALATION_SETTINGS,
    ModelOutputLimitError,
    run_agent_sync,
)
from reliability_config import AUTO_APPLY, GATE_RETRIES
from planning.task_planner import Task, TaskPlan
from planning.task_tracker import TaskTracker
from safety.permissions import WorkspacePermissions
from skills.skill_manager import SkillManager
from tools.agents_md import load_instruction_context
from tools.changes import ChangeStore
from tools.filesystem import _validate_source
from tools.testing import run_python_tests
from repository.scanner import scan_repository

class AcceptanceCheck(BaseModel):
    criterion_number: int = Field(ge=1)
    passed: bool
    evidence: str


class VerificationReport(BaseModel):
    checks: list[AcceptanceCheck] = Field(default_factory=list)
    summary: str


class TestRunner(Protocol):
    def __call__(self, workspace_root: Path, command: str) -> str: ...


def _prompt_text(value: str, limit: int) -> str:
    if len(value) <= limit:
        return value
    marker = "\n[truncated]"
    return value[: limit - len(marker)] + marker


@dataclass
class GateResult:
    passed: bool
    outputs: list[str]
    failing_check: str | None = None
    failure_output: str | None = None
    executed_checks: set[str] = field(default_factory=set)

    @property
    def summary(self) -> str:
        return " | ".join(self.outputs)


class TaskExecutionOrchestrator:
    """Execute tracked tasks in dependency order and pause for human approval."""

    def __init__(
        self,
        agent: Agent,
        tracker: TaskTracker,
        ability_registry: AbilityRegistry,
        change_store: ChangeStore,
        workspace_root: Path,
        *,
        skills: SkillManager | None = None,
        test_command: str = "python -m unittest discover",
        test_runner: TestRunner = run_python_tests,
        verifier_agent: Agent | None = None,
        max_attempts: int = 3,
        replanner: Callable[[Task], list[Task]] | None = None,
        max_replanning_attempts: int = 0,
    ) -> None:
        if max_attempts < 1:
            raise ValueError("max_attempts must be at least one.")
        if max_replanning_attempts < 0:
            raise ValueError("max_replanning_attempts cannot be negative.")
        self.agent = agent
        self.verifier_agent = verifier_agent or agent
        self.tracker = tracker
        self.ability_registry = ability_registry
        self.change_store = change_store
        self.workspace_root = workspace_root.resolve()
        self.permissions = WorkspacePermissions(self.workspace_root)
        self.skills = skills
        self.test_command = test_command
        self.test_runner = test_runner
        self.max_attempts = max_attempts
        self.replanner = replanner
        self.max_replanning_attempts = max_replanning_attempts
        self.auto_apply = AUTO_APPLY
        self.gate_results: dict[str, GateResult] = {}
        self.task_diffs: dict[str, str] = {}
        self._final_suite_roots: set[str] = set()

    def select_next_task(self, root_task_id: str) -> Task | None:
        task_ids = self._plan_task_ids(root_task_id)
        return next(
            iter(self.tracker.ready_tasks(task_ids)),
            None,
        )

    def check_prerequisites(self, task: Task) -> str | None:
        missing = self.ability_registry.missing(task.required_abilities)
        if missing:
            return f"Missing required abilities: {', '.join(missing)}."
        if not task.acceptance_criteria:
            return "Task has no acceptance criteria; add criteria before execution."
        if len(task.acceptance_criteria) != len(set(task.acceptance_criteria)):
            return "Task acceptance criteria must be unique."
        for dependency in task.dependencies:
            prerequisite = self.tracker.get_task(dependency)
            if prerequisite is None or prerequisite.status != "completed":
                return f"Dependency '{dependency}' is not completed."
        for expected_file in task.expected_files:
            path = self.permissions.resolve(expected_file)
            if not self.permissions.contains(path) or self.permissions.is_blocked(path):
                return f"Expected file is outside permitted workspace paths: {expected_file}."
        if (
            "workspace.change" in task.required_abilities
            and not task.expected_files
        ):
            candidates = self._infer_expected_files(task)
            if candidates:
                updated = self.tracker.set_expected_files(
                    task.id,
                    candidates,
                    message=(
                        "Inferred expected files from task title/description: "
                        + ", ".join(candidates)
                    ),
                )
                task.expected_files = updated.expected_files
        return None

    def _infer_expected_files(self, task: Task) -> list[str]:
        try:
            repository_files = scan_repository(self.workspace_root)
        except RuntimeError:
            return []
        mentioned = " ".join((task.title, task.description)).replace("\\", "/").casefold()
        candidates: list[str] = []
        for relative in repository_files:
            normalized = Path(relative.replace("\\", "/")).as_posix()
            candidate_path = self.permissions.resolve(normalized)
            if not candidate_path.is_file():
                continue
            basename = Path(normalized).name.casefold()
            normalized_casefolded = normalized.casefold()
            if (
                re.search(rf"(?<![\w.-]){re.escape(basename)}(?![\w.-])", mentioned)
                or normalized_casefolded in mentioned
            ):
                candidates.append(normalized)
        return sorted(set(candidates), key=str.casefold)

    def approve_scope(self, task_id: str) -> str:
        task = self.tracker.get_task(task_id)
        if task is None:
            return f"Task '{task_id}' does not exist."
        proposals = self.change_store.pending_for_task(task_id)
        if task.status != "awaiting_approval" or not proposals:
            return f"Task '{task_id}' has no pending scope approval."
        paths = sorted({proposal.path for proposal in proposals}, key=str.casefold)
        for relative in paths:
            target = self.permissions.resolve(relative)
            if (
                not self.permissions.contains(target)
                or self.permissions.is_blocked(target)
                or self.permissions.is_secret(target)
            ):
                return f"Cannot approve blocked or outside-workspace path: {relative}."
        self.tracker.set_expected_files(
            task_id,
            paths,
            scope_approved=True,
            message=f"User approved inferred scope: {', '.join(paths)}.",
        )
        return (
            f"Approved task scope for {task_id}: {', '.join(paths)}. "
            f"Resume with /execute-plan {task_id}."
        )

    def execute_task(
        self,
        task: Task,
        *,
        escalated: bool = False,
        retry_feedback: str | None = None,
    ) -> str:
        dependency_results = []
        for dependency in task.dependencies:
            prerequisite = self.tracker.get_task(dependency)
            if prerequisite is not None:
                dependency_results.append(
                    f"- {dependency}: "
                    f"{_prompt_text(prerequisite.result or 'Completed.', 300)}"
                )
        history = self.tracker.task_history(task.id)
        previous_feedback = _prompt_text(
            "\n".join(
                f"- {event['status']}: {_prompt_text(str(event['message']), 90)}"
                + (
                    f" ({_prompt_text(str(event['error']), 120)})"
                    if event["error"]
                    else ""
                )
                for event in history[-3:]
                if event["error"] or "rejected" in str(event["message"]).casefold()
            ),
            300,
        )
        instructions = load_instruction_context(self.workspace_root)
        if self.skills is not None:
            skill_context = self.skills.block_for(task.description)
            if skill_context:
                instructions = "\n\n".join(
                    part for part in (instructions, skill_context) if part
                )
        instructions = _prompt_text(instructions, 3000)
        prompt = (
            f"Task ID: {task.id}\n"
            f"Title: {task.title}\n"
            f"Description: {task.description}\n"
            "Acceptance criteria:\n"
            + "\n".join(f"- {item}" for item in task.acceptance_criteria)
            + f"\nExpected files: {', '.join(task.expected_files) or 'inspect repository'}\n"
            f"Required abilities: {', '.join(task.required_abilities) or 'none'}\n"
            "Read the relevant implementation and tests first. Preserve existing behavior "
            "unless a requirement changes it. Propose focused edits when needed. "
            "Otherwise return one factual result line (maximum 300 characters) with "
            "evidence.\n"
            + "\n\nCompleted dependency results:\n"
            + ("\n".join(dependency_results) or "- None")
            + "\n\nPrevious feedback:\n"
            + (previous_feedback or "- None")
            + (
                "\n\nPrevious acceptance-gate feedback:\n"
                + _prompt_text(retry_feedback, 1500)
                if retry_feedback
                else ""
            )
            + ("\n\nInstructions:\n" + instructions if instructions else "")
        )
        with self.change_store.task_context(
            task.id,
            allow_agent_changes="workspace.change" in task.required_abilities,
        ):
            with task_trace(task.id, self.workspace_root):
                if escalated:
                    result = run_agent_sync(
                        self.agent,
                        "executor",
                        prompt,
                        thinking=EXECUTOR_ESCALATION_SETTINGS.thinking,
                        max_tokens=EXECUTOR_ESCALATION_SETTINGS.max_tokens,
                        thinking_token_cap=EXECUTOR_ESCALATION_SETTINGS.thinking_token_cap,
                    )
                else:
                    try:
                        result = run_agent_sync(self.agent, "executor", prompt)
                    except ModelOutputLimitError:
                        if task.thinking_escalations >= 1:
                            raise
                        self.tracker.mark_thinking_escalation(task.id)
                        result = run_agent_sync(
                            self.agent,
                            "executor",
                            prompt,
                            thinking=EXECUTOR_ESCALATION_SETTINGS.thinking,
                            max_tokens=EXECUTOR_ESCALATION_SETTINGS.max_tokens,
                            thinking_token_cap=EXECUTOR_ESCALATION_SETTINGS.thinking_token_cap,
                        )
        return str(result.output)

    @staticmethod
    def _relative_path(path: str) -> str:
        return Path(path.replace("\\", "/")).as_posix().casefold()

    def eligible_for_auto_apply(self, task: Task, proposals) -> bool:
        if not self.auto_apply or not task.expected_files or not proposals:
            return False
        expected = {self._relative_path(path) for path in task.expected_files}
        for proposal in proposals:
            target = self.permissions.resolve(proposal.path)
            if (
                self._relative_path(proposal.path) not in expected
                or not self.permissions.contains(target)
                or self.permissions.is_blocked(target)
                or self.permissions.is_secret(target)
            ):
                return False
        return True

    def _related_test_command(self, paths: list[str]) -> str:
        modules: list[str] = []
        for changed in paths:
            changed_path = Path(changed.replace("\\", "/"))
            stem = changed_path.stem
            if stem.startswith("test_"):
                if (self.workspace_root / changed_path).is_file():
                    modules.append(
                        ".".join(changed_path.with_suffix("").parts)
                    )
                continue
            candidates = [
                (self.workspace_root / f"test_{stem}.py", f"test_{stem}"),
                (
                    self.workspace_root / "tests" / f"test_{stem}.py",
                    f"tests.test_{stem}",
                ),
            ]
            modules.extend(
                module for file_path, module in candidates if file_path.is_file()
            )
        modules = list(dict.fromkeys(modules))
        if modules:
            return "python -m unittest " + " ".join(modules)
        return self.test_command

    def run_gate(self, changed_paths: list[str]) -> GateResult:
        python_paths = [
            path for path in changed_paths
            if Path(path.replace("\\", "/")).suffix.casefold() == ".py"
        ]
        for relative in changed_paths:
            target = self.permissions.resolve(relative)
            if (
                not self.permissions.contains(target)
                or self.permissions.is_blocked(target)
                or self.permissions.is_secret(target)
                or not target.is_file()
            ):
                message = f"{relative}: changed file is missing or blocked."
                return GateResult(False, [message], "syntax", message)
            suffix = target.suffix.casefold()
            if suffix not in {".py", ".json", ".toml", ".yaml", ".yml"}:
                continue
            try:
                content = target.read_text(encoding="utf-8")
                if suffix == ".py":
                    compile(content, str(target), "exec")
                    validation_error = None
                else:
                    validation_error = _validate_source(target, content)
            except (OSError, UnicodeError, SyntaxError) as error:
                validation_error = f"{relative}: {error}"
            if validation_error:
                message = f"Syntax/parse failed: {validation_error}"
                return GateResult(
                    False,
                    [message],
                    "syntax",
                    message,
                    {"syntax"},
                )
        syntax_ran = any(
            self.permissions.resolve(relative).suffix.casefold()
            in {".py", ".json", ".toml", ".yaml", ".yml"}
            for relative in changed_paths
        )
        outputs = [
            "syntax/parse passed"
            if syntax_ran
            else "syntax/parse skipped (no supported changed files)"
        ]
        executed_checks = {"syntax"} if syntax_ran else set()

        if python_paths and importlib.util.find_spec("ruff") is not None:
            try:
                lint = subprocess.run(
                    [
                        sys.executable,
                        "-m",
                        "ruff",
                        "check",
                        "--select",
                        "E9,F63,F7,F82",
                        *python_paths,
                    ],
                    cwd=self.workspace_root,
                    capture_output=True,
                    text=True,
                    timeout=60,
                    check=False,
                )
            except (OSError, subprocess.TimeoutExpired) as error:
                message = f"Lint failed: {error}"
                return GateResult(False, outputs + [message], "lint", message)
            lint_output = (lint.stdout + "\n" + lint.stderr).strip()
            if lint.returncode:
                message = f"Lint failed (ruff):\n{lint_output}"
                return GateResult(
                    False,
                    outputs + [message],
                    "lint",
                    message,
                    executed_checks | {"lint"},
                )
            outputs.append("lint passed (ruff)")
            executed_checks.add("lint")
        elif python_paths:
            outputs.append("lint skipped (ruff not installed)")

        command = self._related_test_command(changed_paths)
        try:
            test_output = self.test_runner(self.workspace_root, command)
        except (OSError, RuntimeError, TimeoutError, ValueError) as error:
            message = f"Tests failed to run: {error}"
            return GateResult(
                False,
                outputs + [message],
                "tests",
                message,
                executed_checks | {"tests"},
            )
        if not test_output.startswith("Exit code: 0\n"):
            if (
                "NO TESTS RAN" in test_output
                or "Ran 0 tests" in test_output
            ):
                outputs.append("tests skipped (no tests discovered)")
                return GateResult(True, outputs)
            message = f"Tests failed:\n{test_output}"
            return GateResult(
                False,
                outputs + [message],
                "tests",
                message,
                executed_checks | {"tests"},
            )
        outputs.append(f"tests passed: {command}")
        executed_checks.add("tests")
        return GateResult(True, outputs, executed_checks=executed_checks)

    @staticmethod
    def _mechanical_criterion(criterion: str) -> str | None:
        text = criterion.casefold()
        if (
            re.search(r"\b(?:tests?|pytest|unittest)\b", text)
            and re.search(r"\b(?:pass(?:ed|es|ing)?|run|execute|green)\b", text)
        ):
            return "tests"
        if (
            re.search(r"\b(?:syntax|parse|compile|compiles|compilation)\b", text)
            or ("python" in text and re.search(r"\bvalid\b", text))
        ):
            return "syntax"
        return None

    def verify_task(self, task: Task) -> tuple[VerificationReport, str | None]:
        gate = self.gate_results.get(task.id)
        test_output = gate.summary if gate else None
        if gate is not None and not gate.passed:
            return (
                VerificationReport(
                    checks=[
                        AcceptanceCheck(
                            criterion_number=index,
                            passed=False,
                            evidence=gate.failure_output or gate.summary,
                        )
                        for index, _ in enumerate(
                            task.acceptance_criteria,
                            start=1,
                        )
                    ],
                    summary=f"Executable gate failed: {gate.failing_check}.",
                ),
                test_output,
            )
        mechanical: list[AcceptanceCheck] = []
        llm_criteria: list[tuple[int, str]] = []
        for index, criterion in enumerate(task.acceptance_criteria, start=1):
            kind = self._mechanical_criterion(criterion)
            if kind is None or gate is None or kind not in gate.executed_checks:
                llm_criteria.append((index, criterion))
                continue
            passed = bool(
                gate
                and gate.passed
                and not (
                    kind == "tests"
                    and any("tests skipped" in output for output in gate.outputs)
                )
            )
            evidence = (
                gate.summary
                if gate
                else "No executable gate result was recorded for this criterion."
            )
            mechanical.append(
                AcceptanceCheck(
                    criterion_number=index,
                    passed=passed,
                    evidence=evidence,
                )
            )
        if not llm_criteria:
            return (
                VerificationReport(
                    checks=mechanical,
                    summary="Executable checks completed.",
                ),
                test_output,
            )

        prompt = (
            f"Task: {task.title}\n{task.description}\n"
            "Acceptance criteria:\n"
            + "\n".join(f"{number}. {criterion}" for number, criterion in llm_criteria)
            + "\nExecutor result: "
            + _prompt_text(" ".join((task.result or "").split()), 300)
            + "\nAssess the executor result as the deliverable for analysis/report criteria. "
            "Fail only when supplied evidence demonstrates the criterion is unmet. "
            "A failed check must cite path:line or exact test output."
            + "\nDiff:\n"
            + _prompt_text(self.task_diffs.get(task.id, "(no diff)"), 4000)
            + "\nGate outputs:\n"
            + _prompt_text(gate.summary if gate else "No executable gate was run.", 1500)
        )
        before = {proposal.id for proposal in self.change_store.pending_for_task(task.id)}
        with self.change_store.task_context(task.id):
            for attempt in range(2):
                with task_trace(task.id, self.workspace_root):
                    result = run_agent_sync(
                        self.verifier_agent,
                        "verifier",
                        prompt,
                        output_type=VerificationReport,
                    )
                report: VerificationReport = result.output
                unexpected = [
                    proposal
                    for proposal in self.change_store.pending_for_task(task.id)
                    if proposal.id not in before
                ]
                if unexpected:
                    for proposal in unexpected:
                        self.change_store.reject(proposal.id)
                    raise ValueError("Verifier attempted to propose file changes.")
                expected_numbers = {number for number, _ in llm_criteria}
                report = report.model_copy(
                    update={
                        "checks": [
                            check
                            for check in report.checks
                            if check.criterion_number in expected_numbers
                        ]
                    }
                )
                try:
                    self._validate_verification(
                        task,
                        report,
                        expected_numbers,
                    )
                except ValueError as error:
                    if attempt == 1:
                        raise
                    prompt += f"\nCorrect the report: {error}"
                    continue
                checks = mechanical + report.checks
                checks.sort(key=lambda check: check.criterion_number)
                return (
                    VerificationReport(checks=checks, summary=report.summary),
                    test_output,
                )
        raise RuntimeError("Verifier retry loop ended without a report.")

    def handle_failure(self, task: Task, error: str) -> Task:
        status = "blocked" if task.attempts >= self.max_attempts else "failed"
        return self.tracker.transition(
            task.id,
            status,
            message="Task execution or verification failed.",
            error=error,
        )

    def record_result(
        self,
        task: Task,
        report: VerificationReport,
        test_output: str | None = None,
    ) -> bool:
        checks = {check.criterion_number: check for check in report.checks}
        details = _prompt_text(
            " ".join(
                [
                    report.summary,
                    *(
                        f"Criterion {index}: "
                        f"{'passed' if checks[index].passed else 'failed'} "
                        f"({_prompt_text(checks[index].evidence, 100)})"
                        for index in range(1, len(task.acceptance_criteria) + 1)
                    ),
                    f"Gate: {test_output}" if test_output else "",
                ]
            ),
            300,
        )
        if any(not check.passed for check in report.checks):
            self.handle_failure(task, details)
            return False
        self.tracker.transition(
            task.id,
            "completed",
            message="Acceptance criteria verified.",
            result=details,
        )
        append_trace(
            task.id,
            self.workspace_root,
            {"event": "outcome", "status": "completed", "detail": report.summary},
        )
        return True

    @staticmethod
    def _trim_gate_feedback(output: str) -> str:
        return "\n".join(output.splitlines()[:20])[:1500]

    @staticmethod
    def _tests_passed(output: str) -> bool:
        return output.startswith("Exit code: 0\n") or (
            "Ran 0 tests" in output or "NO TESTS RAN" in output
        )

    def _finish_gate_failure(self, task: Task, gate: GateResult) -> None:
        reason = " ".join((gate.failure_output or gate.summary).split())
        append_trace(
            task.id,
            self.workspace_root,
            {
                "event": "outcome",
                "status": "failed",
                "detail": _prompt_text(reason, 300),
            },
        )
        self.tracker.transition(
            task.id,
            "failed",
            message=f"Acceptance gate failed: {gate.failing_check or 'check'}.",
            error=_prompt_text(reason, 300),
        )

    def _apply_gate_with_retries(
        self,
        task: Task,
        result: str,
        proposals,
        *,
        retries_used: int = 0,
    ) -> tuple[str, str]:
        retry_number = retries_used
        current_result = result
        current_proposals = list(proposals)
        while True:
            if not self.eligible_for_auto_apply(task, current_proposals):
                self.tracker.transition(
                    task.id,
                    "awaiting_approval",
                    message="Proposals require user approval.",
                    result=current_result,
                    pending_change_ids=[proposal.id for proposal in current_proposals],
                )
                return "approval", current_result
            diffs = "\n".join(proposal.diff for proposal in current_proposals)
            self.task_diffs[task.id] = _prompt_text(diffs, 4000)
            applied_ids: list[str] = []
            apply_error: str | None = None
            for proposal in current_proposals:
                applied = self.change_store.apply(proposal.id, for_gate=True)
                if not applied.startswith("Applied "):
                    apply_error = applied
                    break
                applied_ids.append(proposal.id)
            if apply_error:
                if applied_ids:
                    self.change_store.restore_changes(applied_ids)
                self.tracker.transition(
                    task.id,
                    "failed",
                    message="Automatic apply failed; workspace changes were restored.",
                    error=_prompt_text(apply_error, 300),
                )
                return "failed", current_result

            gate = self.run_gate([proposal.path for proposal in current_proposals])
            append_trace(
                task.id,
                self.workspace_root,
                {
                    "event": "gate",
                    "passed": gate.passed,
                    "check": gate.failing_check or "all",
                    "checks_run": sorted(gate.executed_checks),
                    "output": _prompt_text(gate.summary, 1500),
                },
            )
            if gate.passed:
                self.change_store.complete_gate(applied_ids)
                self.gate_results[task.id] = gate
                return "passed", current_result
            self.change_store.restore_changes(applied_ids)
            feedback = self._trim_gate_feedback(
                gate.failure_output or gate.summary
            )
            if retry_number >= GATE_RETRIES:
                self._finish_gate_failure(task, gate)
                return "failed", current_result

            self.tracker.annotate(
                task.id,
                message=(
                    f"Gate retry {retry_number + 1}/{GATE_RETRIES}; "
                    "restored the failed change before retrying."
                ),
                error=feedback,
            )
            append_trace(
                task.id,
                self.workspace_root,
                {
                    "event": "retry",
                    "retry": retry_number + 1,
                    "check": gate.failing_check,
                    "feedback": feedback,
                    "escalated": retry_number + 1 == GATE_RETRIES,
                },
            )
            retry_number += 1
            escalated = retry_number == GATE_RETRIES
            if escalated and task.thinking_escalations == 0:
                self.tracker.mark_thinking_escalation(task.id)
            try:
                latest = self.tracker.get_task(task.id)
                assert latest is not None
                current_result = self.execute_task(
                    latest,
                    escalated=escalated,
                    retry_feedback=feedback,
                )
            except (
                AgentRunError,
                UserError,
                ConnectionError,
                TimeoutError,
                OSError,
                ValueError,
                RuntimeError,
                ModelOutputLimitError,
            ) as error:
                pending = self.change_store.pending_for_task(task.id)
                if pending:
                    self.tracker.transition(
                        task.id,
                        "awaiting_approval",
                        message="Gate retry produced proposals requiring approval.",
                        result=current_result,
                        error=_prompt_text(str(error), 300),
                        pending_change_ids=[proposal.id for proposal in pending],
                    )
                    return "approval", current_result
                failed_gate = GateResult(
                    False,
                    [str(error)],
                    "retry",
                    str(error),
                )
                self._finish_gate_failure(task, failed_gate)
                return "failed", current_result
            current_proposals = self.change_store.pending_for_task(task.id)
            if not current_proposals:
                failed_gate = GateResult(
                    False,
                    ["The executor returned no repair proposal after gate failure."],
                    "retry",
                    "The executor returned no repair proposal after gate failure.",
                )
                self._finish_gate_failure(task, failed_gate)
                return "failed", current_result

    def continue_plan(self, root_task_id: str) -> str:
        task_ids = self._plan_task_ids(root_task_id)
        self._resolve_approvals(task_ids)
        if self._has_pending_approval(task_ids):
            return self._status_message(
                root_task_id,
                "Paused: approve or reject the pending file changes, then run "
                f"/execute-plan {root_task_id} to resume.",
            )

        for task in self.tracker.list_tasks():
            if task.id in task_ids and task.status == "verifying":
                if not self._verify_and_record(task):
                    self._try_replan(task.id)

        while True:
            task_ids = self._plan_task_ids(root_task_id)
            self._finalize_containers(task_ids)
            root = self.tracker.get_task(root_task_id)
            if root is not None and root.status == "completed":
                if (
                    root_task_id not in self._final_suite_roots
                    and any(
                        entry.get("task_id") in task_ids
                        and entry.get("status") == "applied"
                        for entry in self.change_store.undo_entries()
                    )
                ):
                    self._final_suite_roots.add(root_task_id)
                    final_tests = self.test_runner(
                        self.workspace_root,
                        self.test_command,
                    )
                    if not self._tests_passed(final_tests):
                        self.tracker.transition(
                            root_task_id,
                            "failed",
                            message="Final plan test suite failed.",
                            error=_prompt_text(" ".join(final_tests.split()), 300),
                        )
                        return self._status_message(
                            root_task_id,
                            "Plan failed its final test suite.",
                        )
                return self._status_message(root_task_id, "Plan completed.")
            if self._has_terminal_failure(task_ids):
                return self._status_message(root_task_id, "Plan paused on a failed or blocked task.")

            task = self.select_next_task(root_task_id)
            if task is None:
                return self._status_message(root_task_id, "No ready task can run.")
            issue = self.check_prerequisites(task)
            if issue:
                self.tracker.transition(
                    task.id,
                    "blocked",
                    message="Task prerequisites are not satisfied.",
                    error=issue,
                )
                continue
            if task.attempts >= self.max_attempts:
                self.tracker.transition(
                    task.id,
                    "blocked",
                    message="Maximum execution attempts reached.",
                    error=f"Task reached the limit of {self.max_attempts} attempts.",
                )
                continue

            self.tracker.transition(
                task.id,
                "running",
                message="Execution started.",
            )
            running_task = self.tracker.get_task(task.id)
            assert running_task is not None
            try:
                result = self.execute_task(running_task)
            except (
                AgentRunError,
                UserError,
                ConnectionError,
                TimeoutError,
                OSError,
                ValueError,
                RuntimeError,
            ) as error:
                proposals = self.change_store.pending_for_task(task.id)
                if proposals:
                    self.tracker.transition(
                        task.id,
                        "awaiting_approval",
                        message="Execution stopped after proposing file changes.",
                        result=str(error),
                        error=str(error),
                        pending_change_ids=[proposal.id for proposal in proposals],
                    )
                    return self._status_message(
                        root_task_id,
                        "Paused with pending changes after an execution error.",
                    )
                self.handle_failure(running_task, str(error))
                if self._try_replan(task.id):
                    continue
                return self._status_message(root_task_id, "Task execution failed.")

            proposals = self.change_store.pending_for_task(task.id)
            if proposals:
                if (
                    self.auto_apply
                    and "workspace.change" in task.required_abilities
                    and not task.expected_files
                ):
                    paths = sorted(
                        {proposal.path for proposal in proposals},
                        key=str.casefold,
                    )
                    append_trace(
                        task.id,
                        self.workspace_root,
                        {
                            "event": "outcome",
                            "status": "awaiting_scope_approval",
                            "detail": ", ".join(paths),
                        },
                    )
                    self.tracker.request_scope_approval(task.id, paths)
                    self.tracker.transition(
                        task.id,
                        "awaiting_approval",
                        message="Task scope approval is required before auto-apply.",
                        result=result,
                        error=(
                            "Proposed paths: "
                            + ", ".join(paths)
                            + f". Approve this task scope once with /scope-approve {task.id}."
                        ),
                        pending_change_ids=[proposal.id for proposal in proposals],
                    )
                    return self._status_message(
                        root_task_id,
                        "Paused once for task-scope approval; proposed paths: "
                        + ", ".join(paths)
                        + f". Use /scope-approve {task.id} to continue.",
                    )
                if self.eligible_for_auto_apply(task, proposals):
                    gate_status, result = self._apply_gate_with_retries(
                        running_task,
                        result,
                        proposals,
                    )
                    if gate_status == "failed":
                        return self._status_message(
                            root_task_id,
                            f"Task '{task.id}' failed its executable gate.",
                        )
                    if gate_status == "approval":
                        return self._status_message(
                            root_task_id,
                            "Paused: review pending changes, then run "
                            f"/execute-plan {root_task_id} to resume.",
                        )
                    proposals = self.change_store.pending_for_task(task.id)
            if proposals:
                append_trace(
                    task.id,
                    self.workspace_root,
                    {
                        "event": "outcome",
                        "status": "awaiting_approval",
                        "detail": ", ".join(
                            proposal.path for proposal in proposals
                        ),
                    },
                )
                self.tracker.transition(
                    task.id,
                    "awaiting_approval",
                    message="Execution proposed file changes; approval is required.",
                    result=result,
                    pending_change_ids=[proposal.id for proposal in proposals],
                )
                return self._status_message(
                    root_task_id,
                    "Paused: review pending changes, then run "
                    f"/execute-plan {root_task_id} to resume.",
                )

            self.tracker.transition(
                task.id,
                "verifying",
                message="Execution finished; verifying acceptance criteria.",
                result=" ".join(result.split())[:300],
            )
            verifying_task = self.tracker.get_task(task.id)
            assert verifying_task is not None
            if not self._verify_and_record(verifying_task):
                current = self.tracker.get_task(task.id)
                if current is not None and current.status == "awaiting_approval":
                    return self._status_message(
                        root_task_id,
                        "Paused: review pending changes, then run "
                        f"/execute-plan {root_task_id} to resume.",
                    )
                if self._try_replan(task.id):
                    continue
                self._finalize_containers(task_ids)
                failed_task = self.tracker.get_task(task.id)
                status = failed_task.status if failed_task is not None else "failed"
                return self._status_message(
                    root_task_id,
                    f"Task '{task.id}' verification failed ({status}). Inspect "
                    f"/task-history {task.id}; use /task-retry {task.id} after "
                    "addressing the reported issue.",
                )

    def _gate_approved_changes(self, task: Task) -> tuple[bool, Task]:
        if task.id in self.gate_results:
            return True, task
        entries = [
            entry for entry in self.change_store.undo_entries()
            if entry.get("task_id") == task.id
        ]
        if not entries:
            return True, task
        change_ids = [str(entry["id"]) for entry in entries]
        paths = [str(entry["path"]) for entry in entries]
        self.task_diffs[task.id] = _prompt_text(
            "\n".join(str(entry.get("diff", "")) for entry in entries),
            4000,
        )
        gate = self.run_gate(paths)
        append_trace(
            task.id,
            self.workspace_root,
            {
                "event": "gate",
                "passed": gate.passed,
                "check": gate.failing_check or "all",
                "checks_run": sorted(gate.executed_checks),
                "output": _prompt_text(gate.summary, 1500),
            },
        )
        if gate.passed:
            self.gate_results[task.id] = gate
            return True, task

        self.change_store.restore_changes(change_ids)
        feedback = self._trim_gate_feedback(gate.failure_output or gate.summary)
        self.tracker.transition(
            task.id,
            "running",
            message="Gate failed after approval; restored changes before retry.",
            error=feedback,
        )
        running = self.tracker.get_task(task.id)
        assert running is not None
        try:
            result = self.execute_task(running, retry_feedback=feedback)
        except (
            AgentRunError,
            UserError,
            ConnectionError,
            TimeoutError,
            OSError,
            ValueError,
            RuntimeError,
            ModelOutputLimitError,
        ) as error:
            proposals = self.change_store.pending_for_task(task.id)
            if proposals:
                self.tracker.transition(
                    task.id,
                    "awaiting_approval",
                    message="Gate retry proposed changes requiring approval.",
                    result=running.result,
                    error=_prompt_text(str(error), 300),
                    pending_change_ids=[proposal.id for proposal in proposals],
                )
                return False, running
            self._finish_gate_failure(
                running,
                GateResult(False, [str(error)], "retry", str(error)),
            )
            return False, running
        proposals = self.change_store.pending_for_task(task.id)
        if not proposals:
            self._finish_gate_failure(
                running,
                GateResult(
                    False,
                    ["The executor returned no repair proposal after gate failure."],
                    "retry",
                    "The executor returned no repair proposal after gate failure.",
                ),
            )
            return False, running
        if not self.eligible_for_auto_apply(running, proposals):
            self.tracker.transition(
                task.id,
                "awaiting_approval",
                message="Gate retry proposals require user approval.",
                result=result,
                pending_change_ids=[proposal.id for proposal in proposals],
            )
            return False, running
        status, result = self._apply_gate_with_retries(
            running,
            result,
            proposals,
            retries_used=1,
        )
        if status != "passed":
            return False, running
        self.tracker.transition(
            task.id,
            "verifying",
            message="Gate passed after repairing the approved change.",
            result=" ".join(result.split())[:300],
        )
        updated = self.tracker.get_task(task.id)
        assert updated is not None
        return True, updated

    def _ensure_mechanical_gate(self, task: Task) -> GateResult | None:
        required_checks = {
            kind
            for criterion in task.acceptance_criteria
            if (kind := self._mechanical_criterion(criterion)) is not None
        }
        if not required_checks:
            return self.gate_results.get(task.id)

        gate = self.gate_results.get(task.id)
        if gate is None or not required_checks.issubset(gate.executed_checks):
            gate = self.run_gate(task.expected_files)
            self.gate_results[task.id] = gate
            append_trace(
                task.id,
                self.workspace_root,
                {
                    "event": "gate",
                    "passed": gate.passed,
                    "check": gate.failing_check or "all",
                    "checks_run": sorted(gate.executed_checks),
                    "output": _prompt_text(gate.summary, 1500),
                },
            )
        return gate

    def _verify_and_record(self, task: Task) -> bool:
        if "workspace.change" in task.required_abilities and not any(
            entry.get("task_id") == task.id
            and entry.get("status") == "applied"
            for entry in self.change_store.undo_entries()
        ):
            reason = "Workspace-change task proposed no applied file changes."
            append_trace(
                task.id,
                self.workspace_root,
                {"event": "outcome", "status": "failed", "category": "no-op"},
            )
            self.handle_failure(task, reason)
            return False

        gate_passed, task = self._gate_approved_changes(task)
        if not gate_passed:
            return False
        gate = self._ensure_mechanical_gate(task)
        if gate is not None and not gate.passed:
            self._finish_gate_failure(task, gate)
            return False
        try:
            report, test_output = self.verify_task(task)
        except (
            AgentRunError,
            UserError,
            ConnectionError,
            TimeoutError,
            OSError,
            ValueError,
            RuntimeError,
        ) as error:
            self._restore_task_changes(task.id)
            self.handle_failure(task, str(error))
            return False

        if any(not check.passed for check in report.checks):
            self._restore_task_changes(task.id)
            evidence = next(
                check.evidence for check in report.checks if not check.passed
            )
            append_trace(
                task.id,
                self.workspace_root,
                {
                    "event": "outcome",
                    "status": "failed",
                    "detail": _prompt_text(" ".join(evidence.split()), 300),
                },
            )
            self.tracker.transition(
                task.id,
                "failed",
                message="Verifier rejected a criterion with concrete evidence.",
                error=_prompt_text(" ".join(evidence.split()), 300),
            )
            return False

        return self.record_result(task, report, test_output)

    def _restore_task_changes(self, task_id: str) -> None:
        change_ids = [
            str(entry["id"])
            for entry in self.change_store.undo_entries()
            if entry.get("task_id") == task_id
        ]
        if change_ids:
            self.change_store.restore_changes(change_ids)

    def _try_replan(self, task_id: str) -> bool:
        task = self.tracker.get_task(task_id)
        if (
            task is None
            or self.replanner is None
            or task.replanning_attempts >= self.max_replanning_attempts
        ):
            return False
        failures = sum(
            event["status"] == "failed"
            and (
                "Task execution or verification failed" in event["message"]
                or "Verifier rejected" in event["message"]
            )
            for event in self.tracker.task_history(task_id)
        )
        if failures < 2:
            return False

        try:
            children = self.replanner(task)
            self.tracker.record_replan(task_id, children)
        except (
            AgentRunError,
            UserError,
            ConnectionError,
            TimeoutError,
            OSError,
            ValueError,
            RuntimeError,
        ) as error:
            self.tracker.annotate(
                task_id,
                message="Automatic re-planning failed.",
                error=str(error),
            )
            return False
        return True

    def _resolve_approvals(self, task_ids: set[str]) -> None:
        for task in self.tracker.list_tasks():
            if task.id not in task_ids or task.status != "awaiting_approval":
                continue
            if not task.pending_change_ids:
                self.tracker.transition(
                    task.id,
                    "blocked",
                    message="Approval state has no linked proposals.",
                    error="No pending change IDs were saved for this task.",
                )
                continue
            statuses = [
                self.change_store.decision_status(change_id)
                for change_id in task.pending_change_ids
            ]
            lost = [
                change_id
                for change_id, status in zip(task.pending_change_ids, statuses)
                if status is None
                and not any(
                    proposal.id == change_id
                    for proposal in self.change_store.pending.values()
                )
            ]
            if lost:
                self.tracker.transition(
                    task.id,
                    "blocked",
                    message="Pending approval state could not be recovered.",
                    error=(
                        "The proposal state is missing for: "
                        + ", ".join(lost)
                        + ". Inspect the workspace and retry the task."
                    ),
                )
                continue
            if any(
                status is None
                for status in statuses
            ):
                if task.scope_approved and self.auto_apply:
                    proposals = [
                        self.change_store.pending[change_id]
                        for change_id in task.pending_change_ids
                        if change_id in self.change_store.pending
                    ]
                    if proposals and self.eligible_for_auto_apply(task, proposals):
                        gate_status, result = self._apply_gate_with_retries(
                            task,
                            task.result or "",
                            proposals,
                        )
                        if gate_status == "passed":
                            self.tracker.transition(
                                task.id,
                                "verifying",
                                message="Approved task scope; executable gate passed.",
                                result=result,
                            )
                        elif gate_status == "failed":
                            continue
                continue
            if all(status == "applied" for status in statuses):
                self.tracker.transition(
                    task.id,
                    "verifying",
                    message="All proposed changes were approved.",
                )
            else:
                rejected = [
                    change_id
                    for change_id, status in zip(task.pending_change_ids, statuses)
                    if status != "applied"
                ]
                self.tracker.transition(
                    task.id,
                    "ready",
                    message="One or more proposed changes were rejected; retrying the task.",
                    error=f"Rejected or superseded changes: {', '.join(rejected)}.",
                    pending_change_ids=[],
                )

    def _validate_verification(
        self,
        task: Task,
        report: VerificationReport,
        expected: set[int] | None = None,
    ) -> None:
        expected = expected or set(range(1, len(task.acceptance_criteria) + 1))
        actual = [check.criterion_number for check in report.checks]
        if len(actual) != len(set(actual)) or set(actual) != expected:
            raise ValueError(
                "Verification must return exactly one check for every numbered acceptance "
                f"criterion; expected {sorted(expected)}, got {actual}."
            )
        for check in report.checks:
            if check.passed:
                continue
            if not (
                re.search(r"[\w./\\-]+:\d+", check.evidence)
                or "test output" in check.evidence.casefold()
            ):
                raise ValueError(
                    f"Failed criterion {check.criterion_number} needs a file and line "
                    "or concrete test output."
                )

    def _plan_task_ids(self, root_task_id: str) -> set[str]:
        tasks = self.tracker.list_tasks()
        by_id = {task.id: task for task in tasks}
        if root_task_id not in by_id:
            raise ValueError(f"Task '{root_task_id}' does not exist.")
        TaskPlan(tasks).validate()
        included = {root_task_id}
        while True:
            children = {
                task.id
                for task in tasks
                if task.parent_task_id in included
            }
            new_ids = children - included
            if not new_ids:
                return included
            included.update(new_ids)

    def _finalize_containers(self, task_ids: set[str]) -> None:
        task_ids_in_order = [
            task.id for task in self.tracker.list_tasks() if task.id in task_ids
        ]
        for task_id in reversed(task_ids_in_order):
            task = self.tracker.get_task(task_id)
            if task is None:
                continue
            current_tasks = self.tracker.list_tasks()
            children = [
                child for child in current_tasks if child.parent_task_id == task.id
            ]
            if not children or task.status not in {"pending", "ready", "blocked"}:
                continue
            if all(child.status == "completed" for child in children):
                self.tracker.complete_container(task.id)
            elif (
                task.status in {"pending", "ready"}
                and any(child.status in {"failed", "blocked"} for child in children)
            ):
                cause = next(
                    child for child in children if child.status in {"failed", "blocked"}
                )
                self.tracker.transition(
                    task.id,
                    "blocked",
                    message="A subtask failed or is blocked.",
                    error=f"Subtask '{cause.id}' is {cause.status}: {cause.error or 'no details'}",
                )
            elif task.status == "blocked" and not any(
                child.status in {"failed", "blocked"} for child in children
            ):
                self.tracker.transition(
                    task.id,
                    "pending",
                    message="Subtasks were requeued; plan execution may resume.",
                )

    def _has_pending_approval(self, task_ids: set[str]) -> bool:
        return any(
            task.id in task_ids and task.status == "awaiting_approval"
            for task in self.tracker.list_tasks()
        )

    def _has_terminal_failure(self, task_ids: set[str]) -> bool:
        tasks = [task for task in self.tracker.list_tasks() if task.id in task_ids]
        parent_ids = {
            task.parent_task_id for task in tasks if task.parent_task_id is not None
        }
        return any(
            task.id not in parent_ids and task.status in {"failed", "blocked"}
            for task in tasks
        )

    def _status_message(self, root_task_id: str, message: str) -> str:
        task = self.tracker.get_task(root_task_id)
        status = task.status if task is not None else "unknown"
        return f"{message}\nPlan {root_task_id}: {status}."
