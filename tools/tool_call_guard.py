from __future__ import annotations

import hashlib
import json
from collections import Counter

MAX_TOOL_CALLS_PER_TASK = 40
REPEAT_GUARDED_TOOLS = {"edit_file", "grep", "read_file"}


class ToolCallGuard:
    def __init__(self, budget: int = MAX_TOOL_CALLS_PER_TASK) -> None:
        if budget < 1:
            raise ValueError("tool-call budget must be positive.")
        self.budget = budget
        self.warning_at = max(1, int(budget * 0.8))
        self._counts: Counter[str] = Counter()
        self._repeats: Counter[tuple[str, str, str]] = Counter()

    def begin(
        self,
        task_id: str | None,
        tool_name: str,
        arguments: dict[str, object],
    ) -> tuple[str | None, str | None]:
        if task_id is None:
            return None, None

        self._counts[task_id] += 1
        count = self._counts[task_id]
        if count > self.budget:
            return (
                f"Tool-call budget exhausted ({self.budget} calls). "
                "Finish with the information available.",
                None,
            )

        if tool_name in REPEAT_GUARDED_TOOLS:
            signature_data = dict(arguments)
            for name in ("path", "directory"):
                value = signature_data.get(name)
                if isinstance(value, str):
                    signature_data[name] = value.replace("\\", "/")
            encoded = json.dumps(
                signature_data,
                sort_keys=True,
                ensure_ascii=False,
                default=str,
            ).encode("utf-8")
            signature = hashlib.sha256(encoded).hexdigest()
            key = (task_id, tool_name, signature)
            self._repeats[key] += 1
            if self._repeats[key] >= 3:
                summary = self._summary(tool_name, arguments)
                message = (
                    f"You already did this: {summary}. "
                    "Use the result you have or try a different approach."
                )
                if count == self.warning_at:
                    message += "\nBudget nearly used; finish or report what is blocking."
                return (
                    message,
                    None,
                )

        warning = (
            "Budget nearly used; finish or report what is blocking."
            if count == self.warning_at
            else None
        )
        return None, warning

    @staticmethod
    def _summary(tool_name: str, arguments: dict[str, object]) -> str:
        path = " ".join(str(arguments.get("path", "(workspace)")).split())
        if len(path) > 120:
            path = path[:117] + "..."
        if tool_name == "read_file":
            return (
                f"read_file('{path}', start={arguments.get('start')}, "
                f"end={arguments.get('end')})"
            )
        if tool_name == "grep":
            pattern = " ".join(str(arguments.get("pattern", "")).split())
            if len(pattern) > 120:
                pattern = pattern[:117] + "..."
            return f"grep('{pattern}', path='{path}')"
        return f"edit_file('{path}')"
