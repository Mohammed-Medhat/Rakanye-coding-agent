import argparse
import os
from pathlib import Path
import subprocess
import sys


def main() -> int:
    parser = argparse.ArgumentParser(description="Run the real-model benchmark.")
    parser.add_argument("--workspace-path", required=True, type=Path)
    args = parser.parse_args()

    workspace_root = args.workspace_path.expanduser().resolve()
    if not workspace_root.is_dir() or not (workspace_root / ".git").is_dir():
        parser.error(f"not a prepared Git workspace: {workspace_root}")

    project_root = Path(__file__).resolve().parents[1]
    environment = os.environ.copy()
    environment["RAKANYE_WORKSPACE"] = str(workspace_root)
    environment.setdefault("OLLAMA_MODEL", "qwen3.5:4b")
    environment.setdefault("OLLAMA_BASE_URL", "http://localhost:11434/v1")
    return subprocess.run(
        [sys.executable, str(project_root / "main.py")],
        cwd=project_root,
        env=environment,
        check=False,
    ).returncode


if __name__ == "__main__":
    raise SystemExit(main())
