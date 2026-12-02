from __future__ import annotations

from fnmatch import fnmatch
from pathlib import Path

from repository.scanner import list_repository_files
from safety.permissions import WorkspacePermissions
from tools.changes import ChangeStore
from tools.filesystem import (
    MAX_LINE_CHARS,
    _ignored_path,
    _load_effective_content,
    _visible_files,
)

MAX_GREP_RESULTS = 20
MAX_FILE_RESULTS = 100


def grep(
    workspace_root: Path,
    pattern: str,
    path: str | None = None,
    *,
    change_store: ChangeStore | None = None,
) -> str:
    if not pattern.strip():
        return "Error: search pattern cannot be empty."

    root = workspace_root.resolve()
    permissions = WorkspacePermissions(root)
    target: Path | None = None
    if path is not None:
        target, error = _resolve_search_path(root, path, allow_missing=True)
        if error:
            return error

    files, error = _visible_files(root, change_store)
    if error:
        return error
    assert files is not None
    if target is not None:
        relative = target.relative_to(root).as_posix()
        if relative == ".":
            relative = ""
        if _ignored_path(relative):
            return f"No matches found for: {pattern}"
        pending_paths = set()
        if change_store:
            pending_paths = {
                proposal.path
                for proposal in change_store.pending.values()
                if proposal.task_id == change_store.active_task_id
            }
        if (
            (target.exists() and target.is_dir())
            or any(
                candidate.startswith(relative.rstrip("/") + "/")
                for candidate in pending_paths
            )
        ):
            prefix = relative.rstrip("/") + "/" if relative else ""
            if prefix:
                files = [candidate for candidate in files if candidate.startswith(prefix)]
        else:
            if not target.exists() and relative not in pending_paths:
                return f"Error: path does not exist: {path}"
            files = [relative] if relative in files or relative in pending_paths else []

    results: list[str] = []
    total_matches = 0
    for relative in files:
        if _ignored_path(relative):
            continue
        try:
            candidate = permissions.resolve(relative)
        except (OSError, RuntimeError, ValueError) as error:
            return f"Error: invalid path: {error}"
        if (
            not permissions.contains(candidate)
            or permissions.is_blocked(candidate)
            or permissions.is_secret(candidate)
        ):
            continue
        if candidate.exists() and not candidate.is_file():
            continue
        _, content, load_error = _load_effective_content(
            root,
            relative,
            change_store,
            allow_missing=True,
        )
        if load_error:
            if load_error.endswith("is a binary file."):
                continue
            return load_error
        if content is None:
            continue
        for line_number, line in enumerate(
            content.replace("\r\n", "\n").splitlines(),
            start=1,
        ):
            if pattern.casefold() not in line.casefold():
                continue
            total_matches += 1
            if len(results) < MAX_GREP_RESULTS:
                text = line.strip()
                if len(text) > MAX_LINE_CHARS:
                    text = text[:MAX_LINE_CHARS] + "…[line truncated]"
                results.append(f"{relative}:{line_number}: {text}")

    if not results:
        return f"No matches found for: {pattern}"
    if total_matches > MAX_GREP_RESULTS:
        results.append(f"{total_matches - MAX_GREP_RESULTS} more matches")
    return "\n".join(results)


def _resolve_search_path(
    workspace_root: Path,
    path: str,
    *,
    allow_missing: bool = False,
) -> tuple[Path | None, str | None]:
    permissions = WorkspacePermissions(workspace_root)
    try:
        target = permissions.resolve(path)
    except (OSError, RuntimeError, ValueError) as error:
        return None, f"Error: invalid path: {error}"
    if not permissions.contains(target):
        return None, "Error: access is limited to the workspace directory."
    if permissions.is_secret(target):
        return None, "Error: secret files cannot be searched."
    if permissions.is_blocked(target):
        return None, "Error: access to this path is blocked."
    if not allow_missing and not target.exists():
        return None, f"Error: path does not exist: {path}"
    return target, None


def search_code(
    workspace_root: Path,
    query: str,
    change_store: ChangeStore | None = None,
) -> str:
    return grep(workspace_root, query, change_store=change_store)


def find_files(workspace_root: Path, pattern: str) -> str:
    if not pattern.strip():
        return "Error: file pattern cannot be empty."
    normalized_pattern = pattern.replace("\\", "/")
    if normalized_pattern.startswith("/") or normalized_pattern.startswith(".."):
        return "Error: path patterns must stay inside the workspace."

    root = workspace_root.resolve()
    permissions = WorkspacePermissions(root)
    try:
        paths = set(list_repository_files(root))
    except RuntimeError as error:
        return f"Error: {error}"
    for relative in list(paths):
        parts = Path(relative).parts
        for index in range(1, len(parts)):
            paths.add(Path(*parts[:index]).as_posix() + "/")
    matches = []
    for relative in sorted(paths, key=str.casefold):
        normalized = relative.rstrip("/")
        if _ignored_path(normalized):
            continue
        try:
            candidate = permissions.resolve(normalized)
        except (OSError, RuntimeError, ValueError) as error:
            return f"Error: invalid path: {error}"
        if (
            not permissions.contains(candidate)
            or permissions.is_blocked(candidate)
            or permissions.is_secret(candidate)
        ):
            continue
        if fnmatch(relative, normalized_pattern):
            matches.append(relative)
    if not matches:
        return f"No files or folders found for pattern: {pattern}"
    omitted = max(0, len(matches) - MAX_FILE_RESULTS)
    output = matches[:MAX_FILE_RESULTS]
    if omitted:
        output.append(f"{omitted} more matches")
    return "\n".join(output)
