import subprocess
from pathlib import Path


def git_status(workspace_root: Path) -> str:
    try:
        result = subprocess.run(
            ["git", "status", "--short", "--branch"],
            cwd=workspace_root,
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        return f"Error running git status: {error}"
    if result.returncode != 0:
        return result.stderr.strip() or f"Git exited with code {result.returncode}"
    return result.stdout.strip() or "Working tree is clean."

def git_discover_repository_content(workspace_root: Path) -> str:
    try:
        result = subprocess.run(
            ["git", "ls-files"],
            cwd=workspace_root,
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        return f"Error running git ls-files: {error}"
    if result.returncode != 0:
        return result.stderr.strip() or f"Git exited with code {result.returncode}"
    return result.stdout.strip() or "No tracked files found."




def git_log(workspace_root: Path, max_entries: int = 10) -> str:
    try:
        result = subprocess.run(
            ["git", "log", f"--max-count={max_entries}", "--pretty=format:%h %ad %s", "--date=short"],
            cwd=workspace_root,
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        return f"Error running git log: {error}"
    if result.returncode != 0:
        return result.stderr.strip() or f"Git exited with code {result.returncode}"
    return result.stdout.strip() or "No commits found."

def git_diff(workspace_root: Path, file_path: str) -> str:
    try:
        result = subprocess.run(
            ["git", "diff", "--", file_path],
            cwd=workspace_root,
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        return f"Error running git diff: {error}"
    if result.returncode != 0:
        return result.stderr.strip() or f"Git exited with code {result.returncode}"
    return result.stdout.strip() or f"No changes in {file_path}."

def git_commit(workspace_root: Path, message: str) -> str:
    try:
        result = subprocess.run(
            ["git", "commit", "-am", message],
            cwd=workspace_root,
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        return f"Error running git commit: {error}"
    if result.returncode != 0:
        return result.stderr.strip() or f"Git exited with code {result.returncode}"
    return result.stdout.strip() or "No changes to commit."

def git_push(workspace_root: Path, remote: str = "origin", branch: str = "main") -> str:
    try:
        result = subprocess.run(
            ["git", "push", remote, branch],
            cwd=workspace_root,
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        return f"Error running git push: {error}"
    if result.returncode != 0:
        return result.stderr.strip() or f"Git exited with code {result.returncode}"
    return result.stdout.strip() or "Push successful."
def git_pull(workspace_root: Path, remote: str = "origin", branch: str = "main") -> str:
    try:
        result = subprocess.run(
            ["git", "pull", remote, branch],
            cwd=workspace_root,
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        return f"Error running git pull: {error}"
    if result.returncode != 0:
        return result.stderr.strip() or f"Git exited with code {result.returncode}"
    return result.stdout.strip() or "Pull successful."

def git_checkout(workspace_root: Path, branch: str) -> str:
    try:
        result = subprocess.run(
            ["git", "checkout", branch],
            cwd=workspace_root,
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        return f"Error running git checkout: {error}"
    if result.returncode != 0:
        return result.stderr.strip() or f"Git exited with code {result.returncode}"
    return result.stdout.strip() or f"Checked out to {branch}."
