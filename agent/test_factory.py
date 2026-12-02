import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from agent.factory import (
    create_agent,
    create_verifier_agent,
    resolve_workspace_root,
)
from llm.call_settings import estimate_text_tokens
from skills.skill_manager import SkillManager
from tools.changes import ChangeStore
from tools.filesystem import MAX_READ_LINES


class WorkspaceRootTests(unittest.TestCase):
    def test_uses_configured_existing_workspace(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            with patch.dict(os.environ, {"RAKANYE_WORKSPACE": temp_dir}):
                self.assertEqual(resolve_workspace_root(), Path(temp_dir).resolve())

    def test_rejects_a_configured_workspace_that_does_not_exist(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            missing = Path(temp_dir) / "missing"
            with patch.dict(os.environ, {"RAKANYE_WORKSPACE": str(missing)}):
                with self.assertRaisesRegex(ValueError, "existing directory"):
                    resolve_workspace_root()

    def test_blank_setting_uses_the_agent_project_root(self) -> None:
        with patch.dict(os.environ, {"RAKANYE_WORKSPACE": ""}):
            self.assertEqual(
                resolve_workspace_root(),
                Path(__file__).resolve().parents[1],
            )

    def test_model_tools_are_unique_and_verifier_is_read_only(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            store = ChangeStore(root)
            skills = SkillManager(root / "skills")
            executor = create_agent(
                "qwen3.5:4b",
                "http://localhost:11434/v1",
                skills,
                store,
            )
            verifier = create_verifier_agent(
                "qwen3.5:4b",
                "http://localhost:11434/v1",
                store,
            )

        executor_tools = set(executor._function_toolset.tools)
        verifier_tools = set(verifier._function_toolset.tools)
        read_file_schema = executor._function_toolset.tools[
            "read_file"
        ].function_schema.json_schema
        self.assertFalse(
            {"list_files", "search_code", "propose_file_change"} & executor_tools
        )
        self.assertEqual(read_file_schema["required"], ["path"])
        self.assertEqual(read_file_schema["properties"]["start"]["default"], 1)
        self.assertEqual(
            read_file_schema["properties"]["end"]["default"],
            MAX_READ_LINES,
        )
        self.assertEqual(MAX_READ_LINES, 50)
        self.assertEqual(
            verifier_tools,
            {"read_file", "grep", "outline_file", "list_dir"},
        )
        self.assertFalse(
            {"edit_file", "create_file", "propose_file_change"} & verifier_tools
        )
        self.assertLess(
            estimate_text_tokens(" ".join(executor._system_prompts)),
            400,
        )


if __name__ == "__main__":
    unittest.main()
