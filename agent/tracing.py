from __future__ import annotations

import contextvars
import json
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from collections.abc import Iterator
from threading import Lock


_CURRENT_TRACE: contextvars.ContextVar[tuple[Path, str] | None] = (
    contextvars.ContextVar("current_task_trace", default=None)
)
_TRACE_LOCK = Lock()


@contextmanager
def task_trace(task_id: str, workspace_root: Path) -> Iterator[None]:
    token = _CURRENT_TRACE.set((workspace_root, task_id))
    try:
        yield
    finally:
        _CURRENT_TRACE.reset(token)


def append_trace(task_id: str, workspace_root: Path, entry: dict[str, object]) -> None:
    directory = workspace_root / ".agent" / "traces"
    record = {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        **entry,
    }
    trace_path = directory / f"{task_id}.jsonl"
    serialized = json.dumps(record, ensure_ascii=False, default=str) + "\n"
    with _TRACE_LOCK:
        directory.mkdir(parents=True, exist_ok=True)
        with trace_path.open("a", encoding="utf-8") as trace:
            trace.write(serialized)
            trace.flush()


def append_current_trace(entry: dict[str, object]) -> None:
    current = _CURRENT_TRACE.get()
    if current is None:
        return
    workspace_root, task_id = current
    append_trace(task_id, workspace_root, entry)


def summarize_trace(workspace_root: Path, task_id: str) -> str:
    trace_path = workspace_root / ".agent" / "traces" / f"{task_id}.jsonl"
    try:
        events = [
            json.loads(line)
            for line in trace_path.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
    except FileNotFoundError:
        return f"No trace found for task '{task_id}'."
    except (OSError, UnicodeError, json.JSONDecodeError) as error:
        return f"Cannot read trace for '{task_id}': {error}"

    calls = [event for event in events if event.get("event") == "model_call"]
    tools = [event for event in events if event.get("event") == "tool_call"]
    gates = [event for event in events if event.get("event") == "gate"]
    retries = [event for event in events if event.get("event") == "retry"]
    outcomes = [event for event in events if event.get("event") == "outcome"]
    call_lines = [
        f"- {call.get('call_type')} {call.get('thinking')}: "
        f"{call.get('prompt_tokens')} prompt / {call.get('completion_tokens')} completion, "
        f"{call.get('seconds')}s"
        for call in calls[-4:]
    ]
    tool_errors = sum(not bool(event.get("ok")) for event in tools)
    passed_gates = sum(bool(event.get("passed")) for event in gates)
    failed_gates = len(gates) - passed_gates
    lines = [
        f"Trace {task_id}: {len(calls)} model calls, {len(tools)} tool calls "
        f"({tool_errors} errors), {passed_gates} gate pass, {failed_gates} gate fail, "
        f"{len(retries)} retries.",
    ]
    lines.extend(call_lines)
    if outcomes:
        lines.append(f"Outcome: {outcomes[-1].get('status')} — {outcomes[-1].get('detail', '')}")
    return "\n".join(lines)
