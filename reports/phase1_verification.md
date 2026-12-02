# Phase 1 reliability and eval verification

## Saved calculator benchmark audit

Workspace: `C:\Users\mamad\AppData\Local\Temp\rakanye-benchmark-i5gdzvi7`

Command: `git -C "<workspace>" --no-pager diff --stat`

```text
 README.md                | 38 +++++++++++++++++++++++++++++++++++++-
 calculator.py            | 11 ++++++++++-
 tests/test_calculator.py | 18 ++++++++++++++++++
 3 files changed, 65 insertions(+), 2 deletions(-)
```

The backup index, rather than task result claims, identifies which tasks actually
changed files:

| Task | Result | Files changed | Gate / verifier | Tool calls | Undo ID |
|---|---|---|---|---:|---|
| s1 — Analyze existing calculator implementation | Identified input conversion in `calculator.py` | None | No gate; 3 verifier calls | 21 | — |
| s2 — Implement input validation | Completed | `calculator.py` | Gate passed; 1 verifier call | 11 | `1ba9dc` |
| s3 — Update CLI to reject invalid inputs | Claimed completed, but made no change | None | No gate; 3 verifier calls; false pass | 23 | — |
| s4 — Add valid/invalid tests | Completed | `tests/test_calculator.py` | Gate passed; 1 verifier call | 10 | `75bb5d` |
| s5 — Update README | Completed | `README.md` | Gate passed; 1 verifier call | 8 | `b8a47f` |
| s6 — Verify tests | Completed | None | Legacy trace has no task gate event; executor used `run_tests`; 2 verifier calls | 13 | — |

The saved task histories contain 0 `awaiting_approval` transitions; all three
changed files were applied through the auto-apply path.

The `/trace` summary for the false-pass task was:

```text
Trace task-ad2a79aa.s3: 5 model calls, 23 tool calls (8 errors), 0 gate pass, 0 gate fail, 0 retries.
- verifier off: 275 prompt / 147 completion, 15.71s
- verifier off: 308 prompt / 276 completion, 19.065s
- executor off: 497 prompt / 181 completion, 11.861s
- verifier off: 305 prompt / 111 completion, 10.427s
Outcome: completed — Criterion 1 PASSED: CLI rejects invalid inputs with clear error messages.
```

“Update CLI” had no gate because its execution produced no applicable proposal;
the executor did call its `run_tests` tool, but the orchestrator did not run an
acceptance gate. The previous orchestrator then allowed the verifier to accept
the result using the validation code already added by s2. The trace shows no
changed path and no gate for s3, yet the verifier cited `calculator.py` lines
6–9 and marked it complete after a failed execution had been retried. This was
a verifier false pass. The current executor now rejects a
`workspace.change` task that completed without an applied change before calling
the verifier. A regression test confirms the task fails and the verifier is not
called.

The current verifier treats a criterion as mechanical only when the matching
check is in `GateResult.executed_checks`. An unexecuted syntax/test check is sent
to the verifier instead. Focused tests cover a passing test criterion with a
real gate, plus test and syntax criteria without the relevant gate.

Saved-trace totals for the plan (parent plus six child tasks): 22 model calls,
86 tool calls, 3 gate passes, 0 gate failures, and 0 gate retries. The trace wall-time span was
3656.8 seconds; recorded model/tool execution time summed to 256.3 seconds, so
the wall span includes long pauses between actions. The final fixture run was:

```text
Ran 7 tests in 0.000s

OK
```

The unchanged calculator starter fixture passed its original two tests before
any edits:

```text
Ran 2 tests in 0.000s

OK
```

## Read-file cap and separate verifier

Reliability tunables are centralized in `reliability_config.py`:
`GATE_RETRIES=2`, `TEST_TAIL_LINES=40`, `MAX_BACKUPS=50`, and
`AUTO_APPLY=False` by default. The eval worker explicitly enables auto-apply
for benchmark runs.

`read_file` schema defaults are `start=1`, `end=50`; the factory test also
asserts `MAX_READ_LINES == 50`. The range/footer regression test output:

```text
Ran 2 tests in 0.228s

OK
```

The footer assertion is exactly `Showing lines 1-50 of 60. Continue with
start=51.`. The verifier tool-set test confirms its only tools are
`read_file`, `grep`, `outline_file`, and `list_dir`; edit/create/propose tools
are absent. Windows backslash path cases are included in the reliability and
workspace-tool tests run by the full suite.

## Ruff gate demonstrations

Command: direct `TaskExecutionOrchestrator.run_gate(["module.py"])` against a
temporary workspace, once with an undefined name and once with clean code.

```text
CASE undefined-name: passed=False
syntax/parse passed | Lint failed (ruff):
F821 Undefined name `missing_name`
 --> module.py:2:12
  |
1 | def calculate():
2 |     return missing_name
  |            ^^^^^^^^^^^^

Found 1 error.
CASE clean: passed=True
syntax/parse passed | lint passed (ruff) | tests passed: python -m unittest discover
```

Ruff 0.17.6 is installed through `requirements-dev.txt`.

