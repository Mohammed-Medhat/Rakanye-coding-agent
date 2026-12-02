from __future__ import annotations

import argparse
from pathlib import Path
import tempfile

from llm.factory import LLMFactory
from main import build_app_context
from ui.app import CodingAgentApp
from ui.fake import build_fake_context


def main() -> None:
    parser = argparse.ArgumentParser(description="Rakanye coding agent terminal UI.")
    parser.add_argument(
        "--fake",
        action="store_true",
        help="Use a fake agent and a temporary Git workspace.",
    )
    args = parser.parse_args()
    model_name = LLMFactory.from_env().model_for("chat")
    if args.fake:
        with tempfile.TemporaryDirectory(prefix="rakanye-ui-fake-") as directory:
            context = build_fake_context(Path(directory))
            CodingAgentApp(context, model_name="FakeAgent", fake=True).run()
        return

    context = build_app_context(interactive_init=False, report_recovery=False)
    CodingAgentApp(context, model_name=model_name).run()


if __name__ == "__main__":
    main()
