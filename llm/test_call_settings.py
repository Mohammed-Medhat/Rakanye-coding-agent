import asyncio
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from typing import cast
from unittest.mock import patch

from pydantic_ai import Agent
from pydantic_ai.exceptions import OutputTokenLimitExceeded
from pydantic_ai.messages import (
    ModelRequest,
    ModelResponse,
    PartDeltaEvent,
    TextPart,
    ThinkingPart,
    ThinkingPartDelta,
)

from agent.tracing import task_trace
from llm.call_settings import (
    CALL_SETTINGS,
    ModelOutputLimitError,
    run_agent_sync,
    strip_thinking_parts,
)


class CallSettingsTests(unittest.TestCase):
    def test_each_call_type_has_bounded_settings(self) -> None:
        self.assertEqual(
            set(CALL_SETTINGS),
            {"planner", "executor", "verifier", "chat"},
        )
        self.assertTrue(all(settings.max_tokens > 0 for settings in CALL_SETTINGS.values()))
        self.assertEqual(CALL_SETTINGS["executor"].thinking, "off")
        self.assertEqual(CALL_SETTINGS["verifier"].thinking, "off")

    def test_thinking_parts_are_removed_from_history_without_mutation(self) -> None:
        response = ModelResponse(
            parts=[
                ThinkingPart(content="private reasoning"),
                TextPart(content="visible answer"),
            ]
        )
        history = [ModelRequest(parts=[]), response]

        cleaned = strip_thinking_parts(history)

        self.assertIsNot(cleaned, history)
        self.assertEqual(len(response.parts), 2)
        self.assertEqual(len(cleaned[1].parts), 1)
        self.assertIsInstance(cleaned[1].parts[0], TextPart)

    def test_output_limit_retries_once_with_thinking_off(self) -> None:
        class LimitedAgent:
            def __init__(self) -> None:
                self.settings: list[dict[str, object]] = []

            def run_sync(self, prompt: str, **kwargs):
                del prompt
                settings = kwargs["model_settings"]
                self.settings.append(settings)
                if len(self.settings) == 1:
                    raise OutputTokenLimitExceeded("limit")
                return SimpleNamespace(output="short answer")

        agent = LimitedAgent()
        result = run_agent_sync(cast(Agent[object, str], agent), "chat", "Question")

        self.assertEqual(result.output, "short answer")
        self.assertEqual(
            [settings["openai_reasoning_effort"] for settings in agent.settings],
            ["low", "none"],
        )

    def test_second_output_limit_returns_short_error(self) -> None:
        class AlwaysLimitedAgent:
            def run_sync(self, prompt: str, **kwargs):
                del prompt, kwargs
                raise OutputTokenLimitExceeded("raw provider details")

        with self.assertRaisesRegex(
            ModelOutputLimitError,
            "reached its response limit twice",
        ):
            run_agent_sync(
                cast(Agent[object, str], AlwaysLimitedAgent()),
                "chat",
                "Question",
            )

    def test_thinking_cap_cancels_and_retries_with_thinking_off(self) -> None:
        class ThinkingAgent:
            def __init__(self) -> None:
                self.settings: list[dict[str, object]] = []

            def run_sync(self, prompt: str, **kwargs):
                del prompt
                settings = kwargs["model_settings"]
                self.settings.append(settings)
                if settings["openai_reasoning_effort"] != "none":
                    async def events():
                        yield PartDeltaEvent(
                            index=0,
                            delta=ThinkingPartDelta(content_delta="x" * 100),
                        )

                    asyncio.run(kwargs["event_stream_handler"](None, events()))
                return SimpleNamespace(output="fallback answer")

        agent = ThinkingAgent()
        result = run_agent_sync(
            cast(Agent[object, str], agent),
            "chat",
            "Question",
            thinking_token_cap=2,
        )

        self.assertEqual(result.output, "fallback answer")
        self.assertEqual(
            [settings["openai_reasoning_effort"] for settings in agent.settings],
            ["low", "none"],
        )

    def test_trace_records_streamed_thinking_token_estimate(self) -> None:
        class ThinkingAgent:
            def run_sync(self, prompt: str, **kwargs):
                del prompt

                async def events():
                    yield PartDeltaEvent(
                        index=0,
                        delta=ThinkingPartDelta(content_delta="12345678"),
                    )

                asyncio.run(kwargs["event_stream_handler"](None, events()))
                return SimpleNamespace(output="Done")

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            with task_trace("thinking", root):
                run_agent_sync(
                    cast(Agent[object, str], ThinkingAgent()),
                    "chat",
                    "Check thinking token tracing.",
                )
            events = [
                json.loads(line)
                for line in (
                    root / ".agent" / "traces" / "thinking.jsonl"
                ).read_text(encoding="utf-8").splitlines()
            ]

        model_call = next(event for event in events if event["event"] == "model_call")
        self.assertEqual(model_call["thinking_tokens"], 2)

    def test_context_guard_clamps_output_tokens_to_remaining_context(self) -> None:
        class CaptureAgent:
            settings: dict[str, object] | None = None

            def run_sync(self, prompt: str, **kwargs):
                del prompt
                self.settings = kwargs["model_settings"]
                return SimpleNamespace(output="ok")

        agent = CaptureAgent()
        with patch("llm.call_settings.OLLAMA_NUM_CTX", 5000):
            run_agent_sync(
                cast(Agent[object, str], agent),
                "executor",
                "x" * 4000,
            )

        assert agent.settings is not None
        self.assertEqual(agent.settings["max_tokens"], 3408)

    def test_context_report_counts_no_tools_for_planner(self) -> None:
        class PlannerAgent:
            _system_prompts = ["Planner instructions."]
            _function_toolset = SimpleNamespace(tools={})

            def run_sync(self, prompt: str, **kwargs):
                del prompt, kwargs
                return SimpleNamespace(output="ok")

        with self.assertLogs("llm.call_settings", level="DEBUG") as captured:
            run_agent_sync(
                cast(Agent[object, str], PlannerAgent()),
                "planner",
                "Benchmark request",
            )

        self.assertIn("'tools': 0", captured.output[0])

    def test_exhausted_tool_retries_are_recorded_in_task_trace(self) -> None:
        class InvalidToolAgent:
            def run_sync(self, prompt: str, **kwargs):
                del prompt, kwargs
                raise RuntimeError(
                    "Tool 'read_file' exceeded max retries count of 1."
                )

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            with task_trace("tool-error", root):
                with self.assertRaisesRegex(RuntimeError, "read_file"):
                    run_agent_sync(
                        cast(Agent[object, str], InvalidToolAgent()),
                        "executor",
                        "Read a file.",
                    )

            events = [
                json.loads(line)
                for line in (
                    root / ".agent" / "traces" / "tool-error.jsonl"
                ).read_text(encoding="utf-8").splitlines()
            ]

        tool_error = next(event for event in events if event["event"] == "tool_call")
        self.assertEqual(tool_error["name"], "read_file")
        self.assertFalse(tool_error["ok"])
        self.assertGreaterEqual(tool_error["seconds"], 0)

    def test_context_guard_trims_history_before_rejecting_prompt(self) -> None:
        class CaptureAgent:
            called = False

            def run_sync(self, prompt: str, **kwargs):
                del prompt, kwargs
                self.called = True
                return SimpleNamespace(output="ok")

        agent = CaptureAgent()
        history = [
            ModelResponse(parts=[TextPart(content="prior " * 4000)])
        ]
        with patch("llm.call_settings.OLLAMA_NUM_CTX", 4000):
            result = run_agent_sync(
                cast(Agent[object, str], agent),
                "executor",
                "current " * 200,
                message_history=history,
            )

        self.assertEqual(result.output, "ok")
        self.assertTrue(agent.called)

    def test_context_guard_fails_before_call_when_prompt_is_too_large(self) -> None:
        class CaptureAgent:
            called = False

            def run_sync(self, prompt: str, **kwargs):
                del prompt, kwargs
                self.called = True
                return SimpleNamespace(output="unexpected")

        agent = CaptureAgent()
        with patch("llm.call_settings.OLLAMA_NUM_CTX", 2000):
            with self.assertRaisesRegex(ModelOutputLimitError, "prompt is too large"):
                run_agent_sync(
                    cast(Agent[object, str], agent),
                    "executor",
                    "x" * 7000,
                )
        self.assertFalse(agent.called)


if __name__ == "__main__":
    unittest.main()