## Gate rollback and `/undo` demonstrations

The deliberate gate failure applied invalid Python to a temporary file, ran the
syntax gate, and restored the original bytes:

```text
Applied 09d638: module.py
Gate passed: False
Syntax/parse failed: module.py: invalid syntax (module.py, line 1)
Workspace byte-identical after restore: True
```

The undo demonstration edited an existing file and created a new one:

```text
Restored change(s): bd8032, 8fbee0.
Existing file restored: True
New file removed: True
Task status after undo: pending
```

The restart/hash-protection demonstration reopened `ChangeStore`, refused an
externally modified file, then used `--force`:

```text
Applied c7e6c0: edited.py
Refused to undo c7e6c0: edited.py changed after it was applied. Use --force to restore anyway.
Restored change(s): c7e6c0.
Original bytes restored after restart: True
```

## Context report

The context probe used the original FastAPI request text and the real executor
tool/system descriptions, but a fake `run_sync` so no model request was sent.
It supplied one synthetic oversized prior-history message to exercise history
trimming. The debug log was:

```text
context tokens before={'system': 80, 'tools': 184, 'history': 40501, 'task': 37, 'tool results': 0, 'total': 40802} after={'system': 80, 'tools': 184, 'history': 0, 'task': 37, 'tool results': 0, 'total': 301}
```

These are estimated tokens (`len/4` approximation) for the probe, not measured
Ollama token usage.

## Eval set and dev-only quick check

`evals/` contains 20 fixtures, each with `repo/`, `task.txt`, and
`hidden_tests/`: 8 easy, 8 medium, 4 hard; 14 dev and 6 held out. The
calculator request and FastAPI SQLite/Pydantic task-app request are included.
The worker receives only the task text and a fresh Git copy of `repo/`; hidden
tests are copied to a separate sibling scoring directory only after `/plan`
and `/execute-plan` return. The runner records scores, timing, approvals, gate
retries/results, tool/model calls, prompt/completion/thinking token estimates,
changed paths, task outputs, and trace events as JSONL.

Before any agent changes, the FastAPI starter failed its hidden suite:

```text
FastAPI task hidden tests before any model changes: False
test_pytest_tests_are_added ... FAIL
test_task_crud ... ERROR
AttributeError: module 'app' has no attribute 'configure_database'
FAILED (failures=1, errors=1)
```

Dev-only smoke command: `python evals\run_evals.py --config current --quick
--timeout 180 --output evals\results\dev-quick.jsonl`.

| Category | Passed / runs |
|---|---:|
| add a CLI flag | 1/1 |
| add function from spec | 0/1 |
| add validation | 0/1 |
| bug fix | 1/1 |
| configuration feature | 1/1 |
| data export | 0/1 |
| feature with edge cases | 0/1 |
| fix a failing test | 1/1 |
| multi-file feature | 0/1 |
| read-only question | 1/1 |
| rename across two files | 0/1 |
| small refactor with unchanged behavior | 0/1 |
| write tests for existing code | 0/1 |
| **Total** | **5/13 (38.5%)** |

Quick-run metrics: 4 approval pauses, 9 gate passes, 0 gate failures, 0 gate
retries, 13 verifier calls, 206 tool calls, 15,122 prompt tokens, 3,083
completion tokens, 252 thinking tokens, and 34.9 seconds average per task.
There were 5 no-op failures, 2 verifier false passes, and 1 wrong-result
failure. Held-out tasks were not used for harness tuning. The profile generated
from this quick run used dev tasks only and was replaced by the full baseline
profile.

An initial full-baseline attempt stopped after 26 completed task runs when a
trace line failed JSON parsing; its temporary workspace was cleaned before the
bad line could be retained. I added a lock around trace appends, a concurrent
writer regression test, and explicit `trace_errors` reporting so a malformed
event no longer aborts scoring. The retained-workspace reproduction for the
same task produced valid JSONL, so concurrent writes are a mitigation
hypothesis rather than a confirmed cause.

The abort was:

```text
json.decoder.JSONDecodeError: Expecting value: line 1 column 1 (char 0)
```

## Full test and compile verification

Command: `python -m unittest discover -v`

```text
Ran 99 tests in 28.003s

OK
Hallo World
```

Command: compile every repository Python file with `py_compile`:

```text
py_compile: 115 Python files compiled successfully.
```

This suite includes concurrent JSONL trace writes, malformed trace reporting,
the no-op guard, gate-backed mechanical verification, thinking-token tracing,
tool-list uniqueness, and the 50-line read-cap/footer checks.

## Frozen full baseline

The frozen three-run all-task baseline completed with this command:

```powershell
python evals\run_evals.py --config current --runs 3 --tasks all --timeout 180 --output evals\results\baseline-current.jsonl
```

Summary output:

```text
Tasks scored: 20 / 20
Runs: 60
pass@1 (mean single-run success rate): 35.0%
Flaky tasks: cache-expiry, csv-export, discount-boundary, pure-refactor, read-only-symbol, retrying-client, settings-env, sqlite-migration
Verifier false-pass rate: 16.7%
Average task time: 28.2s
```

