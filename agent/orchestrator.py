from collections.abc import Callable

from pydantic_ai import Agent
from pydantic_ai.exceptions import AgentRunError, UserError

from llm.call_settings import (
    ModelOutputLimitError,
    run_agent_sync,
    strip_thinking_parts,
)
from skills.skill_manager import SkillManager
from tools.agents_md import load_instruction_context
from tools.changes import ChangeStore
from planning.complexity_analyzer import ComplexityAnalyzer

CommandHandler = Callable[[Agent, str], str]


class AgentOrchestrator:
    """Own the chat loop, slash commands, skills, and conversation history."""

    def __init__(
        self,
        agent: Agent,
        model_name: str,
        workspace_root,
        commands: dict[str, CommandHandler] | None = None,
        skills: SkillManager | None = None,
        store: ChangeStore | None = None,
        complexity_analyzer: ComplexityAnalyzer | None = None,
    ) -> None:
        self.agent = agent
        self.model_name = model_name
        self.workspace_root = workspace_root
        self.commands = commands or {}
        self.skills = skills
        self.store = store
        self.complexity_analyzer = complexity_analyzer
        self.message_history = None
        self.suggested_plan_request: str | None = None

    def _run_command(self, prompt: str) -> None:
        name, _, args = prompt.partition(" ")
        handler = self.commands.get(name.lower())
        if handler is None:
            known = ", ".join(sorted(self.commands)) or "none"
            print(f"Unknown command: {name} (available: {known})\n")
            return
        try:
            print(f"{handler(self.agent, args.strip())}\n")
        except ModelOutputLimitError as error:
            print(f"{error}\n")
        except (
            AgentRunError,
            UserError,
            ConnectionError,
            TimeoutError,
            OSError,
            ValueError,
            RuntimeError,
        ) as error:
            print(f"Command error: {error}\n")

    def _build_instructions(self, prompt: str) -> str | None:
        parts = []
        rules = load_instruction_context(self.workspace_root)  # re-read every turn
        if rules:
            parts.append(f"Project instructions (follow these):\n{rules}")
        if self.skills:
            picked = self.skills.select(prompt)
            if picked:
                print(f"[skills: {', '.join(s.name for s in picked)}]")
                parts.append("\n\n".join(
                    f"## Skill: {s.name}\n{self.skills.load(s.name)}" for s in picked
                ))
        return "\n\n".join(parts) or None

    def run(self) -> None:
        print(f"Local agent ready (model: {self.model_name})")
        print("Type 'exit' or 'quit' to stop.")
        if self.commands:
            print(f"Commands: {', '.join(sorted(self.commands))}")
        print()

        while True:
            try:
                prompt = input("You: ").strip()
            except (EOFError, KeyboardInterrupt):
                print("\nGoodbye!")
                break

            if not prompt:
                continue
            if prompt.casefold() == "yes" and self.suggested_plan_request:
                prompt = f"/plan {self.suggested_plan_request}"
                self.suggested_plan_request = None
            if prompt.lower() in {"exit", "quit"}:
                print("Goodbye!")
                break
            if prompt.startswith("/"):
                self._run_command(prompt)
                continue

            if (
                self.complexity_analyzer is not None
                and self.complexity_analyzer.analyze(prompt).decision == "decompose"
            ):
                self.suggested_plan_request = prompt
                print(
                    f"Agent: This request is best handled as a plan: /plan {prompt}. "
                    "Reply 'yes' to start it.\n"
                )
                continue

            try:
                result = run_agent_sync(
                    self.agent,
                    "chat",
                    prompt,
                    message_history=self.message_history,
                    instructions=self._build_instructions(prompt),
                )
                self.message_history = strip_thinking_parts(result.all_messages())
                print(f"Agent: {result.output}\n")
                if self.store and self.store.pending:
                    print(self.store.review() + "\n")
            except ModelOutputLimitError as error:
                print(f"Agent: {error}\n")
            except (AgentRunError, UserError, ConnectionError, TimeoutError) as error:
                print(f"Agent error: {error}\n")