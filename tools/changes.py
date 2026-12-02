import difflib
import base64
import hashlib
import json
import shutil
import uuid
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from collections.abc import Generator

from reliability_config import MAX_BACKUPS
from safety.permissions import WorkspacePermissions

MAX_FILE_CHARS = 200_000
MAX_DIFF_CHARS = 8000


@dataclass
class Proposal:
    id: str
    path: str               # workspace-relative, posix style
    new_content: str
    reason: str
    base_hash: str | None   # None = file did not exist when proposed
    diff: str
    task_id: str | None = None


def _hash(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class ChangeStore:
    """Holds proposed changes in memory. Only a human-triggered apply() writes to disk."""

    def __init__(self, workspace_root: Path) -> None:
        self.root = workspace_root.resolve()
        self.permissions = WorkspacePermissions(workspace_root)
        self.state_path = self.root / ".agent" / "pending_changes.json"
        self.backup_root = self.root / ".agent" / "backups"
        self.backup_index_path = self.backup_root / "index.json"
        self.pending: dict[str, Proposal] = {}
        self.decisions: dict[str, str] = {}
        self.active_task_id: str | None = None
        self.agent_changes_allowed = True
        self.agent_tests_allowed = True
        self._load()
        self.recover_interrupted_backups()

    def _load(self) -> None:
        try:
            data = json.loads(self.state_path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return
        except (OSError, UnicodeError, json.JSONDecodeError) as error:
            raise RuntimeError(f"Cannot load pending file changes: {error}") from error
        try:
            self.pending = {
                proposal_id: Proposal(**proposal)
                for proposal_id, proposal in data["pending"].items()
            }
            self.decisions = dict(data["decisions"])
        except (KeyError, TypeError, ValueError) as error:
            raise RuntimeError("Pending file changes have an invalid format.") from error

    def _persist(self) -> None:
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        temp_path = self.state_path.with_name(
            f"{self.state_path.name}.{uuid.uuid4().hex}.tmp"
        )
        data = {
            "pending": {
                proposal_id: proposal.__dict__
                for proposal_id, proposal in self.pending.items()
            },
            "decisions": self.decisions,
        }
        try:
            temp_path.write_text(json.dumps(data), encoding="utf-8")
            temp_path.replace(self.state_path)
        finally:
            if temp_path.exists():
                temp_path.unlink()

    @contextmanager
    def task_context(
        self,
        task_id: str,
        *,
        allow_agent_changes: bool = False,
        allow_agent_tests: bool = False,
    ) -> Generator[None, None, None]:
        previous_task_id = self.active_task_id
        previous_change_permission = self.agent_changes_allowed
        previous_test_permission = self.agent_tests_allowed
        self.active_task_id = task_id
        self.agent_changes_allowed = allow_agent_changes
        self.agent_tests_allowed = allow_agent_tests
        try:
            yield
        finally:
            self.active_task_id = previous_task_id
            self.agent_changes_allowed = previous_change_permission
            self.agent_tests_allowed = previous_test_permission

    def pending_for_task(self, task_id: str) -> list[Proposal]:
        return [
            proposal
            for proposal in self.pending.values()
            if proposal.task_id == task_id
        ]

    def decision_status(self, change_id: str) -> str | None:
        return self.decisions.get(change_id)

    def _resolve(self, path: str) -> Path:
        if not path.strip():
            raise ValueError("path cannot be empty.")
        target = self.permissions.resolve(path)
        if not self.permissions.contains(target):
            raise ValueError("access is limited to the workspace directory.")
        if self.permissions.is_secret(target):
            raise ValueError("secret files cannot be read or changed.")
        if self.permissions.is_blocked(target):
            raise ValueError("access to this path is blocked.")
        if target == self.state_path:
            raise ValueError("agent approval state is reserved.")
        if target.exists() and not target.is_file():
            raise ValueError(f"not a file: {path}")
        return target

    def effective_content(self, path: str) -> str | None:
        target = self._resolve(path)
        relative = target.relative_to(self.root).as_posix()
        for proposal in reversed(list(self.pending.values())):
            if (
                proposal.path == relative
                and proposal.task_id == self.active_task_id
            ):
                return proposal.new_content
        return None

    # ---- Tool A (model-facing) ----
    def propose(self, path: str, new_content: str, reason: str) -> str:
        if self.active_task_id is not None and not self.agent_changes_allowed:
            return (
                "Refused: this task does not have the workspace.change ability. "
                "Report findings without proposing file edits."
            )
        try:
            target = self._resolve(path)
            if len(new_content) > MAX_FILE_CHARS:
                raise ValueError("proposed content is too large.")
            if target.exists():
                old_bytes = target.read_bytes()
                old = old_bytes.decode("utf-8")
                base_hash = _hash(old_bytes)
            else:
                old, base_hash = "", None
        except (ValueError, UnicodeDecodeError, OSError, RuntimeError) as error:
            return f"Error: {error}"

        rel = target.relative_to(self.root).as_posix()
        if base_hash is not None and old == new_content:
            return f"No changes: {rel} already has this content."

        diff = "".join(difflib.unified_diff(
            old.splitlines(keepends=True),
            new_content.splitlines(keepends=True),
            fromfile=f"a/{rel}" if base_hash else "/dev/null",
            tofile=f"b/{rel}",
        ))

        previous_pending = self.pending.copy()
        previous_decisions = self.decisions.copy()
        for old_id in [i for i, p in self.pending.items() if p.path == rel]:
            del self.pending[old_id]
            self.decisions[old_id] = "superseded"

        change_id = uuid.uuid4().hex[:6]
        self.pending[change_id] = Proposal(
            change_id,
            rel,
            new_content,
            reason,
            base_hash,
            diff,
            self.active_task_id,
        )
        try:
            self._persist()
        except OSError as error:
            self.pending = previous_pending
            self.decisions = previous_decisions
            return f"Error saving proposed change: {error}"

        added = sum(1 for l in diff.splitlines() if l.startswith("+") and not l.startswith("+++"))
        removed = sum(1 for l in diff.splitlines() if l.startswith("-") and not l.startswith("---"))
        return (
            f"Proposed change {change_id} for {rel} (+{added} -{removed}). "
            "NOT applied: the user must review and approve it. "
            "Do not tell the user the file was changed."
        )

    # ---- Tool B (human-facing, never registered on the agent) ----
    def apply(self, change_id: str, *, for_gate: bool = False) -> str:
        proposal = self.pending.get(change_id)
        if proposal is None:
            return f"Error: no pending change '{change_id}'."
        try:
            target = self._resolve(proposal.path)
            if proposal.base_hash is None:
                changed = target.exists()
            else:
                changed = not target.exists() or _hash(target.read_bytes()) != proposal.base_hash
            if changed:
                previous_pending = self.pending.copy()
                previous_decisions = self.decisions.copy()
                del self.pending[change_id]
                self.decisions[change_id] = "stale"
                try:
                    self._persist()
                except OSError as error:
                    self.pending = previous_pending
                    self.decisions = previous_decisions
                    return f"Rejected automatically, but could not save approval state: {error}"
                return (f"Rejected automatically: {proposal.path} changed after the proposal "
                        "was made. Ask the agent to propose it again.")
            self._prepare_backup(proposal, target)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(proposal.new_content.encode("utf-8"))
            if not for_gate:
                self._set_backup_status(change_id, "applied")
        except (ValueError, OSError, RuntimeError) as error:
            if self._backup_entry(change_id) is not None:
                try:
                    self._restore_backup(change_id)
                    self._set_backup_status(change_id, "restored")
                except (OSError, RuntimeError, ValueError) as restore_error:
                    return (
                        f"Error applying {change_id}: {error}; "
                        f"backup restoration failed: {restore_error}"
                    )
            return f"Error applying {change_id}: {error}"
        previous_pending = self.pending.copy()
        previous_decisions = self.decisions.copy()
        del self.pending[change_id]
        self.decisions[change_id] = "applied"
        try:
            self._persist()
        except OSError as error:
            self.pending = previous_pending
            self.decisions = previous_decisions
            try:
                self._restore_backup(change_id)
                self._set_backup_status(change_id, "restored")
            except (OSError, RuntimeError, ValueError) as restore_error:
                return (
                    f"Applied {proposal.path}, approval state failed: {error}; "
                    f"backup restoration failed: {restore_error}"
                )
            return (
                f"Could not persist approval state: {error}; "
                f"restored {proposal.path} from its backup."
            )
        return f"Applied {change_id}: {proposal.path}"

    def complete_gate(self, change_ids: list[str]) -> None:
        for change_id in change_ids:
            self._set_backup_status(change_id, "applied")

    def _read_backup_index(self) -> list[dict[str, object]]:
        try:
            data = json.loads(self.backup_index_path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return []
        except (OSError, UnicodeError, json.JSONDecodeError) as error:
            raise RuntimeError(f"Cannot load change backup index: {error}") from error
        if not isinstance(data, dict) or not isinstance(data.get("changes"), list):
            raise RuntimeError("Change backup index has an invalid format.")
        return data["changes"]

    def _write_backup_index(self, entries: list[dict[str, object]]) -> None:
        self.backup_root.mkdir(parents=True, exist_ok=True)
        temporary = self.backup_index_path.with_name(
            f"{self.backup_index_path.name}.{uuid.uuid4().hex}.tmp"
        )
        try:
            temporary.write_text(
                json.dumps({"changes": entries}, indent=2),
                encoding="utf-8",
            )
            temporary.replace(self.backup_index_path)
        finally:
            if temporary.exists():
                temporary.unlink()

    def _backup_entry(self, change_id: str) -> dict[str, object] | None:
        return next(
            (
                entry for entry in self._read_backup_index()
                if entry.get("id") == change_id
            ),
            None,
        )

    def _prepare_backup(self, proposal: Proposal, target: Path) -> None:
        entries = self._read_backup_index()
        if any(entry.get("id") == proposal.id for entry in entries):
            raise RuntimeError(f"Backup already exists for change '{proposal.id}'.")
        existed = target.exists()
        old_bytes = target.read_bytes() if existed else b""
        directory = self.backup_root / proposal.id
        directory.mkdir(parents=True, exist_ok=False)
        entry: dict[str, object] = {
            "id": proposal.id,
            "task_id": proposal.task_id,
            "path": proposal.path,
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "existed": existed,
            "old_bytes": base64.b64encode(old_bytes).decode("ascii"),
            "post_hash": _hash(proposal.new_content.encode("utf-8")),
            "diff": proposal.diff,
            "status": "in_progress",
        }
        try:
            (directory / "backup.json").write_text(
                json.dumps(entry, indent=2),
                encoding="utf-8",
            )
            entries.append(entry)
            self._write_backup_index(entries)
            self._prune_backups()
        except OSError:
            if directory.exists():
                shutil.rmtree(directory)
            raise

    def _set_backup_status(self, change_id: str, status: str) -> None:
        entries = self._read_backup_index()
        found = False
        for entry in entries:
            if entry.get("id") == change_id:
                entry["status"] = status
                found = True
        if found:
            self._write_backup_index(entries)
            backup_file = self.backup_root / change_id / "backup.json"
            if backup_file.exists():
                backup_file.write_text(
                    json.dumps(self._backup_entry(change_id), indent=2),
                    encoding="utf-8",
                )
            if status == "applied":
                self._prune_backups()

    def _restore_backup(self, change_id: str) -> None:
        entry = self._backup_entry(change_id)
        if entry is None:
            raise ValueError(f"No backup exists for change '{change_id}'.")
        relative = entry.get("path")
        if not isinstance(relative, str):
            raise RuntimeError(f"Backup for '{change_id}' has an invalid path.")
        target = self._resolve(relative)
        if entry.get("existed") is True:
            encoded = entry.get("old_bytes")
            if not isinstance(encoded, str):
                raise RuntimeError(f"Backup for '{change_id}' has invalid file data.")
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(base64.b64decode(encoded))
        elif target.exists():
            target.unlink()

    def recover_interrupted_backups(self) -> list[str]:
        recovered: list[str] = []
        for entry in self._read_backup_index():
            if entry.get("status") != "in_progress":
                continue
            change_id = entry.get("id")
            if not isinstance(change_id, str):
                raise RuntimeError("Change backup index contains an invalid ID.")
            self._restore_backup(change_id)
            self._set_backup_status(change_id, "recovered")
            recovered.append(change_id)
        return recovered

    def _prune_backups(self) -> None:
        entries = self._read_backup_index()
        applied = [
            entry for entry in entries
            if entry.get("status") != "in_progress"
        ]
        remove_count = max(0, len(applied) - MAX_BACKUPS)
        removed = applied[:remove_count]
        if not removed:
            return
        removed_ids = {entry.get("id") for entry in removed}
        kept = [entry for entry in entries if entry.get("id") not in removed_ids]
        self._write_backup_index(kept)
        for change_id in removed_ids:
            if isinstance(change_id, str):
                directory = self.backup_root / change_id
                if directory.is_dir():
                    shutil.rmtree(directory)

    def undo_entries(self) -> list[dict[str, object]]:
        return [
            entry for entry in self._read_backup_index()
            if entry.get("status") == "applied"
        ]

    def restore_changes(self, change_ids: list[str]) -> None:
        for change_id in change_ids:
            if self._backup_entry(change_id) is None:
                raise ValueError(f"No backup exists for change '{change_id}'.")
        for change_id in change_ids:
            self._restore_backup(change_id)
            self._set_backup_status(change_id, "restored")

    def undo(
        self,
        selector: str,
        *,
        force: bool = False,
    ) -> tuple[str, dict[str, list[str]]]:
        entries = self.undo_entries()
        if selector == "last":
            selected = entries[-1:]
        else:
            selected = [
                entry for entry in entries
                if entry.get("id") == selector or entry.get("task_id") == selector
            ]
        if not selected:
            return f"No applied change found for '{selector}'.", {}
        for entry in selected:
            change_id = entry.get("id")
            relative = entry.get("path")
            if not isinstance(change_id, str) or not isinstance(relative, str):
                raise RuntimeError("Change backup index contains invalid metadata.")
            target = self._resolve(relative)
            current_hash = _hash(target.read_bytes()) if target.is_file() else None
            if not force and current_hash != entry.get("post_hash"):
                return (
                    f"Refused to undo {change_id}: {relative} changed after it was applied. "
                    "Use --force to restore anyway.",
                    {},
                )
        task_ids: dict[str, list[str]] = {}
        for entry in selected:
            change_id = str(entry["id"])
            self._restore_backup(change_id)
            self._set_backup_status(change_id, "undone")
            task_id = entry.get("task_id")
            if isinstance(task_id, str):
                task_ids.setdefault(task_id, []).append(change_id)
        ids = ", ".join(str(entry["id"]) for entry in selected)
        return f"Restored change(s): {ids}.", task_ids

    def reject(self, change_id: str) -> str:
        proposal = self.pending.pop(change_id, None)
        if proposal is None:
            return f"Error: no pending change '{change_id}'."
        previous_decisions = self.decisions.copy()
        self.decisions[change_id] = "rejected"
        try:
            self._persist()
        except OSError as error:
            self.pending[change_id] = proposal
            self.decisions = previous_decisions
            return f"Error saving rejection: {error}"
        return f"Rejected {change_id}. File untouched."

    def review(self) -> str:
        if not self.pending:
            return "No pending changes."
        blocks = []
        for p in self.pending.values():
            diff = p.diff if len(p.diff) <= MAX_DIFF_CHARS else p.diff[:MAX_DIFF_CHARS] + "\n[diff truncated]"
            blocks.append(f"--- {p.id}: {p.path} ---\nReason: {p.reason}\n{diff}")
        return "\n\n".join(blocks) + "\n\nUse /apply <id|all> or /reject <id|all>."