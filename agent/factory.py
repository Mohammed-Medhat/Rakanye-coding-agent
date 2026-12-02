import os
import time
from collections.abc import Callable
from pathlib import Path

from pydantic_ai import Agent

from llm.factory import LLMFactory
from skills.skill_manager import SkillManager
from tools.changes import ChangeStore
from tools.filesystem import (
    MAX_READ_LINES,
    create_workspace_file,
    edit_workspace_file,
    get_file_info as get_file_info_helper,
    list_workspace_files,
    outline_workspace_file,
    read_workspace_file,
)
from tools.git import git_status as git_status_helper
from tools.search import find_files as find_files_helper, grep as grep_helper
from tools.tool_call_guard import ToolCallGuard
from tools.testing import run_python_tests
from planning.task_executor import VerificationReport
from agent.tracing import append_trace


def resolve_workspace_root() -> Path:
    configured_root = os.getenv("RAKANYE_WORKSPACE")
    if configured_root is None or not configured_root.strip():
        return Path(__file__).resolve().parents[1]

    workspace_root = Path(configured_root).expanduser().resolve()
    if not workspace_root.is_dir():
        raise ValueError(
            f"RAKANYE_WORKSPACE must point to an existing directory: {workspace_root}"
        )
    return workspace_root


WORKSPACE_ROOT = resolve_workspace_root()


def create_agent(
    model_name: str,
    base_url: str,
    skills: SkillManager,
    store: ChangeStore,
    *,
    llm_factory: LLMFactory | None = None,
) -> Agent:
    model_factory = llm_factory or LLMFactory.from_env()
    model = model_factory.create_model_for_name(model_name, base_url)
    workspace_root = store.root
    tool_guard = ToolCallGuard()

    agent = Agent(
        model,
        system_prompt=(
            "You are a coding assistant. Start with the requested task. Inspect relevant "
            f"code using read_file (up to {MAX_READ_LINES} lines), grep, and outline_file. "
            "Propose focused edits with edit_file or create_file. Report only outcomes "
            "confirmed by tools. Follow supplied project and skill instructions. "
            "Load an applicable skill when needed."
        ),
    )

    def invoke_tool(
        name: str,
        arguments: dict[str, object],
        operation: Callable[[], str],
    ) -> str:
        blocked, warning = tool_guard.begin(
            store.active_task_id,
            name,
            arguments,
        )
        if blocked:
            if store.active_task_id is not None:
                append_trace(
                    store.active_task_id,
                    workspace_root,
                    {
                        "event": "tool_call",
                        "name": name,
                        "ok": False,
                        "error": blocked,
                        "seconds": 0.0,
                    },
                )
            return blocked
        started = time.perf_counter()
        try:
            result = operation()
        except Exception as error:
            if store.active_task_id is not None:
                append_trace(
                    store.active_task_id,
                    workspace_root,
                    {
                        "event": "tool_call",
                        "name": name,
                        "ok": False,
                        "error": f"{type(error).__name__}: {error}",
                        "seconds": round(time.perf_counter() - started, 3),
                    },
                )
            raise
        if store.active_task_id is not None:
            append_trace(
                store.active_task_id,
                workspace_root,
                {
                    "event": "tool_call",
                    "name": name,
                    "ok": not result.startswith(("Error:", "Refused:")),
                    "error": result[:300]
                    if result.startswith(("Error:", "Refused:"))
                    else None,
                    "seconds": round(time.perf_counter() - started, 3),
                },
            )
        if result.startswith(("Error:", "Refused:")):
            lines = result.splitlines()
            result = "\n".join(lines[:2])
            if len(result) > 400:
                result = result[:397] + "..."
        if warning:
            return f"{result}\n{warning}"
        return result

    @agent.tool_plain
    def load_skill(name: str) -> str:
        """Load the full instructions of a skill by name."""
        return invoke_tool(
            "load_skill",
            {"name": name},
            lambda: skills.load(name),
        )

    @agent.tool_plain
    def list_dir(path: str = ".", depth: int = 2) -> str:
        """List a bounded tree of workspace paths."""
        return invoke_tool(
            "list_dir",
            {"path": path, "depth": depth},
            lambda: list_workspace_files(
                workspace_root,
                path,
                depth,
                change_store=store,
            ),
        )

    @agent.tool_plain
    def read_file(
        path: str,
        start: int = 1,
        end: int = MAX_READ_LINES,
        symbol: str | None = None,
    ) -> str:
        """Read a bounded line range, defaulting to the beginning of the file."""
        return invoke_tool(
            "read_file",
            {"path": path, "start": start, "end": end, "symbol": symbol},
            lambda: read_workspace_file(
                workspace_root,
                path,
                start,
                end,
                symbol=symbol,
                change_store=store,
            ),
        )

    @agent.tool_plain
    def outline_file(path: str) -> str:
        """List function, class, and method names with line ranges."""
        return invoke_tool(
            "outline_file",
            {"path": path},
            lambda: outline_workspace_file(workspace_root, path, store),
        )

    @agent.tool_plain
    def grep(pattern: str, path: str | None = None) -> str:
        """Search effective workspace text and return at most 20 matches."""
        return invoke_tool(
            "grep",
            {"pattern": pattern, "path": path},
            lambda: grep_helper(
                workspace_root,
                pattern,
                path,
                change_store=store,
            ),
        )

    @agent.tool_plain
    def edit_file(path: str, old: str, new: str) -> str:
        """Propose an exact, validated edit to an existing effective file."""
        return invoke_tool(
            "edit_file",
            {"path": path, "old": old, "new": new},
            lambda: edit_workspace_file(workspace_root, path, old, new, store),
        )

    @agent.tool_plain
    def create_file(path: str, content: str) -> str:
        """Propose a validated new file; existing files cannot be overwritten."""
        return invoke_tool(
            "create_file",
            {"path": path, "content": content},
            lambda: create_workspace_file(workspace_root, path, content, store),
        )

    @agent.tool_plain
    def get_file_info(path: str) -> str:
        """Get type, size, permissions, and modification time for a workspace path."""
        return invoke_tool(
            "get_file_info",
            {"path": path},
            lambda: get_file_info_helper(workspace_root, path),
        )

    @agent.tool_plain
    def find_files(pattern: str) -> str:
        """Find workspace paths using a bounded glob search."""
        return invoke_tool(
            "find_files",
            {"pattern": pattern},
            lambda: find_files_helper(workspace_root, pattern),
        )

    @agent.tool_plain
    def git_status() -> str:
        """Return the current Git status."""
        return invoke_tool(
            "git_status",
            {},
            lambda: git_status_helper(workspace_root),
        )

    @agent.tool_plain
    def run_tests(command: str = "python -m unittest discover") -> str:
        """Run a bounded test command inside the workspace."""

        def run() -> str:
            if store.active_task_id is not None and not store.agent_tests_allowed:
                return "Refused: task tests are run by the orchestrator after approval."
            return run_python_tests(workspace_root, command)

        return invoke_tool("run_tests", {"command": command}, run)

    return agent


