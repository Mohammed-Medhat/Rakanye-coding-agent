from __future__ import annotations

import ast
import importlib
import json
import re
from datetime import datetime
from pathlib import Path
import stat

try:
    import tomllib
except ModuleNotFoundError:
    tomllib = importlib.import_module("tomli")

import yaml

from repository.scanner import (
    IGNORED_DIRECTORIES,
    filter_ignored_paths,
    list_repository_files,
)
from reliability_config import READ_FILE_MAX_LINES
from safety.permissions import WorkspacePermissions
from tools.changes import ChangeStore

MAX_READ_LINES = READ_FILE_MAX_LINES
MAX_READ_BYTES = 1_000_000
MAX_LIST_ENTRIES = 100
MAX_EDIT_LINES = 60
MAX_LINE_CHARS = 300


def _resolve_path(
    workspace_root: Path,
    path: str,
    *,
    allow_missing: bool = False,
) -> tuple[Path | None, str | None]:
    permissions = WorkspacePermissions(workspace_root)
    if not path.strip():
        return None, "Error: path cannot be empty."
    try:
        target = permissions.resolve(path)
    except (OSError, RuntimeError, ValueError) as error:
        return None, f"Error: invalid path: {error}"
    if not permissions.contains(target):
        return None, "Error: access is limited to the workspace directory."
    if permissions.is_secret(target):
        return None, "Error: secret files cannot be read or changed."
    if permissions.is_blocked(target):
        return None, "Error: access to this path is blocked."
    if not allow_missing and not target.exists():
        return None, f"Error: path does not exist: {path}"
    return target, None


def _is_binary(data: bytes) -> bool:
    sample = data[:8192]
    if b"\0" in data:
        return True
    controls = sum(
        byte < 9 or 13 < byte < 32
        for byte in sample
    )
    return bool(sample) and controls / len(sample) > 0.1


def _load_effective_content(
    workspace_root: Path,
    path: str,
    change_store: ChangeStore | None,
    *,
    allow_missing: bool = False,
    strict_utf8: bool = False,
) -> tuple[Path | None, str | None, str | None]:
    target, error = _resolve_path(workspace_root, path, allow_missing=allow_missing)
    if error:
        return None, None, error
    assert target is not None
    if target.exists() and not target.is_file():
        return None, None, f"Error: not a file: {path}"

    try:
        effective = change_store.effective_content(str(target)) if change_store else None
    except (ValueError, OSError, RuntimeError) as error:
        return None, None, f"Error: {error}"
    if effective is not None:
        data = effective.encode("utf-8")
        if len(data) > MAX_READ_BYTES:
            return None, None, f"Error: {path} exceeds the 1 MB size limit."
        if "\0" in effective:
            return None, None, f"Error: {path} is a binary file."
        return target, effective, None

    if not target.exists():
        if allow_missing:
            return target, None, None
        return None, None, f"Error: file does not exist: {path}"

    try:
        data = target.read_bytes()
    except OSError as error:
        return None, None, f"Error reading {path}: {error}"
    if len(data) > MAX_READ_BYTES:
        return None, None, f"Error: {path} exceeds the 1 MB size limit."
    if _is_binary(data):
        return None, None, f"Error: {path} is a binary file."
    try:
        content = data.decode("utf-8", errors="strict" if strict_utf8 else "replace")
    except UnicodeDecodeError:
        return None, None, f"Error: {path} is not valid UTF-8 text."
    return target, content, None


def _visible_files(
    workspace_root: Path,
    change_store: ChangeStore | None,
) -> tuple[list[str] | None, str | None]:
    try:
        files = set(list_repository_files(workspace_root))
    except RuntimeError as error:
        return None, f"Error: {error}"
    if change_store:
        pending_paths = {
            proposal.path
            for proposal in change_store.pending.values()
            if proposal.task_id == change_store.active_task_id
        }
        try:
            files.update(filter_ignored_paths(workspace_root, pending_paths))
        except RuntimeError as error:
            return None, f"Error: {error}"
    return sorted(files, key=str.casefold), None


def _ignored_path(path: str) -> bool:
    return bool(
        IGNORED_DIRECTORIES.intersection(part.casefold() for part in Path(path).parts)
    )


