from __future__ import annotations

import difflib
from dataclasses import dataclass
from pathlib import Path

from rich.text import Text
from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical
from textual.selection import Selection
from textual.screen import ModalScreen
from textual.widgets import (
    Button,
    Label,
    ListItem,
    ListView,
    OptionList,
    RichLog,
    Static,
    Tree,
)
from textual.widgets.option_list import Option
from textual.widgets.tree import TreeNode

from planning.task_planner import Task
from planning.task_tracker import TaskTracker
from tools.changes import ChangeStore, Proposal


STATUS_ICONS = {
    "pending": "○",
    "ready": "●",
    "running": "↻",
    "awaiting_approval": "⌛",
    "verifying": "…",
    "completed": "✓",
    "blocked": "!",
    "failed": "×",
}

STATUS_COLORS = {
    "pending": "dim",
    "ready": "cyan",
    "running": "yellow",
    "awaiting_approval": "magenta",
    "verifying": "yellow",
    "completed": "green",
    "blocked": "red",
    "failed": "red",
}


class SelectableRichLog(RichLog):
    ALLOW_SELECT = True

    def get_selection(self, selection: Selection) -> tuple[str, str]:
        text = "\n".join(line.text.rstrip() for line in self.lines)
        return selection.extract(text), "\n"


class TaskSidebar(Vertical):
    def __init__(self, tracker: TaskTracker) -> None:
        super().__init__(id="task-sidebar")
        self.tracker = tracker

    def compose(self) -> ComposeResult:
        yield Static("Tasks", classes="sidebar-title")
        yield Tree("Task plans", id="task-tree")

    def refresh_tasks(self) -> None:
        tree = self.query_one("#task-tree", Tree)
        tree.root.remove_children()
        tasks = self.tracker.list_tasks()
        by_parent: dict[str | None, list[Task]] = {}
        for task in tasks:
            by_parent.setdefault(task.parent_task_id, []).append(task)

        def add_task(parent_node: TreeNode, task: Task) -> None:
            status = task.status
            icon = STATUS_ICONS.get(status, "?")
            label = Text(
                f"{icon} {task.title} [{task.id}] ({status}, attempts: {task.attempts})",
                style=STATUS_COLORS.get(status, "white"),
            )
            node = parent_node.add(label, data=task.id)
            for child in by_parent.get(task.id, []):
                add_task(node, child)

        for task in by_parent.get(None, []):
            add_task(tree.root, task)
        tree.root.expand_all()


class StatusBar(Static):
    def update_status(
        self,
        model_name: str,
        workspace_root: Path,
        pending_count: int,
        auto_apply: bool,
    ) -> None:
        auto = "on" if auto_apply else "off"
        self.update(
            f"Model: {model_name}  |  Workspace: {workspace_root}  |  "
            f"Pending changes: {pending_count}  |  Auto-apply: {auto}"
        )


class SuggestionList(OptionList):
    def set_suggestions(self, suggestions: list[tuple[str, str]]) -> None:
        self.clear_options()
        for suggestion_id, label in suggestions:
            self.add_option(Option(label, id=suggestion_id))
        self.highlighted = 0 if suggestions else None
        self.display = bool(suggestions)


@dataclass
class ReviewResult:
    messages: list[str]
    resume_task_ids: list[str]


