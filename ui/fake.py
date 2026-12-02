from __future__ import annotations

import asyncio
import re
import subprocess
from pathlib import Path
from types import SimpleNamespace
from typing import cast

from pydantic_ai import Agent
from pydantic_ai.messages import FinalResultEvent, PartDeltaEvent, TextPartDelta

from main import AppContext, build_app_context
from planning.task_executor import AcceptanceCheck, VerificationReport
from skills.skill_manager import SkillManager
from tools.changes import ChangeStore


class FakeAgent:
    def __init__(self, store: ChangeStore) -> None:
        self.store = store

    def run_sync(
        self,
        prompt: str,
        *,
        output_type: type[object] | None = None,
        model_settings: dict[str, object] | None = None,
        message_history: object = None,
        instructions: str | None = None,
        event_stream_handler=None,
    ) -> SimpleNamespace:
        del model_settings, message_history, instructions
        if output_type is VerificationReport:
            criteria = prompt.partition("Acceptance criteria:\n")[2]
            numbers = re.findall(r"(?m)^\s*(\d+)\.\s+", criteria)
            return SimpleNamespace(
                output=VerificationReport(
                    checks=[
                        AcceptanceCheck(
                            criterion_number=int(number),
                            passed=True,
                            evidence="Verified by the fake test agent.",
                        )
                        for number in numbers
                    ],
                    summary="Fake verification passed.",
                )
            )

        self.store.propose(
            "sample.py",
            "VALUE = 2\n",
            "Fake agent proposal for exercising UI review.",
        )
        response = f"Fake response to: {prompt}"
        if event_stream_handler is not None:
            async def stream_response() -> None:
                async def events():
                    yield FinalResultEvent(tool_name=None, tool_call_id=None)
                    for start in range(0, len(response), 12):
                        yield PartDeltaEvent(
                            index=0,
                            delta=TextPartDelta(
                                content_delta=response[start : start + 12]
                            ),
                        )

                await event_stream_handler(None, events())

            asyncio.run(stream_response())
        return SimpleNamespace(output=response, all_messages=lambda: [])


def build_fake_context(workspace_root: Path) -> AppContext:
    workspace_root.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "--quiet"], cwd=workspace_root, check=True)
    sample = workspace_root / "sample.py"
    if not sample.exists():
        sample.write_text("VALUE = 1\n", encoding="utf-8")

    def fake_agent_factory(
        model_name: str,
        base_url: str,
        skills: SkillManager,
        store: ChangeStore,
    ) -> Agent:
        del model_name, base_url, skills
        return cast(Agent, FakeAgent(store))

    return build_app_context(
        workspace_root=workspace_root,
        agent_factory=fake_agent_factory,
        interactive_init=False,
        report_recovery=False,
    )
