import argparse
from pathlib import Path
import subprocess
import sys


def main() -> int:
    parser = argparse.ArgumentParser(description="Run tests in the benchmark workspace.")
    parser.add_argument("--workspace-path", required=True, type=Path)
    args = parser.parse_args()

    workspace_root = args.workspace_path.expanduser().resolve()
    if not workspace_root.is_dir() or not (workspace_root / ".git").is_dir():
        parser.error(f"not a prepared Git workspace: {workspace_root}")

    return subprocess.run(
        [sys.executable, "-m", "unittest", "discover", "-v"],
        cwd=workspace_root,
        check=False,
    ).returncode


if __name__ == "__main__":
    raise SystemExit(main())
