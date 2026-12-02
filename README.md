# Rakanye Coding Agent

A small local coding assistant built with [Pydantic AI](https://ai.pydantic.dev/) and Ollama.
It includes:

- A terminal chat loop and Textual terminal UI
- Conversation history
- A local date/time tool
- Bounded line-range reads and Python symbol outlines
- Workspace grep and directory listing that respect Git ignore rules
- Exact, validated edits and new-file proposals through the diff approval flow
- Task-scoped pending edits, so subsequent reads and searches see proposed content
- Repository scanning and search respect Git ignore rules
- Glob-based file and folder lookup
- File and folder information
- Workspace path restrictions, symlink checks, and secret-file protections

## Architecture

```text
.
├── main.py
├── abilities/
│   └── registry.py
├── agent/
│   ├── factory.py
│   └── orchestrator.py
├── llm/
│   ├── factory.py
│   └── ollama_provider.py
├── tools/
│   ├── filesystem.py
│   ├── search.py
│   ├── git.py
│   └── testing.py
├── repository/
│   ├── scanner.py
│   └── instruction_manager.py
├── planning/
│   ├── complexity_assessment.py
│   ├── complexity_analyzer.py
│   ├── task_decomposer.py
│   ├── task_executor.py
│   ├── task_planner.py
│   ├── task_repository.py
│   └── task_tracker.py
├── ui/
│   ├── app.py
│   └── widgets.py
├── skills/
│   └── skill_manager.py
└── safety/
    └── permissions.py
```

## Prerequisites

1. Install and start [Ollama](https://ollama.com/).
2. Pull the default model:

   ```powershell
   ollama pull qwen3.5:4b
   ```

3. Install the Python dependencies:

   ```powershell
   python -m pip install -r requirements.txt
   ```

## Run

```powershell
python main.py
```

For the Textual interface:

```powershell
python -m ui
```

Run it without Ollama in a disposable temporary workspace:

```powershell
python -m ui --fake
```

The UI supports command completion, a task sidebar (`Ctrl+T`), and a diff
review screen for proposed changes. Automatic proposal approval is off by
default; toggle it with `/autoapply on|off`. Agent replies stream as they are
generated. Drag to select conversation or diff text, then press `Ctrl+C` to copy;
with no selection, `Ctrl+C` cancels an active run.
Use `/model` to list installed Ollama models and `/model model-name` to switch the
chat, planner, executor, and verifier immediately without downloading a model.
Use `/model default` to restore the role-specific models configured at startup.
The selection lasts for the current UI session; set `OLLAMA_MODEL` to change the
startup default.
Planned tasks auto-apply only when enabled and every proposal matches the task's
expected files. Applied changes are backed up under `.agent/backups/`; use
`/undo` to list recent changes or `/undo <change-id|task-id|last> [--force]` to
restore one. Executable gates check syntax, correctness-only Ruff rules, and
related tests before a separate read-only verifier reviews non-mechanical criteria.

Task tracking is persisted locally in `.agent/tasks.sqlite3`. Use `/tasks` to
view progress, `/task-history <task-id>` to inspect status history, and
`/task-retry <task-id>` to requeue a failed or blocked task with a fresh
execution-attempt budget.
Use `/plan <task description>` to check required abilities, assess task
complexity, and save either a single task or a validated set of subtasks.
Use `/execute-plan <task-id>` to execute ready tasks in dependency order. Proposed
file changes pause execution until reviewed with `/apply` or `/reject`; then run
`/execute-plan <task-id>` again to resume. Task-linked proposals are persisted
under `.agent/` so pending approvals survive restarts.
The model planner returns ordered, validated steps with namespaced IDs. After
repeated task failures, the executor can re-analyze and split that task into
nested subtasks, bounded by the planning policy's `max_replanning_attempts`
and maximum decomposition depth.
Task verification runs through the bounded test runner; it uses a local process by
default, while Docker isolation is optional and requires a configured sandbox image.

Compare the model's concise code-reading accuracy and elapsed time with each
reasoning level:

```powershell
python benchmarks\benchmark_thinking.py --thinking all
```

Use `--thinking off`, `--thinking low`, or `--thinking on` to run a single level.
Thinking-token counts shown during streaming are estimates because Ollama's
OpenAI-compatible usage response reports total output tokens, not a separate
reasoning-token count. The per-call `max_tokens` setting remains the hard output cap.

Optional environment variables:

- `OLLAMA_MODEL` - chat and planner model (default: `qwen3.5:4b`)
- `OLLAMA_EXECUTOR_MODEL` - task executor model (defaults to `OLLAMA_MODEL`)
- `OLLAMA_VERIFIER_MODEL` - read-only verifier model (defaults to `OLLAMA_EXECUTOR_MODEL`)
- `OLLAMA_BASE_URL` - Ollama OpenAI-compatible URL (default: `http://localhost:11434/v1`)
- `OLLAMA_NUM_GPU` - GPU layers to request; unset or `auto` lets Ollama choose automatically, `0` uses CPU only, and a positive integer requests that many GPU layers
- `RAKANYE_WORKSPACE` - workspace directory (default: the coding-agent project root)

Model settings are read when the app starts. For example, switch to an already
installed Qwen 7B model without downloading another copy:

```powershell
$env:OLLAMA_MODEL = "qwen2.5-coder:7b"
$env:OLLAMA_NUM_GPU = "auto"
python main.py
```

Ollama automatically offloads model layers to available GPU memory by default.
Use `ollama ps` to check the active model's CPU/GPU allocation. Set
`OLLAMA_EXECUTOR_MODEL` or `OLLAMA_VERIFIER_MODEL` to select different models
for those roles.

Example:

```powershell
$env:OLLAMA_MODEL = "qwen3.5:4b"
python main.py
```