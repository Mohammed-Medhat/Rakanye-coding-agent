from __future__ import annotations

import math
import logging
import os
import re
import time
from collections.abc import Callable
from dataclasses import dataclass, replace
from typing import Literal, TypeVar

from pydantic_ai import Agent, AgentRunResult
from pydantic_ai.exceptions import OutputTokenLimitExceeded
from pydantic_ai.messages import (
    ModelRequest,
    ModelResponse,
    PartDeltaEvent,
    ThinkingPart,
    ThinkingPartDelta,
)
from reliability_config import OLLAMA_NUM_CTX
from agent.tracing import append_current_trace

ThinkingLevel = Literal["off", "low", "on"]
CallType = Literal["planner", "executor", "verifier", "chat"]
OutputT = TypeVar("OutputT")

_executor_thinking = os.getenv("RAKANYE_EXECUTOR_THINKING", "off")
if _executor_thinking not in {"off", "low", "on"}:
    raise ValueError("RAKANYE_EXECUTOR_THINKING must be off, low, or on.")


@dataclass(frozen=True)
class CallSettings:
    max_tokens: int
    thinking: ThinkingLevel
    thinking_token_cap: int

    def model_settings(self) -> dict[str, int | str]:
        effort = {"off": "none", "low": "low", "on": "high"}[self.thinking]
        return {
            "max_tokens": self.max_tokens,
            "openai_reasoning_effort": effort,
        }


CALL_SETTINGS: dict[CallType, CallSettings] = {
    "planner": CallSettings(max_tokens=2048, thinking="low", thinking_token_cap=1024),
    "executor": CallSettings(
        max_tokens=4096,
        thinking=_executor_thinking,
        thinking_token_cap=0,
    ),
    "verifier": CallSettings(max_tokens=512, thinking="off", thinking_token_cap=0),
    "chat": CallSettings(max_tokens=2048, thinking="low", thinking_token_cap=768),
}

EXECUTOR_ESCALATION_SETTINGS = CallSettings(
    max_tokens=8192,
    thinking="on",
    thinking_token_cap=3072,
)

# Ollama does not return separate reasoning-token usage, so stream caps use an estimate.
_TOKEN_APPROXIMATION_BYTES = 4
_LOGGER = logging.getLogger(__name__)


class ThinkingTokenLimitExceeded(RuntimeError):
    pass


class ModelOutputLimitError(RuntimeError):
    pass


def estimate_text_tokens(text: str) -> int:
    if not text:
        return 0
    return max(1, math.ceil(len(text.encode("utf-8")) / _TOKEN_APPROXIMATION_BYTES))


def strip_thinking_parts(messages: object) -> object:
    if not isinstance(messages, (list, tuple)):
        return messages
    cleaned = []
    for message in messages:
        if isinstance(message, (ModelRequest, ModelResponse)):
            parts = [part for part in message.parts if not isinstance(part, ThinkingPart)]
            if len(parts) != len(message.parts):
                message = replace(message, parts=parts)
        cleaned.append(message)
    return cleaned


def _message_sections(messages: object) -> tuple[str, str]:
    if not isinstance(messages, (list, tuple)):
        return "", ""
    history_parts: list[str] = []
    tool_results: list[str] = []
    for message in messages:
        for part in getattr(message, "parts", []):
            part_type = type(part).__name__
            value = " ".join(
                str(getattr(part, attribute, "") or "")
                for attribute in ("content", "args", "result", "tool_name")
            )
            if part_type == "ThinkingPart":
                value = ""
            if part_type == "ToolReturnPart":
                tool_results.append(value)
            elif value:
                history_parts.append(value)
    return "\n".join(history_parts), "\n".join(tool_results)


def _system_and_tool_text(agent: object) -> tuple[str, str]:
    system_prompts = getattr(agent, "_system_prompts", [])
    if isinstance(system_prompts, (list, tuple)):
        system = "\n".join(str(item) for item in system_prompts)
    else:
        system = str(system_prompts or "")
    toolset = getattr(agent, "_function_toolset", None)
    tools = getattr(toolset, "tools", {})
    tool_text = "\n".join(
        " ".join(
            str(getattr(tool, attribute, "") or "")
            for attribute in ("name", "description", "parameters_json_schema")
        )
        for tool in getattr(tools, "values", lambda: [])()
    )
    if not system:
        system = (
            "Coding assistant. Complete the requested task, inspect relevant code, "
            "propose focused edits, and report only tool-confirmed outcomes."
        )
    if not tool_text and toolset is None:
        tool_text = "\n".join(
            (
                "read_file path start end symbol",
                "grep pattern path",
                "outline_file path",
                "list_dir path depth",
                "edit_file path old new",
                "create_file path content",
                "find_files pattern",
                "git_status",
                "run_tests command",
            )
        )
    elif not tool_text:
        tool_text = ""
    return system, tool_text


def _context_report(
    agent: object,
    prompt: str,
    history: object,
    instructions: object,
) -> dict[str, int]:
    system, tools = _system_and_tool_text(agent)
    history_text, tool_results = _message_sections(history)
    if instructions:
        system = f"{system}\n{instructions}"
    return {
        "system": estimate_text_tokens(system),
        "tools": estimate_text_tokens(tools),
        "history": estimate_text_tokens(history_text),
        "task": estimate_text_tokens(prompt),
        "tool results": estimate_text_tokens(tool_results),
    }


