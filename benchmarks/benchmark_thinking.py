import argparse
import os
import re
import sys
import time
from pathlib import Path

os.environ.setdefault("PYDANTIC_AI_NO_BANNER", "1")

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))

from pydantic_ai import Agent

from llm.call_settings import (
    CALL_SETTINGS,
    ModelOutputLimitError,
    ThinkingLevel,
    run_agent_sync,
)
from llm.factory import LLMFactory
from llm.ollama_provider import create_ollama_model

CASES = (
    (
        "Read this Python expression and report its value:\n"
        "sum(value for value in [1, 2, 3, 4, 6] if value % 2 == 0)\n"
        "Return only RESULT=<number>.",
        "RESULT=12",
    ),
    (
        "Trace this call and return only the resulting string:\n"
        "def label(value, prefix='item'):\n"
        "    return f'{prefix}:{value}'.upper()\n"
        "label('cat')\n"
        "Return only RESULT=<string>.",
        "RESULT=ITEM:CAT",
    ),
    (
        "Evaluate this Python expression and report the list in order:\n"
        "[value for value in [1, 3, 5, 2] if value >= 3]\n"
        "Return only RESULT=<comma-separated numbers>.",
        "RESULT=3,5",
    ),
)


def _run_level(agent: Agent, level: ThinkingLevel) -> tuple[int, float]:
    passed = 0
    started = time.perf_counter()
    cap = CALL_SETTINGS["chat"].thinking_token_cap if level != "off" else 0
    for prompt, expected in CASES:
        try:
            result = run_agent_sync(
                agent,
                "chat",
                prompt,
                thinking=level,
                max_tokens=768,
                thinking_token_cap=cap,
            )
        except ModelOutputLimitError:
            continue
        answer = re.sub(r"\s+", "", str(result.output)).upper()
        if expected in answer:
            passed += 1
    return passed, time.perf_counter() - started


def main() -> int:
    model_config = LLMFactory.from_env().config
    parser = argparse.ArgumentParser(
        description="Compare Qwen coding-answer pass rate and time by thinking level."
    )
    parser.add_argument(
        "--thinking",
        choices=("off", "low", "on", "all"),
        default="all",
        help="Thinking level to benchmark (default: all three).",
    )
    parser.add_argument(
        "--model",
        default=model_config.model_for("chat"),
    )
    parser.add_argument(
        "--base-url",
        default=model_config.base_url,
    )
    args = parser.parse_args()

    levels: tuple[ThinkingLevel, ...]
    if args.thinking == "all":
        levels = ("off", "low", "on")
    else:
        levels = (args.thinking,)

    agent = Agent(
        create_ollama_model(args.model, args.base_url),
        system_prompt=(
            "Answer the coding question accurately and follow its requested output "
            "format. Do not include hidden reasoning in the answer."
        ),
    )
    for level in levels:
        passed, elapsed = _run_level(agent, level)
        percentage = passed / len(CASES) * 100
        print(
            f"thinking={level}: pass_rate={passed}/{len(CASES)} "
            f"({percentage:.0f}%), time={elapsed:.2f}s"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
