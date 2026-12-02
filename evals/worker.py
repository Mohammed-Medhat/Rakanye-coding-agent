from __future__ import annotations

import json
import re
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))

from main import build_app_context


def main() -> int:
    if len(sys.argv) != 2:
        raise SystemExit("usage: worker.py <workspace>")
    workspace = Path(sys.argv[1]).resolve()
    request = (workspace.parent / "task.txt").read_text(encoding="utf-8").strip()
    context = build_app_context(
        workspace_root=workspace,
        interactive_init=False,
        report_recovery=False,
    )
    context.task_executor.auto_apply = True
    plan_result = context.commands["/plan"](context.agent, request)
    match = re.search(r"Task ID:\s*([A-Za-z0-9_.-]+)", plan_result)
    if match is None:
        payload = {
            "plan_result": plan_result,
            "execute_result": "",
            "root_task_id": None,
            "tasks": [],
            "applied_changes": [],
        }
    else:
        root_task_id = match.group(1)
        execute_result = context.commands["/execute-plan"](
            context.agent,
            root_task_id,
        )
        tasks = [
            task.model_dump(mode="json")
            for task in context.tracker.list_tasks()
            if task.id == root_task_id or task.parent_task_id == root_task_id
        ]
        payload = {
            "plan_result": plan_result,
            "execute_result": execute_result,
            "root_task_id": root_task_id,
            "tasks": tasks,
            "applied_changes": context.change_store.undo_entries(),
        }
    print("EVAL_WORKER_RESULT=" + json.dumps(payload, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
