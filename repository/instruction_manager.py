from pathlib import Path

INSTRUCTION_FILES = ("README.md", "AGENTS.md", ".github/copilot-instructions.md")


def load_repository_instructions(workspace_root: Path) -> str:
    sections = []
    for relative_path in INSTRUCTION_FILES:
        path = workspace_root / relative_path
        if not path.is_file():
            continue
        try:
            content = path.read_text(encoding="utf-8").strip()
        except (OSError, UnicodeDecodeError):
            continue
        if content:
            sections.append(f"{relative_path}:\n{content}")
    return "\n\n".join(sections)
