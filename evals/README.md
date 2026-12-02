# Coding-agent evaluation set

The fixture catalog contains 20 isolated tasks: 14 development tasks and 6
held-out tasks, with 8 easy, 8 medium, and 4 hard cases. Each task has a
model-visible `repo/` and `task.txt`; its `hidden_tests/` directory is copied
into the temporary workspace only after `/plan` and `/execute-plan` finish.

Run the current configuration:

```powershell
python evals\run_evals.py --config current --runs 3 --tasks all
```

For a fast development-only check, run one task per category:

```powershell
python evals\run_evals.py --config current --quick
```

Available configurations vary executor thinking (`thinking-low.json`,
`thinking-on.json`), read range (`read-100.json`), and executor model
(`executor-7b.json`). Model tags must be installed in the local Ollama
instance. Results are saved as JSONL with a sibling Markdown summary. Compare
two saved runs with:

```powershell
python evals\compare.py evals\results\run-a.jsonl evals\results\run-b.jsonl
```

Only the dev split should be used while developing or tuning the harness.
Held-out tasks are intended for final reporting; `capability_profile.json`
is generated from dev results only.
