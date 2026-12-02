from __future__ import annotations

import asyncio
from pathlib import Path
import tempfile
from threading import Event
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from pydantic_ai.exceptions import OutputTokenLimitExceeded
from pydantic_ai.messages import (
    FinalResultEvent,
    ModelResponse,
    PartDeltaEvent,
    TextPart,
    TextPartDelta,
    ThinkingPart,
    ThinkingPartDelta,
)
from textual.widgets import Input, RichLog, Static, Tree
from textual.pilot import Pilot

from planning.task_planner import Task
from planning.complexity_assessment import ComplexityAssessment
from ui.app import CodingAgentApp
from ui.fake import build_fake_context
from ui.widgets import DiffReviewScreen, SuggestionList


class CodingAgentAppTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.workspace = Path(self.temp_dir.name)
        self.context = build_fake_context(self.workspace)
        self.app = CodingAgentApp(self.context, model_name="FakeAgent", fake=True)

    def tearDown(self) -> None:
        self.temp_dir.cleanup()

    async def _submit(self, pilot: Pilot, value: str) -> None:
        self.app.query_one("#prompt", Input).value = value
        await pilot.pause()
        await pilot.press("enter")
        await pilot.pause(0.2)

    async def test_slash_popup_filters_registered_commands(self) -> None:
        async with self.app.run_test() as pilot:
            self.app.query_one("#prompt", Input).value = "/exec"
            await pilot.pause()

            suggestions = self.app.query_one("#suggestions", SuggestionList)
            self.assertTrue(suggestions.display)
            self.assertEqual(suggestions.option_count, 1)
            self.assertIn(
                "/execute-plan",
                str(suggestions.get_option_at_index(0).prompt),
            )
            await pilot.press("tab")
            self.assertEqual(
                self.app.query_one("#prompt", Input).value,
                "/execute-plan ",
            )
            self.assertFalse(suggestions.display)

    async def test_model_command_lists_installed_models(self) -> None:
        models = ["qwen2.5-coder:7b", "qwen3.5:4b"]
        with patch.object(
            self.context.llm_factory,
            "available_models",
            return_value=models,
        ):
            async with self.app.run_test() as pilot:
                await self._submit(pilot, "/model")
                conversation = self.app.query_one("#conversation", RichLog)
                output = "\n".join(line.text for line in conversation.lines)

        output = " ".join(output.split())
        self.assertIn("qwen2.5-coder:7b", output)
        self.assertIn("qwen3.5:4b", output)
        self.assertIn("Use /model model-name to switch.", output)

    async def test_model_command_switches_all_configured_roles(self) -> None:
        model_name = "qwen2.5-coder:7b"
        with patch.object(
            self.context.llm_factory,
            "available_models",
            return_value=[model_name],
        ):
            async with self.app.run_test() as pilot:
                await self._submit(pilot, f"/model {model_name}")
                conversation = self.app.query_one("#conversation", RichLog)
                output = "\n".join(line.text for line in conversation.lines)
                output = " ".join(output.split())

        self.assertEqual(self.app.model_name, model_name)
        self.assertEqual(
            {
                self.context.llm_factory.model_for(role)
                for role in ("chat", "planner", "executor", "verifier")
            },
            {model_name},
        )
        self.assertEqual(
            self.context.task_decomposer.agent.model.model_name,
            model_name,
        )
        self.assertIn("planning, execution, and verification", output)

    async def test_model_default_restores_startup_role_choices(self) -> None:
        model_name = "qwen2.5-coder:7b"
        with patch.object(
            self.context.llm_factory,
            "available_models",
            return_value=[model_name],
        ):
            async with self.app.run_test() as pilot:
                await self._submit(pilot, f"/model {model_name}")
                await self._submit(pilot, "/model default")

        self.assertEqual(
            self.context.llm_factory.model_for("chat"),
            self.context.llm_factory.config.chat_model,
        )
        self.assertEqual(
            self.context.llm_factory.model_for("executor"),
            self.context.llm_factory.config.executor_model,
        )
        self.assertEqual(
            self.context.task_decomposer.agent.model.model_name,
            self.context.llm_factory.config.chat_model,
        )

    async def test_model_command_refuses_to_download_uninstalled_models(self) -> None:
        with patch.object(
            self.context.llm_factory,
            "available_models",
            return_value=["qwen3.5:4b"],
        ):
            async with self.app.run_test() as pilot:
                await self._submit(pilot, "/model qwen2.5-coder:7b")
                conversation = self.app.query_one("#conversation", RichLog)
                output = "\n".join(line.text for line in conversation.lines)

        self.assertEqual(self.app.model_name, "FakeAgent")
        self.assertIn("this command never downloads models", output)

    async def test_task_id_suggestions_include_titles_and_complete(self) -> None:
        task = Task(
            id="task-example",
            title="Fix the example",
            description="Repair sample.py.",
        )
        self.context.tracker.add_task(task)

        async with self.app.run_test() as pilot:
            self.app.query_one("#prompt", Input).value = "/task-history "
            await pilot.pause()

            suggestions = self.app.query_one("#suggestions", SuggestionList)
            self.assertEqual(suggestions.option_count, 1)
            self.assertIn("Fix the example", str(suggestions.get_option_at_index(0).prompt))
            await pilot.press("tab")
            self.assertEqual(
                self.app.query_one("#prompt", Input).value,
                "/task-history task-example ",
            )
            self.assertFalse(suggestions.display)

    async def test_plan_command_updates_the_sidebar_tree(self) -> None:
        async with self.app.run_test() as pilot:
            await self._submit(pilot, "/plan Fix typo in sample.py")

            tasks = self.context.tracker.list_tasks()
            self.assertEqual(len(tasks), 1)
            tree = self.app.query_one("#task-tree", Tree)
            self.assertEqual(len(tree.root.children), 1)
            self.assertIn(tasks[0].id, str(tree.root.children[0].label))

    async def test_agent_proposal_opens_diff_and_approval_applies_it(self) -> None:
        async with self.app.run_test() as pilot:
            await self._submit(pilot, "Please propose a sample change.")

            self.assertIsInstance(self.app.screen, DiffReviewScreen)
            diff_lines = self.app.screen.query_one("#diff-content", RichLog).lines
            self.assertIn("VALUE = 2", "\n".join(line.text for line in diff_lines))

            await pilot.press("a")
            await pilot.pause()

            self.assertEqual(
                (self.workspace / "sample.py").read_text(encoding="utf-8"),
                "VALUE = 2\n",
            )
            self.assertFalse(self.context.change_store.pending)

    async def test_rejecting_proposal_keeps_file_unchanged(self) -> None:
        async with self.app.run_test() as pilot:
            await self._submit(pilot, "Please propose a sample change.")
            self.assertIsInstance(self.app.screen, DiffReviewScreen)

            await pilot.press("r")
            await pilot.pause()

            self.assertEqual(
                (self.workspace / "sample.py").read_text(encoding="utf-8"),
                "VALUE = 1\n",
            )
            self.assertFalse(self.context.change_store.pending)

    async def test_autoapply_approves_new_proposals(self) -> None:
        async with self.app.run_test() as pilot:
            await self._submit(pilot, "/autoapply on")
            await self._submit(pilot, "Please propose a sample change.")

            self.assertEqual(
                (self.workspace / "sample.py").read_text(encoding="utf-8"),
                "VALUE = 2\n",
            )
            self.assertFalse(self.context.change_store.pending)
            self.assertNotIsInstance(self.app.screen, DiffReviewScreen)

    async def test_complex_chat_suggests_plan_without_calling_executor(self) -> None:
        assessment = ComplexityAssessment(
            scope=4,
            dependencies=4,
            reasoning=4,
            uncertainty=1,
            novelty=2,
            verification=1,
            explanation="Complex multi-part task.",
            decision="decompose",
        )
        calls = 0

        def unexpected_call(*args, **kwargs):
            nonlocal calls
            calls += 1
            return SimpleNamespace(output="unexpected")

        self.context.agent.run_sync = unexpected_call
        with patch.object(
            self.context.complexity_analyzer,
            "analyze",
            return_value=assessment,
        ):
            async with self.app.run_test() as pilot:
                await self._submit(pilot, "Build a complex task manager API and tests")
                conversation = self.app.query_one("#conversation", RichLog)
                rendered = "\n".join(line.text for line in conversation.lines)
                rendered = " ".join(rendered.split())
                self.assertIn(
                    "/plan Build a complex task manager API and tests",
                    rendered,
                )
                self.assertIn("Press Enter with yes", rendered)
        self.assertEqual(calls, 0)

    async def test_mouse_selection_can_be_copied_with_ctrl_c(self) -> None:
        async with self.app.run_test() as pilot:
            await self._submit(pilot, "/autoapply on")
            await self._submit(pilot, "Please propose a sample change.")

            conversation = self.app.query_one("#conversation", RichLog)
            self.assertTrue(conversation.allow_select)
            conversation.text_select_all()
            await pilot.pause()
            await pilot.press("ctrl+c")

            self.assertIn("Fake response to:", self.app.clipboard)

    async def test_agent_text_streams_before_the_response_finishes(self) -> None:
        started = Event()
        release = Event()
        call_settings: list[dict[str, object]] = []

        def stream_run(prompt: str, **kwargs):
            del prompt
            call_settings.append(kwargs["model_settings"])

            async def stream_response() -> None:
                async def events():
                    yield FinalResultEvent(tool_name=None, tool_call_id=None)
                    yield PartDeltaEvent(
                        index=0,
                        delta=ThinkingPartDelta(content_delta="private reasoning"),
                    )
                    yield PartDeltaEvent(
                        index=1,
                        delta=TextPartDelta(content_delta="Partial "),
                    )
                    started.set()
                    release.wait(timeout=5)
                    yield PartDeltaEvent(
                        index=0,
                        delta=TextPartDelta(content_delta="reply"),
                    )

                await kwargs["event_stream_handler"](None, events())

            asyncio.run(stream_response())
            return SimpleNamespace(
                output="Partial reply",
                all_messages=lambda: [],
            )

        self.context.agent.run_sync = stream_run

        async with self.app.run_test() as pilot:
            self.app.query_one("#prompt", Input).value = "Show a streamed response."
            submit_press = asyncio.create_task(pilot.press("enter"))
            self.assertTrue(await asyncio.to_thread(started.wait, 1))
            try:
                preview = self.app.query_one("#streaming-response", Static)
                self.assertTrue(preview.display)
                self.assertIn("Partial", preview.content.markup)
                activity = self.app.query_one("#activity", Static)
                self.assertIn("Thinking… (", str(activity.content))
                self.assertNotIn("private reasoning", str(activity.content))
            finally:
                release.set()
            await submit_press
            await pilot.pause()

            conversation = self.app.query_one("#conversation", RichLog)
            self.assertIn("Partial reply", "\n".join(line.text for line in conversation.lines))
            self.assertEqual(call_settings[0]["max_tokens"], 2048)
            self.assertEqual(call_settings[0]["openai_reasoning_effort"], "low")

    async def test_chat_strips_thinking_parts_before_reusing_history(self) -> None:
        histories: list[object] = []
        settings: list[dict[str, object]] = []

        def history_run(prompt: str, **kwargs):
            del prompt
            histories.append(kwargs["message_history"])
            settings.append(kwargs["model_settings"])
            return SimpleNamespace(
                output="Visible answer",
                all_messages=lambda: [
                    ModelResponse(
                        parts=[
                            ThinkingPart(content="hidden internal content"),
                            TextPart(content="Visible answer"),
                        ]
                    )
                ],
            )

        self.context.agent.run_sync = history_run

        async with self.app.run_test() as pilot:
            await self._submit(pilot, "First question")
            await self._submit(pilot, "Follow-up")

        self.assertIsNone(histories[0])
        self.assertFalse(
            any(
                isinstance(part, ThinkingPart)
                for message in histories[1]
                for part in getattr(message, "parts", [])
            )
        )
        self.assertFalse(
            any(
                isinstance(part, ThinkingPart)
                for message in self.app.message_history
                for part in getattr(message, "parts", [])
            )
        )
        self.assertEqual(
            [call["openai_reasoning_effort"] for call in settings],
            ["low", "low"],
        )

    async def test_output_limit_fallback_shows_short_message(self) -> None:
        settings: list[dict[str, object]] = []

        def limited_run(prompt: str, **kwargs):
            del prompt
            settings.append(kwargs["model_settings"])
            raise OutputTokenLimitExceeded("provider details should not reach the log")

        self.context.agent.run_sync = limited_run

        async with self.app.run_test() as pilot:
            await self._submit(pilot, "A long question")
            lines = self.app.query_one("#conversation", RichLog).lines
            output = "\n".join(line.text for line in lines)
            self.assertIn("reached its response limit twice", output)
            self.assertNotIn("OutputTokenLimitExceeded", output)
            self.assertNotIn("provider details", output)

        self.assertEqual(
            [call["openai_reasoning_effort"] for call in settings],
            ["low", "none"],
        )

    async def test_ctrl_c_keeps_the_ui_responsive_until_worker_stops(self) -> None:
        started = Event()
        release = Event()
        fake_agent = self.context.agent
        original_run_sync = fake_agent.run_sync

        def delayed_run(prompt: str, **kwargs):
            started.set()
            release.wait(timeout=5)
            return original_run_sync(prompt, **kwargs)

        fake_agent.run_sync = delayed_run

        async with self.app.run_test() as pilot:
            self.app.query_one("#prompt", Input).value = "Please propose a sample change."
            submit_press = asyncio.create_task(pilot.press("enter"))
            self.assertTrue(await asyncio.to_thread(started.wait, 1))

            async def release_after_cancel() -> bool:
                for _ in range(200):
                    if self.app._cancel_requested:
                        self.assertTrue(self.app.query_one("#prompt", Input).disabled)
                        release.set()
                        return True
                    await asyncio.sleep(0.01)
                release.set()
                return False

            cancellation_seen = asyncio.create_task(release_after_cancel())
            cancel_press = asyncio.create_task(pilot.press("ctrl+c"))
            self.assertTrue(await cancellation_seen)
            release.set()
            await cancel_press
            await submit_press
            await pilot.pause(0.2)
            self.assertFalse(self.app.query_one("#prompt", Input).disabled)
            self.assertIsInstance(self.app.screen, DiffReviewScreen)

    async def test_unknown_command_is_reported_without_crashing(self) -> None:
        async with self.app.run_test() as pilot:
            await self._submit(pilot, "/plna")

            self.assertNotIsInstance(self.app.screen, DiffReviewScreen)
            conversation_lines = self.app.query_one("#conversation", RichLog).lines
            self.assertIn("Unknown command", "\n".join(line.text for line in conversation_lines))