def list_workspace_files(
    workspace_root: Path,
    directory: str = ".",
    depth: int = 2,
    *,
    change_store: ChangeStore | None = None,
) -> str:
    if depth < 0:
        return "Error: depth must be zero or greater."
    target, error = _resolve_path(workspace_root, directory)
    if error:
        return error
    assert target is not None
    if not target.is_dir():
        return f"Error: not a directory: {directory}"
    files, error = _visible_files(workspace_root, change_store)
    if error:
        return error
    assert files is not None

    root = workspace_root.resolve()
    root_relative = target.relative_to(root).as_posix()
    root_relative = "" if root_relative == "." else root_relative
    entries: dict[str, bool] = {}
    permissions = WorkspacePermissions(root)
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
        relative_parts = Path(relative).parts
        base_parts = Path(root_relative).parts if root_relative else ()
        if relative_parts[: len(base_parts)] != base_parts:
            continue
        child_parts = relative_parts[len(base_parts) :]
        if not child_parts:
            continue
        if len(child_parts) > depth and depth >= 0:
            child_parts = child_parts[:depth]
        for index in range(1, len(child_parts) + 1):
            entry = Path(*child_parts[:index]).as_posix()
            is_directory = index < len(relative_parts) - len(base_parts)
            if not is_directory:
                is_directory = candidate.is_dir()
            entries[entry] = is_directory

    root_label = target.name or "."
    output = [f"{root_label}/"]
    ordered_entries = sorted(
        entries.items(),
        key=lambda item: (item[0].count("/"), item[0].casefold()),
    )
    omitted = max(0, len(ordered_entries) - MAX_LIST_ENTRIES)
    for name, is_directory in ordered_entries[:MAX_LIST_ENTRIES]:
        level = name.count("/")
        leaf = name.rsplit("/", 1)[-1] + ("/" if is_directory else "")
        output.append(f"{'  ' * level}├── {leaf}")
    if omitted:
        output.append(f"... {omitted} more entries")
    if len(output) == 1:
        return f"{root_label}/\n(empty directory)"
    return "\n".join(output)


def read_workspace_file(
    workspace_root: Path,
    path: str,
    start: int,
    end: int,
    *,
    symbol: str | None = None,
    change_store: ChangeStore | None = None,
) -> str:
    if start < 1 or end < 1:
        return "Error: start and end must be 1-based positive line numbers."
    if end < start:
        return "Error: end must be greater than or equal to start."
    target, content, error = _load_effective_content(
        workspace_root,
        path,
        change_store,
    )
    if error:
        return error
    assert target is not None and content is not None
    normalized = content.replace("\r\n", "\n")
    lines = normalized.splitlines()
    total_lines = len(lines)
    selected_start = start
    selected_end = end
    remaining_end = total_lines

    if symbol:
        if target.suffix.casefold() != ".py":
            return "Error: symbol lookup is supported only for Python files."
        try:
            tree = ast.parse(normalized, filename=str(target))
        except SyntaxError as error:
            return f"Error: Python syntax error at line {error.lineno}: {error.msg}."
        matches = [
            node
            for node in ast.walk(tree)
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
            and node.name == symbol
        ]
        if not matches:
            return f"Error: symbol '{symbol}' was not found in {path}."
        if len(matches) > 1:
            locations = ", ".join(str(node.lineno) for node in matches)
            return f"Error: symbol '{symbol}' is ambiguous at lines {locations}."
        selected_start = matches[0].lineno
        selected_end = matches[0].end_lineno or selected_start
        remaining_end = selected_end

    if selected_start > total_lines:
        return (
            f"Error: start line {selected_start} is past the end of the file "
            f"({total_lines} lines)."
        )
    capped_end = min(selected_end, selected_start + MAX_READ_LINES - 1)
    actual_end = min(capped_end, total_lines)
    displayed = []
    for line_number in range(selected_start, actual_end + 1):
        text = lines[line_number - 1]
        if len(text) > MAX_LINE_CHARS:
            text = text[:MAX_LINE_CHARS] + "…[line truncated]"
        displayed.append(f"{line_number:02}→{text}")

    message = []
    if end - start + 1 > MAX_READ_LINES and not symbol:
        message.append(f"Requested range limited to {MAX_READ_LINES} lines.")
    message.extend(displayed)
    footer = f"Showing lines {selected_start}-{actual_end} of {total_lines}."
    if actual_end < remaining_end:
        footer += f" Continue with start={actual_end + 1}."
    message.append(footer)
    return "\n".join(message)


def _numbered_text(text: str, first_line: int) -> str:
    return "\n".join(
        f"{line_number:02}→{line}"
        for line_number, line in enumerate(text.splitlines(), start=first_line)
    )


