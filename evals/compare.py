from __future__ import annotations

import argparse
import json
from pathlib import Path


def _resolve(value: str) -> Path:
    path = Path(value)
    if path.is_file():
        return path.resolve()
    candidate = Path(__file__).resolve().parent / "results" / value
    if candidate.is_file():
        return candidate
    matches = sorted(candidate.parent.glob(f"{candidate.name}*.jsonl"))
    if len(matches) == 1:
        return matches[0]
    raise FileNotFoundError(f"Could not uniquely resolve eval run: {value}")


def _load(path: Path) -> dict[tuple[str, int], dict[str, object]]:
    result = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            record = json.loads(line)
            result[(str(record["task_id"]), int(record["run"]))] = record
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description="Compare two eval JSONL runs.")
    parser.add_argument("run_a")
    parser.add_argument("run_b")
    args = parser.parse_args()
    path_a, path_b = _resolve(args.run_a), _resolve(args.run_b)
    run_a, run_b = _load(path_a), _load(path_b)
    keys = sorted(set(run_a) | set(run_b))
    print(f"Run A: {path_a}")
    print(f"Run B: {path_b}")
    print("| Task | Run | A pass | B pass | A-B seconds | A-B retries |")
    print("|---|---:|---|---|---:|---:|")
    for key in keys:
        left, right = run_a.get(key), run_b.get(key)
        seconds_delta = (
            round(float(left["seconds"]) - float(right["seconds"]), 2)
            if left and right
            else "-"
        )
        retries_delta = (
            int(left["gate_retries"]) - int(right["gate_retries"])
            if left and right
            else "-"
        )
        print(
            f"| {key[0]} | {key[1]} | "
            f"{left.get('passed') if left else '-'} | "
            f"{right.get('passed') if right else '-'} | "
            f"{seconds_delta} | {retries_delta} |"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
