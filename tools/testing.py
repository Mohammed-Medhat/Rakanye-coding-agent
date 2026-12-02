import os
import shlex
import subprocess
import sys
import uuid
from pathlib import Path

from reliability_config import TEST_TAIL_LINES

ALLOWED_TEST_PREFIXES = (
    ("python", "-m", "unittest"),
    ("python", "-m", "pytest"),
)
SAFE_FLAGS = {"-q", "-v", "-x", "--tb=short", "--tb=line", "discover"}
VALUE_FLAGS = {"-k", "-s"}  # -k expression, -s start directory (unittest)
TIMEOUT = 60
SANDBOX_IMAGE = "agent-sandbox"
USE_DOCKER = os.getenv("AGENT_SANDBOX") == "docker"


def _inside(root: Path, value: str) -> bool:
    return (root / value.strip("\"'")).resolve().is_relative_to(root.resolve())


def _validate(root: Path, command: str) -> list[str]:
    try:
        arguments = shlex.split(command, posix=False)
    except ValueError as error:
        raise ValueError(f"cannot parse command: {error}")
    if tuple(arguments[:3]) not in ALLOWED_TEST_PREFIXES:
        raise ValueError("only bounded unittest or pytest commands are allowed.")

    rest, i = arguments[3:], 0
    while i < len(rest):
        arg = rest[i]
        if arg in SAFE_FLAGS or arg.startswith("--maxfail="):
            pass
        elif arg in VALUE_FLAGS:
            i += 1
            if i >= len(rest):
                raise ValueError(f"{arg} needs a value.")
            if arg == "-s" and not _inside(root, rest[i]):
                raise ValueError(f"path outside workspace: {rest[i]}")
        elif arg.startswith("-"):
            raise ValueError(f"flag not allowed: {arg}")  # blocks -p, -c, --rootdir, --pyargs
        elif not _inside(root, arg):
            raise ValueError(f"path outside workspace: {arg}")
        i += 1

    if arguments[2] == "pytest":
        arguments += ["-p", "no:cacheprovider"]
    return arguments


def _clean_env() -> dict[str, str]:
    # Pass only what Python needs; no API keys, tokens or cloud credentials.
    keep = ("PATH", "SYSTEMROOT", "TEMP", "TMP")  # Windows needs SYSTEMROOT
    env = {k: os.environ[k] for k in keep if k in os.environ}
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    return env


def _run_local(root: Path, arguments: list[str]) -> subprocess.CompletedProcess:
    arguments = [sys.executable, *arguments[1:]]
    return subprocess.run(
        arguments, cwd=root, env=_clean_env(), capture_output=True,
        text=True, timeout=TIMEOUT, check=False,
    )


def _run_docker(root: Path, arguments: list[str]) -> subprocess.CompletedProcess:
    name = f"agent-test-{uuid.uuid4().hex[:8]}"
    command = [
        "docker", "run", "--rm", "--name", name,
        "--network", "none", "--memory", "512m", "--cpus", "1",
        "--pids-limit", "128", "--read-only", "--tmpfs", "/tmp",
        "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
        "-e", "PYTHONDONTWRITEBYTECODE=1",
        "-v", f"{root.resolve()}:/workspace:ro", "-w", "/workspace",
        SANDBOX_IMAGE, *arguments,
    ]
    try:
        return subprocess.run(command, capture_output=True, text=True,
                              timeout=TIMEOUT, check=False)
    except subprocess.TimeoutExpired:
        subprocess.run(["docker", "kill", name], capture_output=True, check=False)
        raise


def run_python_tests(workspace_root: Path, command: str = "python -m unittest discover") -> str:
    try:
        arguments = _validate(workspace_root, command)
    except ValueError as error:
        return f"Refused: {error}"
    try:
        runner = _run_docker if USE_DOCKER else _run_local
        result = runner(workspace_root, arguments)
    except subprocess.TimeoutExpired:
        return f"Tests timed out after {TIMEOUT}s."
    except OSError as error:
        return f"Error running tests: {error}"

    output = (result.stdout + "\n" + result.stderr).strip()
    lines = output.splitlines()
    failure_start = next(
        (
            index for index, line in enumerate(lines)
            if line.startswith(("FAIL:", "ERROR:", "FAILURES", "ERRORS"))
        ),
        None,
    )
    failures: list[str] = []
    if failure_start is not None:
        failures = lines[failure_start:min(len(lines), failure_start + 2)]
    tail = lines[-TEST_TAIL_LINES:]
    retained = failures + [
        line for line in tail if line not in failures
    ]
    return f"Exit code: {result.returncode}\n" + "\n".join(retained)