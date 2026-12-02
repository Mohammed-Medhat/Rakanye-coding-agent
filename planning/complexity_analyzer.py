import re
from collections.abc import Sequence
from pathlib import Path

from abilities.registry import AbilityRegistry
from planning.complexity_assessment import ComplexityAssessment, PlanningPolicy
from repository.scanner import scan_repository


_BROAD_SCOPE = (
    "entire app",
    "entire application",
    "whole app",
    "whole application",
    "entire project",
    "whole project",
    "entire repository",
    "whole repository",
    "all files",
    "across the project",
    "from scratch",
    "everything",
)
_VAGUE_REQUEST = (
    "make it better",
    "fix it",
    "something is wrong",
    "somehow",
    "not sure",
    "do whatever",
)
_REASONING_MARKERS = (
    "refactor",
    "migrate",
    "architecture",
    "concurrency",
    "race condition",
    "performance",
    "debug",
    "security",
    "distributed",
)
_NOVELTY_MARKERS = (
    "introduce",
    "adopt",
    "migrate",
    "new framework",
    "from scratch",
)
_SUBSYSTEMS = {
    "auth": ("auth", "login", "password", "jwt", "token"),
    "database": ("database", "db", "migration", "schema", "query"),
    "api": ("api", "endpoint", "route", "request"),
    "interface": ("ui", "frontend", "interface", "page"),
    "tests": ("test", "pytest", "unittest"),
    "deployment": ("deploy", "docker", "container", "cloud"),
    "documentation": ("documentation", "readme", "docs"),
}
_MULTI_OPERATION_ACTIONS = ("create", "list", "mark done", "update", "delete")


class ComplexityAnalyzer:
    """Estimate task complexity with transparent text and repository heuristics."""

    def __init__(
        self,
        repository_root: Path,
        ability_registry: AbilityRegistry,
        policy: PlanningPolicy | None = None,
    ) -> None:
        self.repository_root = repository_root.resolve()
        self.ability_registry = ability_registry
        self.policy = policy or PlanningPolicy()

    def required_abilities(self, request: str) -> list[str]:
        return self.ability_registry.infer_required(request)

    def missing_abilities(self, request: str) -> list[str]:
        return self.ability_registry.missing(self.required_abilities(request))

    def analyze(
        self,
        request: str,
        *,
        expected_files: Sequence[str] | None = None,
        acceptance_criteria: Sequence[str] | None = None,
        repository_files: Sequence[str] | None = None,
    ) -> ComplexityAssessment:
        if not request.strip():
            raise ValueError("A task description is required for complexity analysis.")

        files = (
            list(repository_files)
            if repository_files is not None
            else scan_repository(self.repository_root)
        )
        targets = list(expected_files or [])
        criteria = list(acceptance_criteria or [])
        text = request.casefold()

        scope = self._scope_score(text, targets)
        dependencies = self._dependency_score(text, targets)
        reasoning = self._reasoning_score(text)
        uncertainty = self._uncertainty_score(text, targets, criteria)
        novelty = self._novelty_score(text, files)
        verification = self._verification_score(files, criteria)

        assessment = ComplexityAssessment(
            scope=scope,
            dependencies=dependencies,
            reasoning=reasoning,
            uncertainty=uncertainty,
            novelty=novelty,
            verification=verification,
            explanation=self._explanation(
                scope, dependencies, reasoning, uncertainty, novelty, verification
            ),
            decision="execute",
        )
        decision = self.policy.recommend(assessment, len(targets))
        return assessment.model_copy(update={"decision": decision})

    @staticmethod
    def _scope_score(text: str, expected_files: list[str]) -> int:
        if any(marker in text for marker in _BROAD_SCOPE):
            return 5
        operation_count = sum(
            bool(re.search(rf"\b{re.escape(action)}\b", text))
            for action in _MULTI_OPERATION_ACTIONS
        )
        if operation_count >= 3:
            return 5
        if expected_files:
            count = len(set(expected_files))
        else:
            objectives = re.split(
                r";|\n|\b(?:and then|then|also|additionally|plus|and)\b",
                text,
            )
            count = max(1, sum(bool(part.strip()) for part in objectives))
        if count <= 1:
            return 1
        if count <= 3:
            return 2
        if count <= 5:
            return 3
        if count <= 8:
            return 4
        return 5

    @staticmethod
    def _dependency_score(text: str, expected_files: list[str]) -> int:
        if expected_files:
            areas = {
                Path(path).parts[0] if len(Path(path).parts) > 1 else "(root)"
                for path in expected_files
            }
            count = len(areas)
        else:
            count = sum(
                any(
                    re.search(rf"(?<!\w){re.escape(term)}(?!\w)", text)
                    for term in terms
                )
                for terms in _SUBSYSTEMS.values()
            )
        return min(5, max(1, count))

    @staticmethod
    def _reasoning_score(text: str) -> int:
        marker_count = sum(marker in text for marker in _REASONING_MARKERS)
        if marker_count == 0:
            return 1
        return min(5, marker_count + 2)

    @staticmethod
    def _uncertainty_score(
        text: str,
        expected_files: list[str],
        acceptance_criteria: list[str],
    ) -> int:
        if any(marker in text for marker in _VAGUE_REQUEST):
            return 5
        has_path = bool(re.search(r"(?:[\w.-]+[\\/])+[\w.-]+", text))
        if not acceptance_criteria and not expected_files and not has_path:
            return 3 if len(text.split()) >= 5 else 4
        if not acceptance_criteria:
            return 2
        return 1

    @staticmethod
    def _novelty_score(text: str, repository_files: list[str]) -> int:
        marker_count = sum(marker in text for marker in _NOVELTY_MARKERS)
        if marker_count:
            return min(5, marker_count + 3)
        return 2 if repository_files else 3

    @staticmethod
    def _verification_score(
        repository_files: list[str],
        acceptance_criteria: list[str],
    ) -> int:
        has_tests = any(
            "test" in Path(path).name.casefold()
            or "tests" in {part.casefold() for part in Path(path).parts}
            for path in repository_files
        )
        if acceptance_criteria and has_tests:
            return 1
        if acceptance_criteria:
            return 2
        if has_tests:
            return 3
        return 5

    @staticmethod
    def _explanation(
        scope: int,
        dependencies: int,
        reasoning: int,
        uncertainty: int,
        novelty: int,
        verification: int,
    ) -> str:
        return (
            "Heuristic estimates (1=low, 5=high): "
            f"scope={scope}, dependencies={dependencies}, reasoning={reasoning}, "
            f"uncertainty={uncertainty}, novelty={novelty}, verification={verification}. "
            "Scores are based on request wording, supplied file/acceptance details, "
            "and repository file/test presence; review them before execution."
        )
