from __future__ import annotations

import asyncio
import difflib
import logging
from threading import Event
import traceback
from dataclasses import dataclass

from rich.markdown import Markdown
from rich.text import Text
from pydantic_ai.messages import (
    FinalResultEvent,
    PartDeltaEvent,
    ThinkingPartDelta,
    TextPartDelta,
)
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.events import Key
from textual.worker import Worker, WorkerCancelled
from textual.widgets import Footer, Header, Input, LoadingIndicator, RichLog, Static

from pydantic_ai import Agent

from llm.call_settings import (
    ModelOutputLimitError,
    estimate_text_tokens,
    run_agent_sync,
    strip_thinking_parts,
)
from main import AppContext
from reliability_config import AUTO_APPLY
from skills.skill_manager import SkillManager
from tools.agents_md import load_instruction_context
from ui.widgets import (
    DiffReviewScreen,
    ResumePlanScreen,
    ReviewResult,
    SelectableRichLog,
    StatusBar,
    SuggestionList,
    TaskSidebar,
)

COMMAND_DESCRIPTIONS = {
    "/init": "Create or refresh AGENTS.md.",
    "/changes": "Review pending file changes.",
    "/apply": "Approve a pending change by ID or all changes.",
    "/reject": "Reject a pending change by ID or all changes.",
    "/tasks": "Show task progress and statuses.",
    "/task-history": "Show events for a task.",
    "/task-retry": "Retry a failed or blocked task.",
    "/execute-plan": "Continue a task plan.",
    "/plan": "Analyze and save a task plan.",
    "/clear": "Clear the conversation log.",
    "/help": "Show available commands.",
    "/autoapply": "Turn automatic proposal approval on or off.",
    "/undo": "Restore a previously applied change.",
    "/trace": "Show a task execution trace summary.",
    "/scope-approve": "Approve inferred file scope for a task.",
    "/model": "List installed Ollama models or switch the active model.",
    "/diff": "Open the pending-change review screen.",
    "/quit": "Exit the terminal UI.",
}
TASK_ID_COMMANDS = {"/execute-plan", "/task-history", "/task-retry"}


@dataclass
class RequestOutcome:
    output: str
    message_history: object | None = None