def _report_total(sections: dict[str, int]) -> int:
    return sum(sections.values())


def run_agent_sync(
    agent: Agent[object, OutputT],
    call_type: CallType,
    prompt: str,
    *,
    thinking: ThinkingLevel | None = None,
    max_tokens: int | None = None,
    thinking_token_cap: int | None = None,
    on_thinking_tokens: Callable[[int], None] | None = None,
    **kwargs: object,
) -> AgentRunResult[OutputT]:
    base = CALL_SETTINGS[call_type]
    settings = replace(
        base,
        thinking=thinking or base.thinking,
        max_tokens=max_tokens or base.max_tokens,
        thinking_token_cap=(
            base.thinking_token_cap
            if thinking_token_cap is None
            else thinking_token_cap
        ),
    )
    if "message_history" in kwargs:
        original_history = kwargs["message_history"]
        before = _context_report(
            agent,
            prompt,
            original_history,
            kwargs.get("instructions"),
        )
        kwargs["message_history"] = strip_thinking_parts(original_history)
    else:
        before = _context_report(
            agent,
            prompt,
            None,
            kwargs.get("instructions"),
        )

    history = kwargs.get("message_history")
    after = _context_report(
        agent,
        prompt,
        history,
        kwargs.get("instructions"),
    )
    total = _report_total(after)
    available = OLLAMA_NUM_CTX - total - 512
    while available < 1024 and isinstance(history, list) and history:
        history = history[1:]
        kwargs["message_history"] = history
        after = _context_report(
            agent,
            prompt,
            history,
            kwargs.get("instructions"),
        )
        total = _report_total(after)
        available = OLLAMA_NUM_CTX - total - 512
    _LOGGER.debug(
        "context tokens before=%s after=%s",
        {**before, "total": _report_total(before)},
        {**after, "total": total},
    )
    if available < 1024:
        raise ModelOutputLimitError(
            "The prompt is too large for the context window; shorten it or clear history."
        )
    settings = replace(settings, max_tokens=min(settings.max_tokens, available))

    original_handler = kwargs.pop("event_stream_handler", None)
    def invoke(call_settings: CallSettings):
        thinking_counts = [0]
        invoke_kwargs = dict(kwargs)
        invoke_kwargs["model_settings"] = call_settings.model_settings()
        if call_settings.thinking_token_cap or original_handler is not None:
            async def invocation_stream_handler(context, events) -> None:
                thinking_text = ""

                async def monitored_events():
                    nonlocal thinking_text
                    async for event in events:
                        delta = getattr(event, "delta", None)
                        if isinstance(event, PartDeltaEvent) and isinstance(
                            delta, ThinkingPartDelta
                        ):
                            thinking_text += delta.content_delta or ""
                            count = estimate_text_tokens(thinking_text)
                            thinking_counts[0] = count
                            if on_thinking_tokens is not None:
                                on_thinking_tokens(count)
                            if (
                                call_settings.thinking_token_cap
                                and count > call_settings.thinking_token_cap
                            ):
                                raise ThinkingTokenLimitExceeded(
                                    "Thinking-token budget exceeded."
                                )
                        yield event

                monitored = monitored_events()
                if original_handler is not None:
                    await original_handler(context, monitored)
                else:
                    async for _ in monitored:
                        pass

            invoke_kwargs["event_stream_handler"] = invocation_stream_handler
        started = time.perf_counter()
        try:
            result = agent.run_sync(prompt, **invoke_kwargs)
        except Exception as error:
            tool_failure = re.search(
                r"Tool '([^']+)' exceeded max retries count",
                str(error),
            )
            if tool_failure:
                append_current_trace(
                    {
                        "event": "tool_call",
                        "name": tool_failure.group(1),
                        "ok": False,
                        "error": str(error)[:300],
                        "seconds": round(time.perf_counter() - started, 3),
                    }
                )
            append_current_trace(
                {
                    "event": "model_call",
                    "call_type": call_type,
                    "thinking": call_settings.thinking,
                    "prompt_tokens": total,
                    "completion_tokens": 0,
                    "thinking_tokens": thinking_counts[0],
                    "seconds": round(time.perf_counter() - started, 3),
                    "error": f"{type(error).__name__}: {error}",
                }
            )
            raise
        completion = str(getattr(result, "output", ""))
        append_current_trace(
            {
                "event": "model_call",
                "call_type": call_type,
                "thinking": call_settings.thinking,
                "prompt_tokens": total,
                "completion_tokens": estimate_text_tokens(completion),
                "thinking_tokens": thinking_counts[0],
                "seconds": round(time.perf_counter() - started, 3),
            }
        )
        return result

    try:
        return invoke(settings)
    except (ThinkingTokenLimitExceeded, OutputTokenLimitExceeded):
        if settings.thinking == "off":
            raise ModelOutputLimitError(
                "The model reached its response limit. Try a shorter prompt."
            ) from None
        fallback = replace(settings, thinking="off", thinking_token_cap=0)
        try:
            return invoke(fallback)
        except OutputTokenLimitExceeded:
            raise ModelOutputLimitError(
                "The model reached its response limit twice. Try a shorter prompt."
            ) from None