def _validate_source(path: Path, content: str) -> str | None:
    suffix = path.suffix.casefold()
    try:
        if suffix == ".py":
            ast.parse(content, filename=str(path))
        elif suffix == ".json":
            json.loads(content)
        elif suffix == ".toml":
            tomllib.loads(content)
        elif suffix in {".yaml", ".yml"}:
            yaml.safe_load(content)
    except SyntaxError as error:
        return f"Invalid Python at line {error.lineno}: {error.msg}."
    except json.JSONDecodeError as error:
        return f"Invalid JSON at line {error.lineno}: {error.msg}."
    except tomllib.TOMLDecodeError as error:
        return f"Invalid TOML: {' '.join(str(error).split())}."
    except yaml.YAMLError as error:
        mark = getattr(error, "problem_mark", None)
        problem = getattr(error, "problem", None) or str(error)
        if mark is not None:
            return f"Invalid YAML at line {mark.line + 1}: {' '.join(problem.split())}."
        return f"Invalid YAML: {' '.join(problem.split())}."
    return None


def _all_matches(content: str, old: str) -> list[int]:
    matches = []
    cursor = 0
    while True:
        position = content.find(old, cursor)
        if position < 0:
            return matches
        matches.append(position)
        cursor = position + 1


def _suggest_whitespace_match(content: str, old: str) -> list[str]:
    words = [part for part in re.split(r"\s+", old.strip()) if part]
    if not words:
        return []
    pattern = r"\s+".join(re.escape(word) for word in words)
    return [match.group(0) for match in re.finditer(pattern, content)]


def _original_offset(content: str, normalized_offset: int) -> int:
    original_offset = 0
    current_offset = 0
    while current_offset < normalized_offset:
        if content.startswith("\r\n", original_offset):
            original_offset += 2
        else:
            original_offset += 1
        current_offset += 1
    return original_offset


def edit_workspace_file(
    workspace_root: Path,
    path: str,
    old: str,
    new: str,
    change_store: ChangeStore,
) -> str:
    old_lines = old.splitlines()
    if old_lines and all(re.match(r"^\s*\d+→", line) for line in old_lines):
        return "Error: old must not include line numbers."
    if old == new or old.replace("\r\n", "\n") == new.replace("\r\n", "\n"):
        return "Error: old and new are identical; no-op edits are not allowed."
    if len(old_lines) > MAX_EDIT_LINES:
        return f"Error: old text exceeds {MAX_EDIT_LINES} lines; edit smaller pieces."

    target, effective, error = _load_effective_content(
        workspace_root,
        path,
        change_store,
        allow_missing=True,
        strict_utf8=True,
    )
    if error:
        return error
    assert target is not None
    if effective is None:
        return f"Error: file does not exist: {path}; use create_file."

    normalized = effective.replace("\r\n", "\n")
    old_normalized = old.replace("\r\n", "\n")
    new_normalized = new.replace("\r\n", "\n").replace("\r", "\n")
    positions = _all_matches(normalized, old_normalized)
    if not positions:
        suggestions = _suggest_whitespace_match(normalized, old_normalized)
        if len(suggestions) == 1:
            suggestion = suggestions[0]
            start_line = normalized.count("\n", 0, normalized.find(suggestion)) + 1
            return (
                "Error: no exact match; did you mean:\n"
                + _numbered_text(suggestion, start_line)
            )
        return "Error: old text was not found in effective content."
    if len(positions) > 1:
        line_numbers = [
            str(normalized.count("\n", 0, position) + 1)
            for position in positions
        ]
        return (
            "Error: old text matches multiple locations at lines "
            f"{', '.join(line_numbers)}; include more surrounding lines."
        )

    position = positions[0]
    changed_start = normalized.count("\n", 0, position) + 1
    original_start = _original_offset(effective, position)
    original_end = _original_offset(effective, position + len(old_normalized))
    newline = "\r\n" if "\r\n" in effective else "\n"
    replacement = new_normalized.replace("\n", newline)
    updated = effective[:original_start] + replacement + effective[original_end:]
    had_trailing_newline = effective.endswith(("\n", "\r"))
    if had_trailing_newline and updated and not updated.endswith(("\n", "\r")):
        updated += newline
    elif not had_trailing_newline:
        updated = updated.rstrip("\r\n")
    new_line_count = max(1, len(new_normalized.splitlines()))
    changed_end = changed_start + new_line_count - 1
    new_content = updated
    validation_error = _validate_source(target, new_content)
    if validation_error:
        return f"Error: {validation_error}"

    result = change_store.propose(
        str(target),
        new_content,
        f"Edit lines {changed_start}-{changed_end} in {target.name}.",
    )
    if not result.startswith("Proposed change "):
        return result
    return (
        f"Proposed edit for {target.relative_to(workspace_root.resolve()).as_posix()} "
        f"at lines {changed_start}-{changed_end}.\n{result}\n"
        "Line numbers elsewhere in this file may have changed; use grep or "
        "outline_file again."
    )