def create_verifier_agent(
    model_name: str,
    base_url: str,
    store: ChangeStore,
    *,
    llm_factory: LLMFactory | None = None,
) -> Agent:
    model_factory = llm_factory or LLMFactory.from_env()
    agent = Agent(
        model_factory.create_model_for_name(model_name, base_url),
        output_type=VerificationReport,
        system_prompt=(
            "Verify the supplied numbered criteria using read-only workspace evidence. "
            "Return one check per criterion. Every failure cites a file and line or test "
            "output. Keep evidence concise."
        ),
    )
    root = store.root

    def invoke_read_tool(name: str, operation: Callable[[], str]) -> str:
        started = time.perf_counter()
        try:
            result = operation()
        except Exception as error:
            if store.active_task_id is not None:
                append_trace(
                    store.active_task_id,
                    root,
                    {
                        "event": "tool_call",
                        "name": name,
                        "ok": False,
                        "error": f"{type(error).__name__}: {error}",
                        "seconds": round(time.perf_counter() - started, 3),
                    },
                )
            raise
        if store.active_task_id is not None:
            append_trace(
                store.active_task_id,
                root,
                {
                    "event": "tool_call",
                    "name": name,
                    "ok": not result.startswith(("Error:", "Refused:")),
                    "error": result[:300]
                    if result.startswith(("Error:", "Refused:"))
                    else None,
                    "seconds": round(time.perf_counter() - started, 3),
                },
            )
        return result

    @agent.tool_plain
    def read_file(
        path: str,
        start: int = 1,
        end: int = MAX_READ_LINES,
        symbol: str | None = None,
    ) -> str:
        """Read a bounded file range, defaulting to the beginning of the file."""
        return invoke_read_tool(
            "read_file",
            lambda: read_workspace_file(
                root,
                path,
                start,
                end,
                symbol=symbol,
                change_store=store,
            ),
        )

    @agent.tool_plain
    def grep(pattern: str, path: str | None = None) -> str:
        """Search workspace text and return bounded matches."""
        return invoke_read_tool(
            "grep",
            lambda: grep_helper(root, pattern, path, change_store=store),
        )

    @agent.tool_plain
    def outline_file(path: str) -> str:
        """List declarations in one workspace file."""
        return invoke_read_tool(
            "outline_file",
            lambda: outline_workspace_file(root, path, store),
        )

    @agent.tool_plain
    def list_dir(path: str = ".", depth: int = 2) -> str:
        """List a bounded tree of workspace paths."""
        return invoke_read_tool(
            "list_dir",
            lambda: list_workspace_files(root, path, depth, change_store=store),
        )

    return agent
