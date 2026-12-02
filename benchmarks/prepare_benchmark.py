import shutil
import subprocess
import tempfile
from pathlib import Path


def main() -> None:
    fixture_root = Path(__file__).resolve().parent / "fixture"
    workspace_root = Path(
        tempfile.mkdtemp(prefix="rakanye-benchmark-")
    ).resolve()
    shutil.copytree(fixture_root, workspace_root, dirs_exist_ok=True)

    subprocess.run(["git", "init", "--quiet"], cwd=workspace_root, check=True)
    subprocess.run(["git", "add", "--all"], cwd=workspace_root, check=True)
    subprocess.run(
        [
            "git",
            "-c",
            "user.name=Benchmark",
            "-c",
            "user.email=benchmark@example.invalid",
            "commit",
            "-m",
            "Create benchmark baseline",
            "-m",
            "Co-authored-by: Copilot <223556219+Copilot@users.noreply.github.com>",
        ],
        cwd=workspace_root,
        check=True,
    )

    print(f"Benchmark workspace: {workspace_root}")
    print("Launch:")
    print(f'python benchmarks\\run_benchmark.py --workspace-path "{workspace_root}"')
    print("Test:")
    print(f'python benchmarks\\run_fixture_tests.py --workspace-path "{workspace_root}"')


if __name__ == "__main__":
    main()