class CodingAgentApp(App[None]):
    TITLE = "Rakanye Code"
    BINDINGS = [
        Binding("ctrl+t", "toggle_sidebar", "Toggle tasks"),
        Binding("ctrl+c", "cancel_current", "Copy / cancel run", priority=True),
        Binding("tab", "complete_suggestion", "Complete suggestion", priority=True),
        Binding("escape", "dismiss_suggestions", "Close suggestions"),
    ]
    CSS = """
    Screen {
        layout: vertical;
    }
    #workspace-layout {
        height: 1fr;
    }
    #main-pane {
        width: 1fr;
    }
    #conversation {
        height: 1fr;
        border: round $primary;
    }
    #streaming-response {
        height: auto;
        max-height: 8;
        overflow-y: auto;
        display: none;
        border: round $secondary;
        padding: 0 1;
    }
    #suggestions {
        height: auto;
        max-height: 9;
        display: none;
        border: round $accent;
    }
    #prompt {
        height: 3;
        margin-top: 1;
    }
    #task-sidebar {
        width: 42;
        border-left: round $primary;
        padding: 0 1;
    }
    .sidebar-title, .dialog-title {
        text-style: bold;
        padding: 0 1;
    }
    #activity-row {
        height: 1;
        color: $warning;
        display: none;
    }
    #status-bar {
        height: 1;
        background: $panel;
        color: $text;
        padding: 0 1;
    }
    #review-dialog, #resume-dialog {
        width: 90%;
        height: 85%;
        border: round $primary;
        background: $surface;
        padding: 1;
    }
    #review-layout {
        height: 1fr;
    }
    #review-files {
        width: 30%;
        border: round $secondary;
    }
    #review-diff {
        width: 1fr;
        border: round $secondary;
    }
    #diff-content {
        height: 1fr;
    }
    .key-help {
        height: 1;
        color: $text-muted;
    }
    """

    def __init__(
        self,
        context: AppContext,
        *,
        model_name: str | None = None,
        skills: SkillManager | None = None,
        fake: bool = False,
    ) -> None:
        super().__init__()
        self.context = context
        self.model_name = model_name or context.llm_factory.model_for("chat")
        self.skills = skills or SkillManager(context.workspace_root / "skills")
        self.fake = fake
        self.auto_apply = AUTO_APPLY
        self.context.task_executor.auto_apply = self.auto_apply
        self.message_history: object | None = None
        self.input_history: list[str] = []
        self.history_index: int | None = None
        self._active_worker: Worker[RequestOutcome] | None = None
        self._cancel_requested = False
        self._current_prompt: str | None = None
        self._suppressed_suggestion_value: str | None = None
        self._completions: list[str] = []
        self._pending_before_request: set[str] = set()
        self._resume_candidates: list[str] = []
        self._error_logger = logging.getLogger(f"ui.error.{id(self)}")
        self._error_logger.setLevel(logging.ERROR)
        self._error_logger.propagate = False
        log_path = context.workspace_root / ".agent" / "ui.log"
        log_path.parent.mkdir(parents=True, exist_ok=True)
        handler = logging.FileHandler(log_path, encoding="utf-8")
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
        self._error_logger.addHandler(handler)

    def compose(self) -> ComposeResult:
        yield Header()
        with Horizontal(id="workspace-layout"):
            with Vertical(id="main-pane"):
                yield SelectableRichLog(id="conversation", wrap=True, markup=False)
                yield Static("", id="streaming-response")
                yield SuggestionList(id="suggestions")
                with Horizontal(id="activity-row"):
                    yield LoadingIndicator(id="spinner")
                    yield Static("", id="activity")
                yield Input(
                    placeholder="Ask a question or enter a slash command…",
                    id="prompt",
                )
            yield TaskSidebar(self.context.tracker)
        yield StatusBar(id="status-bar")
        yield Footer()

    def on_mount(self) -> None:
        self._refresh_state()
        self.query_one("#prompt", Input).focus()
        if self.context.change_store.pending:
            self._open_diff_review()

    def on_unmount(self) -> None:
        for handler in self._error_logger.handlers[:]:
            handler.close()
            self._error_logger.removeHandler(handler)

    def on_input_changed(self, event: Input.Changed) -> None:
        if event.input.id != "prompt":
            return
        if event.value.casefold() == "/model":
            self.query_one("#suggestions", SuggestionList).set_suggestions([])
            self._completions = []
            return
        if event.value == self._suppressed_suggestion_value:
            self.query_one("#suggestions", SuggestionList).set_suggestions([])
            self._completions = []
            return
        self._suppressed_suggestion_value = None
        self._update_suggestions(event.value)

    def on_input_submitted(self, event: Input.Submitted) -> None:
        if event.input.id != "prompt":
            return
        suggestions = self.query_one("#suggestions", SuggestionList)
        if suggestions.display and suggestions.highlighted is not None:
            self._complete_highlighted()
            return
        prompt = event.value.strip()
        if prompt:
            event.input.value = ""
            self.run_worker(
                self._submit_prompt(prompt),
                name="submit-prompt",
                group="ui-flow",
                exclusive=False,
                thread=False,
            )
        event.input.value = ""

    def on_option_list_option_selected(
        self,
        event: SuggestionList.OptionSelected,
    ) -> None:
        if event.option.id is not None:
            index = int(event.option.id.removeprefix("completion-"))
            self._complete(self._completions[index])

    def on_key(self, event: Key) -> None:
        if event.key not in {"up", "down"}:
            return
        suggestions = self.query_one("#suggestions", SuggestionList)
        if suggestions.display:
            return
        if not self.input_history:
            return
        if event.key == "up":
            self.history_index = (
                len(self.input_history) - 1
                if self.history_index is None
                else max(0, self.history_index - 1)
            )
        elif self.history_index is not None:
            self.history_index += 1
            if self.history_index >= len(self.input_history):
                self.history_index = None
        if self.history_index is not None:
            self.query_one("#prompt", Input).value = self.input_history[self.history_index]
        else:
            self.query_one("#prompt", Input).value = ""
        event.stop()

    async def _submit_prompt(self, prompt: str) -> None:
        if prompt.casefold() == "yes" and getattr(self, "_suggested_plan_request", None):
            prompt = f"/plan {self._suggested_plan_request}"
            self._suggested_plan_request = None
        self.input_history.append(prompt)
        self.history_index = None
        self._write_user(prompt)
        if prompt.startswith("/"):
            command, _, args = prompt.partition(" ")
            local = self._handle_ui_command(command.casefold(), args.strip())
            if local is not None:
                self._write_output(local)
                self._refresh_state()
                if command.casefold() == "/diff":
                    self._open_diff_review()
                elif (
                    command.casefold() != "/quit"
                    and self.context.change_store.pending
                ):
                    self._open_diff_review()
                return
            registered = self.context.commands
            if command.casefold() not in registered:
                self._write_output(self._unknown_command(command))
                self._refresh_state()
                if self.context.change_store.pending:
                    self._open_diff_review()
                return
        self._show_busy(prompt)
        await self._process_request(prompt)

    def _handle_ui_command(self, command: str, args: str) -> str | None:
        if command == "/clear":
            self.query_one("#conversation", RichLog).clear()
            return "Conversation cleared."
        if command == "/help":
            return "\n".join(
                f"- **{name}** — {description}"
                for name, description in self._available_commands().items()
            )
        if command == "/autoapply":
            value = args.casefold()
            if value not in {"on", "off"}:
                return "Usage: /autoapply on|off"
            self.auto_apply = value == "on"
            self.context.task_executor.auto_apply = self.auto_apply
            return f"Automatic proposal approval is {'on' if self.auto_apply else 'off'}."
        if command == "/model":
            return self._handle_model_command(args)
        if command == "/diff":
            return (
                "No pending changes."
                if not self.context.change_store.pending
                else "Opening pending-change review."
            )
        if command == "/quit":
            self.exit()
            return "Goodbye."
        return None

    def _available_commands(self) -> dict[str, str]:
        descriptions = {
            command: COMMAND_DESCRIPTIONS.get(command, "Run a registered command.")
            for command in self.context.commands
        }
        descriptions.update(
            {
                "/clear": COMMAND_DESCRIPTIONS["/clear"],
                "/help": COMMAND_DESCRIPTIONS["/help"],
                "/autoapply": COMMAND_DESCRIPTIONS["/autoapply"],
                "/model": COMMAND_DESCRIPTIONS["/model"],
                "/diff": COMMAND_DESCRIPTIONS["/diff"],
                "/quit": COMMAND_DESCRIPTIONS["/quit"],
            }
        )
        return dict(sorted(descriptions.items()))

    def _handle_model_command(self, args: str) -> str:
        try:
            installed_models = self.context.llm_factory.available_models()
        except (OSError, ValueError) as error:
            return f"Could not list installed Ollama models: {error}"

        model_name = args.strip()
        if not model_name:
            if not installed_models:
                return "No Ollama models are installed."
            models = [
                f"{'* ' if name == self.model_name else '  '}{name}"
                for name in installed_models
            ]
            return (
                f"Installed models (* is active: {self.model_name}):\n"
                + "\n".join(models)
                + "\nUse /model model-name to switch."
            )
        if model_name.casefold() == "default":
            self.context.llm_factory.reset_model()
            self._apply_model_selection()
            return "Restored configured model choices for chat, planning, execution, and verification."
        if len(model_name.split()) != 1:
            return "Usage: /model [installed-model-name|default]"
        if model_name not in installed_models:
            return (
                f"Model '{model_name}' is not installed. Use /model to list installed "
                "models; this command never downloads models."
            )

        self.context.llm_factory.select_model(model_name)
        self._apply_model_selection()
        return (
            f"Active model set to {model_name} for chat, planning, execution, "
            "and verification."
        )

    def _apply_model_selection(self) -> None:
        roles = (
            (self.context.agent, "chat"),
            (self.context.task_executor.agent, "executor"),
            (self.context.task_executor.verifier_agent, "verifier"),
        )
        for agent, role in roles:
            if isinstance(agent, Agent):
                agent.model = self.context.llm_factory.create_model(role)
        self.context.task_decomposer.set_model(self.context.llm_factory)
        self.model_name = self.context.llm_factory.model_for("chat")

    def _unknown_command(self, command: str) -> str:
        candidates = list(self._available_commands())
        matches = difflib.get_close_matches(command.casefold(), candidates, n=1)
        if matches:
            return f"Unknown command: {command}. Did you mean {matches[0]}?"
        return f"Unknown command: {command}. Use /help to list available commands."

    def _update_suggestions(self, value: str) -> None:
        suggestion_list = self.query_one("#suggestions", SuggestionList)
        if not value.startswith("/"):
            suggestion_list.set_suggestions([])
            self._completions = []
            return

        command, separator, arguments = value.partition(" ")
        choices: list[tuple[str, str]] = []
        if not separator:
            for name, description in self._available_commands().items():
                if name.startswith(command.casefold()):
                    choices.append((name, f"{name} — {description}"))
        elif command.casefold() in TASK_ID_COMMANDS:
            task_prefix = arguments.strip()
            for task in self.context.tracker.list_tasks():
                if task.id.startswith(task_prefix):
                    completion = f"{command.casefold()} {task.id}"
                    choices.append(
                        (completion, f"{task.id} — {task.title}")
                    )

        self._completions = [completion for completion, _ in choices]
        suggestion_list.set_suggestions(
            [(f"completion-{index}", label) for index, (_, label) in enumerate(choices)]
        )

    def _complete_highlighted(self) -> None:
        suggestions = self.query_one("#suggestions", SuggestionList)
        if suggestions.highlighted is None:
            return
        index = suggestions.highlighted
        if 0 <= index < len(self._completions):
            self._complete(self._completions[index])

    def _complete(self, completion: str) -> None:
        completed_value = completion + " "
        self._suppressed_suggestion_value = completed_value
        self.query_one("#prompt", Input).value = completed_value
        self.query_one("#suggestions", SuggestionList).display = False
        self._completions = []

    def _build_instructions(self, prompt: str) -> str | None:
        parts: list[str] = []
        rules = load_instruction_context(self.context.workspace_root)
        if rules:
            parts.append(f"Project instructions (follow these):\n{rules}")
        picked = self.skills.select(prompt)
        if picked:
            parts.append(
                "\n\n".join(
                    f"## Skill: {skill.name}\n{self.skills.load(skill.name)}"
                    for skill in picked
                )
            )
        return "\n\n".join(parts) or None

    async def _process_request(self, prompt: str) -> None:
        if not prompt.startswith("/") and self.context.complexity_analyzer.analyze(
            prompt
        ).decision == "decompose":
            self._suggested_plan_request = prompt
            self._write_agent(
                f"This request is best handled as a plan: `/plan {prompt}`. "
                "Press Enter with `yes` to start it."
            )
            self._finish_request()
            self._refresh_state()
            return
        history = self.message_history
        store = self.context.change_store
        thread_done = Event()
        self._pending_before_request = set(store.pending)
        self._resume_candidates = self._root_ids_for_proposals(
            list(store.pending.values())
        )

        def request() -> RequestOutcome:
            try:
                if prompt.startswith("/"):
                    command, _, args = prompt.partition(" ")
                    handler = self.context.commands[command.casefold()]
                    return RequestOutcome(handler(self.context.agent, args.strip()))

                streamed_parts: list[str] = []

                async def stream_events(_context, events) -> None:
                    del _context
                    final_output = False
                    thinking_text = ""
                    async for event in events:
                        if isinstance(event, FinalResultEvent):
                            final_output = event.tool_name is None
                        elif (
                            isinstance(event, PartDeltaEvent)
                            and isinstance(event.delta, ThinkingPartDelta)
                        ):
                            thinking_text += event.delta.content_delta or ""
                            token_count = estimate_text_tokens(thinking_text)
                            self.call_from_thread(
                                self._update_thinking_status,
                                token_count,
                            )
                        elif (
                            final_output
                            and isinstance(event, PartDeltaEvent)
                            and isinstance(event.delta, TextPartDelta)
                        ):
                            streamed_parts.append(event.delta.content_delta)
                            self.call_from_thread(
                                self._update_streaming_response,
                                "".join(streamed_parts),
                            )

                result = run_agent_sync(
                    self.context.agent,
                    "chat",
                    prompt,
                    message_history=history,
                    instructions=self._build_instructions(prompt),
                    event_stream_handler=stream_events,
                )
                return RequestOutcome(
                    str(result.output),
                    strip_thinking_parts(result.all_messages()),
                )
            finally:
                thread_done.set()

        self._current_prompt = prompt
        self._cancel_requested = False
        worker = self.run_worker(
            request,
            name="agent-request",
            group="agent",
            exclusive=True,
            thread=True,
            exit_on_error=False,
        )
        self._active_worker = worker
        try:
            outcome = await worker.wait()
        except WorkerCancelled:
            await asyncio.to_thread(thread_done.wait)
            self.context.tracker.recover_interrupted()
            self._write_output(
                "Run cancelled. Interrupted tasks were marked for recovery."
            )
            self._finish_request()
            self._refresh_state()
            if self.context.change_store.pending:
                self._open_diff_review()
            return
        except ModelOutputLimitError as error:
            self._write_output(str(error))
            self._finish_request()
            self._refresh_state()
            return
        except Exception as error:
            if self._cancel_requested:
                await asyncio.to_thread(thread_done.wait)
                self.context.tracker.recover_interrupted()
                self._write_output(
                    "Run cancelled. Interrupted tasks were marked for recovery."
                )
                self._finish_request()
                self._refresh_state()
                if self.context.change_store.pending:
                    self._open_diff_review()
                return
            self._error_logger.error("%s", traceback.format_exc())
            self._write_output(
                f"Error: {type(error).__name__}: {' '.join(str(error).split())[:240]}"
            )
            self._finish_request()
            self._refresh_state()
            return

        if self._cancel_requested:
            await asyncio.to_thread(thread_done.wait)
            self.context.tracker.recover_interrupted()
            self._write_output(
                "Run cancelled. Interrupted tasks were marked for recovery."
            )
            self._finish_request()
            self._refresh_state()
            if self.context.change_store.pending:
                self._open_diff_review()
            return

        if prompt.startswith("/"):
            self._write_output(outcome.output)
        else:
            self.message_history = outcome.message_history
            self._write_agent(outcome.output)
        self._finish_request()
        self._refresh_state()
        self._handle_pending_after_request(prompt)

    def _finish_request(self) -> None:
        self._active_worker = None
        self._cancel_requested = False
        self._current_prompt = None
        streaming = self.query_one("#streaming-response", Static)
        streaming.update("")
        streaming.display = False
        self.query_one("#prompt", Input).disabled = False
        self.query_one("#activity-row", Horizontal).display = False
        self.query_one("#prompt", Input).focus()

    def _show_busy(self, prompt: str) -> None:
        self.query_one("#prompt", Input).disabled = True
        streaming = self.query_one("#streaming-response", Static)
        streaming.update("")
        streaming.display = False
        activity = self.query_one("#activity", Static)
        activity.update(f"Working: {self._current_task_title(prompt)}")
        self.query_one("#activity-row", Horizontal).display = True

    def _update_thinking_status(self, token_count: int) -> None:
        self.query_one("#activity", Static).update(
            f"Thinking… ({token_count} tokens)"
        )

    def _current_task_title(self, prompt: str) -> str:
        command, _, args = prompt.partition(" ")
        if command.casefold() == "/execute-plan":
            task = self.context.tracker.get_task(args.strip())
            if task is not None:
                return task.title
        return command if prompt.startswith("/") else "agent response"

    def _handle_pending_after_request(self, prompt: str) -> None:
        store = self.context.change_store
        is_plan_execution = prompt.partition(" ")[0].casefold() == "/execute-plan"
        if self.auto_apply and not is_plan_execution:
            new_proposals = [
                proposal
                for proposal in store.pending.values()
                if proposal.id not in self._pending_before_request
            ]
            for proposal in new_proposals:
                self._write_output(store.apply(proposal.id))
            if not store.pending:
                roots = set(self._resume_candidates)
                roots.update(self._root_ids_for_proposals(new_proposals))
                if roots:
                    self._offer_resume(sorted(roots))
            else:
                self._open_diff_review()
            self._refresh_state()
            return
        if store.pending:
            self._open_diff_review()
            return
        command = prompt.partition(" ")[0].casefold()
        if command in {"/apply", "/reject"} and self._resume_candidates:
            self._offer_resume(self._resume_candidates)

    def _open_diff_review(self) -> None:
        if self.context.change_store.pending:
            self.push_screen(
                DiffReviewScreen(
                    self.context.change_store,
                    self.context.tracker,
                ),
                callback=self._review_finished,
            )

    def _review_finished(self, result: ReviewResult | None) -> None:
        self._refresh_state()
        if result is None:
            return
        for message in result.messages:
            self._write_output(message)
        if result.resume_task_ids:
            self._offer_resume(result.resume_task_ids)

    def _root_ids_for_proposals(self, proposals) -> list[str]:
        roots = {
            root_id
            for proposal in proposals
            if (root_id := self._root_task_id(proposal.task_id)) is not None
        }
        return sorted(roots)

    def _root_task_id(self, task_id: str | None) -> str | None:
        task = self.context.tracker.get_task(task_id) if task_id else None
        if task is None:
            return None
        while task.parent_task_id:
            parent = self.context.tracker.get_task(task.parent_task_id)
            if parent is None:
                break
            task = parent
        return task.id

    def _offer_resume(self, task_ids: list[str]) -> None:
        tasks = [
            (task_id, task.title)
            for task_id in task_ids
            if (task := self.context.tracker.get_task(task_id)) is not None
        ]
        if tasks:
            self.push_screen(ResumePlanScreen(tasks), callback=self._resume_selected)

    def _resume_selected(self, task_id: str | None) -> None:
        if task_id:
            self.run_worker(
                self._submit_prompt(f"/execute-plan {task_id}"),
                name="resume-plan",
                group="ui-flow",
                exclusive=False,
                thread=False,
            )

    def _refresh_state(self) -> None:
        self.query_one(TaskSidebar).refresh_tasks()
        self.query_one("#status-bar", StatusBar).update_status(
            self.model_name,
            self.context.workspace_root,
            len(self.context.change_store.pending),
            self.auto_apply,
        )

    def _write_user(self, text: str) -> None:
        self.query_one("#conversation", RichLog).write(
            Text(f"You\n{text}", style="bold cyan")
        )

    def _write_agent(self, text: str) -> None:
        self.query_one("#conversation", RichLog).write(
            Markdown(f"**Agent**\n\n{text}")
        )

    def _write_output(self, text: str) -> None:
        self.query_one("#conversation", RichLog).write(
            Markdown(f"**Output**\n\n{text}")
        )

    def _update_streaming_response(self, text: str) -> None:
        streaming = self.query_one("#streaming-response", Static)
        streaming.update(Markdown(f"**Agent**\n\n{text}"))
        streaming.display = True

    def action_toggle_sidebar(self) -> None:
        sidebar = self.query_one(TaskSidebar)
        sidebar.display = not sidebar.display

    def action_complete_suggestion(self) -> None:
        self._complete_highlighted()

    def action_dismiss_suggestions(self) -> None:
        suggestions = self.query_one("#suggestions", SuggestionList)
        if suggestions.display:
            suggestions.display = False
            self._suppressed_suggestion_value = self.query_one("#prompt", Input).value

    def action_cancel_current(self) -> None:
        selected_text = self.screen.get_selected_text()
        if selected_text is not None:
            self.copy_to_clipboard(selected_text)
            self.notify("Selected text copied.")
            return
        worker = self._active_worker
        if worker is None:
            self._write_output("No agent run is active.")
            return
        self._cancel_requested = True
        worker.cancel()
        self.query_one("#activity", Static).update("Cancelling current run…")

