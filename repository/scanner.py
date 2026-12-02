import os
from pathlib import Path
import subprocess

from safety.permissions import WorkspacePermissions


IGNORED_DIRECTORIES = {
    ".agent",
    ".git",
    ".next",
    ".pytest_cache",
    ".venv",
    "__pycache__",
    "build",
    "coverage",
    "dist",
    "node_modules",
    "out",
    "target",
    "venv",
}


def filter_ignored_paths(workspace_root: Path, paths: set[str]) -> set[str]:
    files = {
        path.replace("\\", "/")
        for path in paths
        if not IGNORED_DIRECTORIES.intersection(
            part.casefold() for part in Path(path).parts
        )
    }
    if files:
        try:
            ignored_result = subprocess.run(
                ["git", "check-ignore", "--no-index", "-z", "--stdin"],
                cwd=workspace_root,
                input=b"\0".join(os.fsencode(path) for path in files) + b"\0",
                capture_output=True,
                timeout=15,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as error:
            raise RuntimeError(f"Could not check ignored repository files: {error}") from error
        if ignored_result.returncode not in {0, 1}:
            error = os.fsdecode(ignored_result.stderr).strip()
            raise RuntimeError(error or "Could not check Git ignore rules.")
        ignored = {
            os.fsdecode(path)
            for path in ignored_result.stdout.split(b"\0")
            if path
        }
        files.difference_update(ignored)
    return files


def list_repository_files(workspace_root: Path) -> list[str]:
    """List tracked and non-ignored untracked files using Git's ignore rules."""
    try:
        result = subprocess.run(
            [
                "git",
                "ls-files",
                "--cached",
                "--others",
                "--exclude-standard",
                "-z",
            ],
            cwd=workspace_root,
            capture_output=True,
            timeout=15,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        raise RuntimeError(f"Could not scan repository files: {error}") from error

    if result.returncode != 0:
        error = os.fsdecode(result.stderr).strip()
        raise RuntimeError(error or "Could not scan repository files with Git.")

    files = {
        os.fsdecode(path)
        for path in result.stdout.split(b"\0")
        if path
    }
    try:
        files = filter_ignored_paths(workspace_root, files)
    except RuntimeError as error:
        raise RuntimeError(f"Could not check ignored repository files: {error}") from error
    return sorted(files, key=str.lower)


def scan_repository(workspace_root: Path) -> list[str]:
    workspace_root = workspace_root.resolve()
    permissions = WorkspacePermissions(workspace_root)
    files = []
    for relative_path in list_repository_files(workspace_root):
        path = workspace_root / relative_path
        if (
            not path.is_file()
            or not permissions.contains(path)
            or permissions.is_blocked(path)
            or permissions.is_secret(path)
        ):
            continue
        if any(
            part.casefold() in IGNORED_DIRECTORIES
            for part in Path(relative_path).parts
        ):
            continue
        files.append(Path(relative_path).as_posix())
    return files