Total recorded task time was 1689.1s (28m 9s). There were 7 approval pauses,
35 gate passes, 2 gate failures, 2 gate retries, 48 verifier calls, 786 tool
calls, 57,086 estimated prompt tokens, 14,804 estimated completion tokens,
906 estimated thinking tokens, and 0 malformed trace records. The 7 pauses
were 1 for calculator-benchmark, 2 for slug-function, 3 for coverage-tests,
and 1 for sqlite-migration. They involved a generated patch/new file outside
the current expected-file list, or extra files such as `.bak`/`.new`; the
strict scope check therefore withheld auto-apply.

Failure-category totals were 26 no-op, 10 verifier false pass, 3 verifier
false fail, and 3 wrong result. The false-fail category means hidden tests
passed although the agent did not complete the task; those cases still count
as hidden-test passes in pass@1. There were no baseline timeouts or worker
crashes.

Per-category pass rates:

| Category | Passed / runs | Rate |
|---|---:|---:|
| API + database | 0/3 | 0.0% |
| add a CLI flag | 3/3 | 100.0% |
| add function from spec | 0/3 | 0.0% |
| add validation | 0/3 | 0.0% |
| bug fix | 2/3 | 66.7% |
| configuration feature | 1/3 | 33.3% |
| data export | 1/3 | 33.3% |
| database migration | 2/3 | 66.7% |
| feature with edge cases | 2/3 | 66.7% |
| fix a failing test | 3/3 | 100.0% |
| large multi-file feature | 0/3 | 0.0% |
| multi-file feature | 0/9 | 0.0% |
| read-only question | 5/6 | 83.3% |
| rename across two files | 0/3 | 0.0% |
| resilience feature | 1/3 | 33.3% |
| small refactor with unchanged behavior | 1/3 | 33.3% |
| write tests for existing code | 0/3 | 0.0% |

Per-task pass, approval, gate, retry, verifier, and tool-call counts:

| Task | Passes | Approvals | Gates pass/fail | Retries | Verifier calls | Tool calls |
|---|---:|---:|---:|---:|---:|---:|
| calculator-benchmark | 0/3 | 1 | 2/0 | 0 | 2 | 23 |
| discount-boundary | 2/3 | 0 | 2/0 | 0 | 2 | 14 |
| slug-function | 0/3 | 2 | 1/0 | 0 | 2 | 56 |
| username-validation | 0/3 | 0 | 2/0 | 0 | 2 | 22 |
| coverage-tests | 0/3 | 3 | 0/0 | 0 | 0 | 27 |
| repair-test | 3/3 | 0 | 3/0 | 0 | 3 | 12 |
| pure-refactor | 1/3 | 0 | 1/0 | 0 | 1 | 16 |
| read-only-symbol | 2/3 | 0 | 0/0 | 0 | 2 | 8 |
| rename-public-api | 0/3 | 0 | 0/0 | 0 | 5 | 38 |
| cli-json-flag | 3/3 | 0 | 3/0 | 0 | 3 | 19 |
| inventory-search | 0/3 | 0 | 1/1 | 1 | 2 | 84 |
| settings-env | 1/3 | 0 | 3/0 | 0 | 3 | 50 |
| csv-export | 1/3 | 0 | 3/0 | 0 | 3 | 49 |
| cache-expiry | 2/3 | 0 | 2/1 | 1 | 2 | 67 |
| task-app-fastapi | 0/3 | 0 | 2/0 | 0 | 6 | 59 |
| multi-file-audit-log | 0/3 | 0 | 3/0 | 0 | 3 | 50 |
| sqlite-migration | 2/3 | 1 | 2/0 | 0 | 2 | 40 |
| safe-file-index | 0/3 | 0 | 2/0 | 0 | 2 | 99 |
| retrying-client | 1/3 | 0 | 3/0 | 0 | 3 | 42 |
| markdown-link-audit | 3/3 | 0 | 0/0 | 0 | 0 | 11 |

The final capability profile contains dev-only category rates. The baseline
JSONL, its generated Markdown summary, and the profile are
`evals/results/baseline-current.jsonl`, `evals/results/baseline-current.md`,
and `evals/capability_profile.json`. Local Ollama reported `qwen3.5:4b`
installed; `qwen3.5:7b` was not present, so its comparison config is included
but was not run.

## Assumptions and limitations

- Validation ran on Python 3.15.0 on Windows. The new runner uses `pathlib`;
  backslash path inputs are covered by the existing workspace/reliability tests.
- Eval fixtures use small Python projects so the existing Python gate/test
  runner can score them consistently; the task categories vary the requested
  software work, not the implementation language.
- The default benchmark timeout is per worker run; hidden scoring has its own
  bounded 120-second subprocess timeout.
- Token counts are estimates, and streamed thinking-token counts are estimated
  because Ollama does not provide separate reasoning-token usage.
- Held-out cases are included only in the final baseline/reporting run. The
  quick check and generated capability profile use dev cases only.
- The 7B config is comparison-ready but unavailable until its model tag exists
  in local Ollama.