def create_workspace_file(
    workspace_root: Path,
    path: str,
    content: str,
    change_store: ChangeStore,
    *,
    reason: str | None = None,
) -> str:
    target, effective, error = _load_effective_content(
        workspace_root,
        path,
        change_store,
        allow_missing=True,
        strict_utf8=True,
    )
    if error:
        return error
    assert target is not None
    if effective is not None or target.exists():
        return f"Error: file already exists: {path}; use edit_file."
    if len(content.encode("utf-8")) > MAX_READ_BYTES:
        return "Error: content exceeds the 1 MB size limit."
    validation_error = _validate_source(target, content)
    if validation_error:
        return f"Error: {validation_error}"
    return change_store.propose(
        str(target),
        content,
        reason or f"Create {target.name}.",
    )


def outline_workspace_file(
    workspace_root: Path,
    path: str,
    change_store: ChangeStore | None = None,
) -> str:
    target, content, error = _load_effective_content(
        workspace_root,
        path,
        change_store,
    )
    if error:
        return error
    assert target is not None and content is not None
    lines = content.replace("\r\n", "\n").splitlines()
    definitions: list[tuple[int, int, str]] = []
    use_regex_fallback = target.suffix.casefold() != ".py"
    if target.suffix.casefold() == ".py":
        try:
            tree = ast.parse(content, filename=str(target))
        except SyntaxError:
            tree = None
            use_regex_fallback = True
        if tree is not None:
            def visit(nodes: list[ast.stmt]) -> None:
                for node in nodes:
                    if isinstance(node, ast.ClassDef):
                        definitions.append(
                            (node.lineno, node.end_lineno or node.lineno, f"class {node.name}")
                        )
                        visit(node.body)
                    elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                        prefix = "async def" if isinstance(node, ast.AsyncFunctionDef) else "def"
                        definitions.append(
                            (node.lineno, node.end_lineno or node.lineno, f"{prefix} {node.name}")
                        )
                        visit(node.body)

            visit(tree.body)
    if use_regex_fallback:
        declaration = re.compile(
            r"^\s*(?:(?:async\s+)?def|class|function)\s+([A-Za-z_$][\w$]*)"
        )
        matches = [
            (number, match.group(0).strip())
            for number, line in enumerate(lines, start=1)
            if (match := declaration.match(line))
        ]
        for index, (start, name) in enumerate(matches):
            end = matches[index + 1][0] - 1 if index + 1 < len(matches) else len(lines)
            definitions.append((start, max(start, end), name))
    if not definitions:
        return f"No functions or classes found in {path}."
    return "\n".join(
        f"{name}: {start}-{end}"
        for start, end, name in definitions[:MAX_LIST_ENTRIES]
    )


def write_workspace_file(workspace_root: Path, path: str, content: str) -> str:
    del workspace_root, path, content
    return "Error: direct writes are disabled; use create_file or edit_file."


def get_file_info(workspace_root: Path, path: str) -> str:
    permissions = WorkspacePermissions(workspace_root)
    if not path.strip():
        return "Error: path cannot be empty."
    try:
        file_path = permissions.resolve(path)
    except (OSError, RuntimeError, ValueError) as error:
        return f"Error: invalid path: {error}"
    if not permissions.contains(file_path):
        return "Error: access is limited to the workspace directory."
    if permissions.is_blocked(file_path):
        return "Error: access to this path is blocked."
    if permissions.is_secret(file_path):
        return "Error: secret file metadata is not available."
    if not file_path.exists():
        return f"Error: path does not exist: {path}"

    try:
        file_stat = file_path.stat()
    except OSError as error:
        return f"Error reading file metadata: {error}"
    if file_path.is_dir():
        file_type = "directory"
    elif file_path.is_file():
        file_type = "file"
    else:
        file_type = "other"

    relative_path = file_path.relative_to(workspace_root.resolve()).as_posix()
    modified = datetime.fromtimestamp(file_stat.st_mtime).astimezone().isoformat(timespec="seconds")
    return "\n".join([
        f"Path: {relative_path}",
        f"Type: {file_type}",
        f"Size: {file_stat.st_size} bytes",
        f"Modified: {modified}",
        f"Permissions: {stat.filemode(file_stat.st_mode)}",
    ])
