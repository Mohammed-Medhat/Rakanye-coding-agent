import re

from pydantic import BaseModel, Field


class Ability(BaseModel):
    name: str
    description: str
    tool_names: list[str] = Field(default_factory=list)
    keywords: list[str] = Field(default_factory=list)
    available: bool = True


class AbilityRegistry:
    def __init__(self, abilities: list[Ability] | None = None) -> None:
        self._abilities: dict[str, Ability] = {}
        for ability in abilities or []:
            self.register(ability)

    def register(self, ability: Ability) -> None:
        if ability.name in self._abilities:
            raise ValueError(f"Ability '{ability.name}' is already registered.")
        self._abilities[ability.name] = ability

    def get(self, name: str) -> Ability | None:
        return self._abilities.get(name)

    def names(self, *, available_only: bool = False) -> list[str]:
        return sorted(
            name
            for name, ability in self._abilities.items()
            if not available_only or ability.available
        )

    def missing(self, required_abilities: list[str]) -> list[str]:
        return sorted(
            name
            for name in set(required_abilities)
            if name not in self._abilities or not self._abilities[name].available
        )

    def infer_required(self, request: str) -> list[str]:
        normalized = request.casefold()
        required = []
        for name, ability in self._abilities.items():
            if any(
                re.search(rf"(?<!\w){re.escape(keyword.casefold())}(?!\w)", normalized)
                for keyword in ability.keywords
            ):
                required.append(name)
        return sorted(required)

    def describe(self, *, available_only: bool = False) -> str:
        abilities = [
            ability
            for ability in self._abilities.values()
            if not available_only or ability.available
        ]
        if not abilities:
            return "(no abilities registered)"
        return "\n".join(
            f"- {ability.name}{' [unavailable]' if not ability.available else ''}: "
            f"{ability.description}"
            for ability in sorted(abilities, key=lambda item: item.name)
        )


def create_default_registry() -> AbilityRegistry:
    return AbilityRegistry([
        Ability(
            name="workspace.read",
            description="Read UTF-8 files within the workspace.",
            tool_names=["read_file", "outline_file"],
            keywords=["read", "inspect code", "inspect file", "open file"],
        ),
        Ability(
            name="workspace.change",
            description="Propose file changes for the user to review and approve.",
            tool_names=["edit_file", "create_file"],
            keywords=["edit", "write", "implement", "fix", "add", "create", "modify", "update", "refactor"],
        ),
        Ability(
            name="workspace.search",
            description="Search workspace file contents.",
            tool_names=["grep"],
            keywords=["search code", "search for", "grep", "find usage"],
        ),
        Ability(
            name="workspace.files",
            description="List a bounded workspace tree and find paths by pattern.",
            tool_names=["list_dir", "find_files"],
            keywords=["list files", "find files", "locate files"],
        ),
        Ability(
            name="workspace.metadata",
            description="Read file and directory metadata.",
            tool_names=["get_file_info"],
            keywords=["file info", "file size", "modified time"],
        ),
        Ability(
            name="git.status",
            description="Read the current Git status.",
            tool_names=["git_status"],
            keywords=["git status", "working tree"],
        ),
        Ability(
            name="tests.run",
            description="Run bounded unittest or pytest commands.",
            tool_names=["run_tests"],
            keywords=["test", "tests", "pytest", "unittest", "verify"],
        ),
        Ability(
            name="skills.load",
            description="Discover and load local SKILL.md instructions.",
            tool_names=["load_skill"],
            keywords=["skill", "skill.md"],
        ),
        Ability(
            name="web.search",
            description="Search the internet for current information.",
            keywords=[
                "web search",
                "search the web",
                "search the internet",
                "browse the web",
                "online search",
            ],
            available=False,
        ),
        Ability(
            name="python.execute",
            description="Execute arbitrary Python supplied by the user or model.",
            keywords=["execute python", "run python code", "arbitrary python"],
            available=False,
        ),
    ])