class DiffReviewScreen(ModalScreen[ReviewResult | None]):
    BINDINGS = [
        ("a", "approve_current", "Approve file"),
        ("r", "reject_current", "Reject file"),
        ("shift+a", "approve_all", "Approve all"),
        ("shift+r", "reject_all", "Reject all"),
        ("n", "next_file", "Next file"),
        ("p", "previous_file", "Previous file"),
        ("escape", "cancel_review", "Back"),
    ]

    def __init__(self, store: ChangeStore, tracker: TaskTracker) -> None:
        super().__init__()
        self.store = store
        self.tracker = tracker
        self.messages: list[str] = []
        self.resume_task_ids: set[str] = set()

    def compose(self) -> ComposeResult:
        with Vertical(id="review-dialog"):
            yield Static("Review pending changes", classes="dialog-title")
            with Horizontal(id="review-layout"):
                with Vertical(id="review-files"):
                    yield ListView(
                        *[
                            ListItem(Label(proposal.path), id=f"proposal-{proposal.id}")
                            for proposal in self.store.pending.values()
                        ],
                        initial_index=0,
                        id="proposal-list",
                    )
                with Vertical(id="review-diff"):
                    yield SelectableRichLog(id="diff-content", wrap=False, markup=False)
            yield Static(
                "a approve  r reject  A approve all  R reject all  "
                "n/p next/previous  Esc back",
                classes="key-help",
            )

    def on_mount(self) -> None:
        self._show_selected_diff()

    def on_list_view_selected(self, event: ListView.Selected) -> None:
        if event.list_view.id == "proposal-list":
            self._show_selected_diff()

    def _proposals(self) -> list[Proposal]:
        return list(self.store.pending.values())

    def _selected_index(self) -> int:
        view = self.query_one("#proposal-list", ListView)
        return view.index or 0

    def _show_selected_diff(self) -> None:
        proposals = self._proposals()
        if not proposals:
            return
        index = min(self._selected_index(), len(proposals) - 1)
        proposal = proposals[index]
        diff = proposal.diff or self._build_diff(proposal)
        log = self.query_one("#diff-content", RichLog)
        log.clear()
        old_line = 0
        new_line = 0
        for line in diff.splitlines():
            if line.startswith("@@"):
                old_part, _, new_part = line.split("@@", 2)[1].strip().partition(" +")
                try:
                    old_line = int(old_part.lstrip("-").split(",", 1)[0]) - 1
                    new_line = int(new_part.lstrip("+").split(",", 1)[0]) - 1
                except ValueError:
                    old_line = new_line = 0
                log.write(Text(line, style="bold cyan"))
            elif line.startswith("+++") or line.startswith("---"):
                log.write(Text(line, style="bold"))
            elif line.startswith("+"):
                new_line += 1
                log.write(Text(f"{new_line:>4} + {line[1:]}", style="green"))
            elif line.startswith("-"):
                old_line += 1
                log.write(Text(f"{old_line:>4} - {line[1:]}", style="red"))
            else:
                old_line += 1
                new_line += 1
                log.write(Text(f"{new_line:>4}   {line[1:] if line else ''}"))

    def _build_diff(self, proposal: Proposal) -> str:
        path = self.store.root / proposal.path
        try:
            old_content = path.read_text(encoding="utf-8") if path.is_file() else ""
        except (OSError, UnicodeError) as error:
            return f"Could not read {proposal.path}: {error}"
        return "".join(
            difflib.unified_diff(
                old_content.splitlines(keepends=True),
                proposal.new_content.splitlines(keepends=True),
                fromfile=f"a/{proposal.path}" if path.exists() else "/dev/null",
                tofile=f"b/{proposal.path}",
            )
        )

    def _remember_resume_task(self, proposal: Proposal) -> None:
        task = self.tracker.get_task(proposal.task_id) if proposal.task_id else None
        while task is not None and task.parent_task_id:
            parent = self.tracker.get_task(task.parent_task_id)
            if parent is None:
                break
            task = parent
        if task is not None:
            self.resume_task_ids.add(task.id)

    def _record_decision(self, proposal: Proposal, result: str) -> None:
        self._remember_resume_task(proposal)
        self.messages.append(result)

    def _finish_if_empty(self) -> bool:
        if self.store.pending:
            self._refresh_list()
            return False
        self.dismiss(
            ReviewResult(
                messages=self.messages,
                resume_task_ids=sorted(self.resume_task_ids),
            )
        )
        return True

    def _refresh_list(self) -> None:
        view = self.query_one("#proposal-list", ListView)
        selected = self._selected_index()
        view.clear()
        for proposal in self._proposals():
            view.append(
                ListItem(Label(proposal.path), id=f"proposal-{proposal.id}")
            )
        if view.children:
            view.index = min(selected, len(view.children) - 1)
            self._show_selected_diff()

    def action_approve_current(self) -> None:
        proposals = self._proposals()
        if not proposals:
            self._finish_if_empty()
            return
        proposal = proposals[min(self._selected_index(), len(proposals) - 1)]
        self._record_decision(proposal, self.store.apply(proposal.id))
        self._finish_if_empty()

    def action_reject_current(self) -> None:
        proposals = self._proposals()
        if not proposals:
            self._finish_if_empty()
            return
        proposal = proposals[min(self._selected_index(), len(proposals) - 1)]
        self._record_decision(proposal, self.store.reject(proposal.id))
        self._finish_if_empty()

    def action_approve_all(self) -> None:
        for proposal in self._proposals():
            self._record_decision(proposal, self.store.apply(proposal.id))
        self._finish_if_empty()

    def action_reject_all(self) -> None:
        for proposal in self._proposals():
            self._record_decision(proposal, self.store.reject(proposal.id))
        self._finish_if_empty()

    def action_next_file(self) -> None:
        view = self.query_one("#proposal-list", ListView)
        if view.children:
            view.index = (self._selected_index() + 1) % len(view.children)
            self._show_selected_diff()

    def action_previous_file(self) -> None:
        view = self.query_one("#proposal-list", ListView)
        if view.children:
            view.index = (self._selected_index() - 1) % len(view.children)
            self._show_selected_diff()

    def action_cancel_review(self) -> None:
        self.dismiss(None)


class ResumePlanScreen(ModalScreen[str | None]):
    def __init__(self, tasks: list[tuple[str, str]]) -> None:
        super().__init__()
        self.tasks = tasks

    def compose(self) -> ComposeResult:
        with Vertical(id="resume-dialog"):
            yield Static(
                "Changes reviewed. Resume a plan?", classes="dialog-title"
            )
            for index, (task_id, title) in enumerate(self.tasks):
                yield Button(
                    f"/execute-plan {task_id} — {title}",
                    id=f"resume-{index}",
                    variant="primary",
                )
            yield Button("Later", id="resume-later")

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "resume-later":
            self.dismiss(None)
            return
        if event.button.id and event.button.id.startswith("resume-"):
            index = int(event.button.id.removeprefix("resume-"))
            self.dismiss(self.tasks[index][0])

