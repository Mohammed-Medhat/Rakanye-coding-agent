from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
from collections import defaultdict
from datetime import datetime, timezone


ROOT = Path(__file__).resolve().parent
PROJECT_ROOT = ROOT.parent


def _load_config(name: str) -> tuple[dict[str, object], str]:
    path = Path(name)
    if not path.suffix:
        path = ROOT / "configs" / f"{name}.json"
    elif not path.is_absolute():
        path = (Path.cwd() / path).resolve()
    if not path.is_file():
        raise FileNotFoundError(f"Eval config not found: {path}")
    return json.loads(path.read_text(encoding="utf-8")), path.stem


def _init_git(workspace: Path) -> None:
    subprocess.run(["git", "init", "--quiet"], cwd=workspace, check=True)
    subprocess.run(["git", "add", "--all"], cwd=workspace, check=True)
    subprocess.run(
        [
            "git", "-c", "user.name=Eval", "-c",
            "user.email=eval@example.invalid", "commit", "--quiet",
            "-m", "Create eval baseline",
            "-m",
            "Co-authored-by: Copilot <223556219+Copilot@users.noreply.github.com>",
        ],
        cwd=workspace,
        check=True,
    )


def _read_trace(
    workspace: Path,
) -> tuple[list[dict[str, object]], list[str]]:
    events: list[dict[str, object]] = []
    errors: list[str] = []
    trace_dir = workspace / ".agent" / "traces"
    if not trace_dir.is_dir():
        return events, errors
    for path in trace_dir.glob("*.jsonl"):
        for line_number, line in enumerate(
            path.read_text(encoding="utf-8").splitlines(),
            start=1,
        ):
            if line.strip():
                try:
                    event = json.loads(line)
                except json.JSONDecodeError as error:
                    errors.append(
                        f"{path.name}:{line_number}: invalid JSON trace event: {error}"
                    )
                    continue
                event["task_id"] = path.stem
                events.append(event)
    return events, errors


