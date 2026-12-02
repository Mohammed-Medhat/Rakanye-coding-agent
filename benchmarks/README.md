# Real-model end-to-end benchmark

The benchmark uses a disposable calculator project. Preparing it creates a fresh
Git repository under the system temporary directory; it does not run the model or
the benchmark tests.

## Prepare

From the coding-agent project root, run:

```text
python benchmarks\prepare_benchmark.py
```

The script prints the temporary workspace path and commands to launch the agent
and run the tests. Keep that path for the rest of the benchmark.

## Run the benchmark

Launch the agent using the printed command, then enter the request below with
`/plan`. The analyzer should choose `decompose` and return a task ID.

```text
python benchmarks\run_benchmark.py --workspace-path "<workspace path>"
```

> Refactor the entire application: add input validation for calculator values,
> update the calculator CLI to reject invalid inputs, add unit tests for valid
> and invalid values, update README usage, and verify all tests pass.

Run `/execute-plan <task-id>`. Review proposed changes with `/changes`; use
`/apply <change-id>` only after reviewing each diff, or `/reject <change-id>`.
After approving or rejecting, run `/execute-plan <task-id>` again to resume.
One command should advance through ready tasks until approval or failure is
needed; you should not have to start each task individually.

## Verify the result

Run the printed test command after the plan completes. Also
inspect the task states with `/tasks`, inspect task events with
`/task-history <task-id>`, and review the workspace Git diff.

```text
python benchmarks\run_fixture_tests.py --workspace-path "<workspace path>"
```

Success means all planned tasks complete, all proposed edits required approval,
and the final test command exits successfully. The agent's test runner executes
locally by default; use only this disposable workspace for the benchmark.