def _changed_files(workspace: Path) -> list[str]:
    status = subprocess.run(
        ["git", "status", "--short", "--untracked-files=all"],
        cwd=workspace,
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    paths = []
    for line in status.splitlines():
        relative = line[3:].strip().replace("\\", "/")
        if relative and not relative.startswith(".agent/"):
            paths.append(relative)
    return sorted(set(paths))


def _hidden_test(
    task_folder: Path,
    workspace: Path,
    response: str,
) -> tuple[bool, str]:
    hidden_source = task_folder / "hidden_tests"
    hidden_target = workspace.parent / "_eval_hidden_tests"
    shutil.copytree(hidden_source, hidden_target)
    environment = os.environ.copy()
    environment["EVAL_RESPONSE"] = response
    result = subprocess.run(
        [
            sys.executable, "-m", "unittest", "discover",
            "-s", str(hidden_target), "-p", "test_eval.py", "-v",
        ],
        cwd=workspace,
        env=environment,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    answer_path = hidden_target / "answer.json"
    if result.returncode == 0 and answer_path.exists():
        expected = json.loads(answer_path.read_text(encoding="utf-8"))
        normalized = response.casefold()
        missing = [value for value in expected if value.casefold() not in normalized]
        if missing:
            return False, "Read-only answer omitted: " + ", ".join(missing)
    output = (result.stdout + "\n" + result.stderr).strip()
    return result.returncode == 0, output[-4000:]


def _failure_category(
    passed: bool,
    timed_out: bool,
    crashed: bool,
    completed: bool,
    changed_files: list[str],
) -> str | None:
    if timed_out:
        return "timeout"
    if crashed:
        return "crash"
    if passed:
        return None
    if completed:
        return "verifier false pass"
    if not changed_files:
        return "no-op"
    return "wrong result"


def _run_one(
    case: dict[str, object],
    run_number: int,
    config: dict[str, object],
    timeout_seconds: int,
    keep_workspaces: bool,
) -> dict[str, object]:
    task_id = str(case["id"])
    fixture = ROOT / task_id
    started = time.monotonic()
    timed_out = False
    crashed = False
    payload: dict[str, object] = {}
    worker_output = ""
    hidden_output = ""
    passed = False
    workspace: Path | None = None
    temp_root: Path | None = None
    try:
        temp_root = Path(tempfile.mkdtemp(prefix=f"rakanye-eval-{task_id}-"))
        workspace = temp_root / "repo"
        shutil.copytree(fixture / "repo", workspace)
        shutil.copyfile(fixture / "task.txt", temp_root / "task.txt")
        _init_git(workspace)
        environment = os.environ.copy()
        environment["RAKANYE_WORKSPACE"] = str(workspace)
        environment["OLLAMA_MODEL"] = str(config.get("planner_model", "qwen3.5:4b"))
        environment["OLLAMA_EXECUTOR_MODEL"] = str(
            config.get("executor_model", config.get("planner_model", "qwen3.5:4b"))
        )
        environment["OLLAMA_VERIFIER_MODEL"] = str(
            config.get("verifier_model", config.get("planner_model", "qwen3.5:4b"))
        )
        environment["RAKANYE_EXECUTOR_THINKING"] = str(
            config.get("executor_thinking", "off")
        )
        environment["RAKANYE_READ_FILE_MAX_LINES"] = str(
            config.get("read_file_max_lines", 50)
        )
        try:
            worker = subprocess.run(
                [
                    sys.executable, str(ROOT / "worker.py"), str(workspace),
                ],
                cwd=PROJECT_ROOT,
                env=environment,
                capture_output=True,
                text=True,
                timeout=timeout_seconds,
                check=False,
            )
        except subprocess.TimeoutExpired as error:
            timed_out = True
            worker_output = str(error.stdout or "") + str(error.stderr or "")
        else:
            worker_output = (worker.stdout or "") + (worker.stderr or "")
            marker = next(
                (
                    line[len("EVAL_WORKER_RESULT="):]
                    for line in worker_output.splitlines()
                    if line.startswith("EVAL_WORKER_RESULT=")
                ),
                None,
            )
            if worker.returncode != 0:
                crashed = True
            elif marker is None:
                crashed = True
            else:
                payload = json.loads(marker)
        changed_files = _changed_files(workspace)
        tasks = payload.get("tasks", [])
        task_states = [str(task.get("status", "")) for task in tasks]
        completed = bool(tasks) and all(status == "completed" for status in task_states)
        response = " ".join(
            str(task.get("result") or "") for task in tasks
        )
        if workspace is not None and workspace.is_dir():
            try:
                scoring_passed, hidden_output = _hidden_test(
                    fixture,
                    workspace,
                    response,
                )
                passed = scoring_passed and not timed_out and not crashed
            except subprocess.TimeoutExpired as error:
                hidden_output = str(error)
                timed_out = True
                passed = False
        events, trace_errors = _read_trace(workspace)
        gate_events = [event for event in events if event.get("event") == "gate"]
        history_pause_count = sum(
            1
            for task in tasks
            if task.get("status") == "awaiting_approval"
        )
        category = _failure_category(
            passed,
            timed_out,
            crashed,
            completed,
            changed_files,
        )
        if not passed and completed:
            category = "verifier false pass"
        elif passed and not completed:
            category = "verifier false fail"
        return {
            "task_id": task_id,
            "category": case["category"],
            "difficulty": case["difficulty"],
            "split": case["split"],
            "run": run_number,
            "passed": passed,
            "seconds": round(time.monotonic() - started, 3),
            "approval_pauses": history_pause_count,
            "gate_retries": sum(1 for event in events if event.get("event") == "retry"),
            "gate_passes": sum(bool(event.get("passed")) for event in gate_events),
            "gate_failures": sum(not bool(event.get("passed")) for event in gate_events),
            "verifier_calls": sum(
                1 for event in events
                if event.get("event") == "model_call"
                and event.get("call_type") == "verifier"
            ),
            "tool_calls": sum(1 for event in events if event.get("event") == "tool_call"),
            "prompt_tokens": sum(
                int(event.get("prompt_tokens", 0))
                for event in events if event.get("event") == "model_call"
            ),
            "completion_tokens": sum(
                int(event.get("completion_tokens", 0))
                for event in events if event.get("event") == "model_call"
            ),
            "thinking_tokens": sum(
                int(event.get("thinking_tokens", 0))
                for event in events if event.get("event") == "model_call"
            ),
            "failure_category": category,
            "changed_files": changed_files,
            "task_results": [
                {
                    "id": task.get("id"),
                    "status": task.get("status"),
                    "result": task.get("result"),
                }
                for task in tasks
            ],
            "plan_output": payload.get("plan_result", ""),
            "execution_output": payload.get("execute_result", ""),
            "worker_output_tail": worker_output[-2000:],
            "hidden_test_output": hidden_output,
            "trace_events": events,
            "trace_errors": trace_errors,
        }
    finally:
        if temp_root is not None and not keep_workspaces:
            shutil.rmtree(temp_root, ignore_errors=True)


def _summary(records: list[dict[str, object]], cases: list[dict[str, object]]) -> str:
    by_task: dict[str, list[dict[str, object]]] = defaultdict(list)
    by_category: dict[str, list[dict[str, object]]] = defaultdict(list)
    for record in records:
        by_task[str(record["task_id"])].append(record)
        by_category[str(record["category"])].append(record)
    pass_at_one = sum(bool(record["passed"]) for record in records) / max(
        1, len(records)
    )
    flaky = sorted(
        task_id
        for task_id, runs in by_task.items()
        if any(bool(record["passed"]) for record in runs)
        and not all(bool(record["passed"]) for record in runs)
    )
    false_passes = sum(record["failure_category"] == "verifier false pass" for record in records)
    lines = [
        "# Eval summary",
        "",
        f"- Tasks scored: {len(by_task)} / {len(cases)}",
        f"- Runs: {len(records)}",
        f"- pass@1 (mean single-run success rate): {pass_at_one:.1%}",
        f"- Flaky tasks: {', '.join(flaky) if flaky else 'none'}",
        f"- Verifier false-pass rate: {false_passes / max(1, len(records)):.1%}",
        f"- Average task time: {sum(float(r['seconds']) for r in records) / max(1, len(records)):.1f}s",
        "",
        "| Category | Passes | Runs | Pass rate |",
        "|---|---:|---:|---:|",
    ]
    for category, entries in sorted(by_category.items()):
        passed = sum(bool(record["passed"]) for record in entries)
        lines.append(
            f"| {category} | {passed} | {len(entries)} | {passed / len(entries):.1%} |"
        )
    lines.extend(["", "| Task | Split | Passes / runs | Mean seconds |", "|---|---|---:|---:|"])
    for case in cases:
        entries = by_task.get(str(case["id"]), [])
        passed = sum(bool(record["passed"]) for record in entries)
        average = sum(float(record["seconds"]) for record in entries) / max(1, len(entries))
        lines.append(
            f"| {case['id']} | {case['split']} | {passed}/{len(entries)} | {average:.1f} |"
        )
    return "\n".join(lines) + "\n"


def _write_capability_profile(
    records: list[dict[str, object]],
    config: dict[str, object],
    config_name: str,
) -> None:
    if config_name != "current":
        return
    development = [record for record in records if record["split"] == "dev"]
    categories: dict[str, list[dict[str, object]]] = defaultdict(list)
    for record in development:
        categories[str(record["category"])].append(record)
    profile = {
        "model": config.get("executor_model", config.get("planner_model")),
        "source": "dev split only; held-out cases excluded",
        "categories": {
            category: {
                "passed": sum(bool(item["passed"]) for item in entries),
                "runs": len(entries),
                "pass_rate": round(
                    sum(bool(item["passed"]) for item in entries) / len(entries),
                    4,
                ),
            }
            for category, entries in sorted(categories.items())
        },
    }
    (ROOT / "capability_profile.json").write_text(
        json.dumps(profile, indent=2) + "\n",
        encoding="utf-8",
    )


def main() -> int:
    parser = argparse.ArgumentParser(description="Run isolated hidden-test coding evaluations.")
    parser.add_argument("--config", required=True, help="Name in evals/configs or a JSON path.")
    parser.add_argument("--runs", type=int, default=1)
    parser.add_argument("--tasks", default="all", help="Comma-separated task IDs or all.")
    parser.add_argument("--quick", action="store_true", help="One dev task per category, once.")
    parser.add_argument("--timeout", type=int, default=300, help="Timeout per task run in seconds.")
    parser.add_argument("--keep-workspaces", action="store_true")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    if args.runs < 1 or args.timeout < 1:
        parser.error("--runs and --timeout must be positive.")
    config, config_name = _load_config(args.config)
    cases = json.loads((ROOT / "catalog.json").read_text(encoding="utf-8"))
    if args.quick:
        selected: dict[str, dict[str, object]] = {}
        for case in cases:
            if case["split"] == "dev":
                selected.setdefault(str(case["category"]), case)
        cases = list(selected.values())
        run_count = 1
    elif args.tasks != "all":
        wanted = {part.strip() for part in args.tasks.split(",") if part.strip()}
        unknown = wanted - {str(case["id"]) for case in cases}
        if unknown:
            parser.error("Unknown task IDs: " + ", ".join(sorted(unknown)))
        cases = [case for case in cases if case["id"] in wanted]
        run_count = args.runs
    else:
        run_count = args.runs
    if not cases:
        parser.error("No tasks selected.")
    records = []
    for run_number in range(1, run_count + 1):
        for case in cases:
            record = _run_one(
                case,
                run_number,
                config,
                args.timeout,
                args.keep_workspaces,
            )
            records.append(record)
            print(
                f"{case['id']} run={run_number} passed={record['passed']} "
                f"seconds={record['seconds']} category={record['failure_category'] or '-'}",
                flush=True,
            )

    output = args.output
    if output is None:
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        output = ROOT / "results" / f"{config_name}-{stamp}.jsonl"
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(
        "".join(json.dumps(record, ensure_ascii=False) + "\n" for record in records),
        encoding="utf-8",
    )
    summary = _summary(records, cases)
    summary_path = output.with_suffix(".md")
    summary_path.write_text(summary, encoding="utf-8")
    _write_capability_profile(records, config, config_name)
    print(f"Results: {output}")
    print(f"Summary: {summary_path}")
    print(summary, end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
