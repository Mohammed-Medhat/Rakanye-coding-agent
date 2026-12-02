import json
import subprocess
from collections import Counter
from pathlib import Path

from repository.scanner import list_repository_files


def tracked_files(root: Path) -> list[str]:
    """Return tracked and non-ignored untracked repository files."""
    return list_repository_files(root)


def find_instruction_files(root: Path) -> list[str]:
    return [f for f in tracked_files(root) if Path(f).name in {"AGENTS.md", "CLAUDE.md"}]


def load_instruction_context(root: Path, max_chars: int = 6000) -> str:
    """Existing AGENTS.md / CLAUDE.md content, for injecting into a system prompt."""
    parts, budget = [], max_chars
    for rel in sorted(find_instruction_files(root), key=lambda f: (Path(f).name != "AGENTS.md", f)):
        if budget <= 0:
            break
        text = (root / rel).read_text(encoding="utf-8", errors="replace")[:budget]
        budget -= len(text)
        parts.append(f"### {rel}\n{text}")
    return "\n\n".join(parts)


def _commands(root: Path) -> list[str]:
    cmds = []
    pkg = root / "package.json"
    if pkg.exists():
        try:
            scripts = json.loads(pkg.read_text(encoding="utf-8")).get("scripts", {})
            cmds += [f"`npm run {k}` — {v}" for k, v in scripts.items()
                     if k in {"dev", "start", "build", "test", "lint"}]
        except json.JSONDecodeError:
            pass
    py_text = "".join(
        (root / f).read_text(encoding="utf-8", errors="replace")
        for f in ("pyproject.toml", "requirements.txt") if (root / f).exists()
    )
    if py_text or list(root.rglob("test_*.py"))[:1]:
        cmds.append("`pytest`" if "pytest" in py_text else "`python -m unittest discover`")
    if (root / "Makefile").exists():
        cmds.append("`make` — see Makefile targets")
    if (root / "Cargo.toml").exists():
        cmds += ["`cargo build`", "`cargo test`"]
    if (root / "go.mod").exists():
        cmds += ["`go build ./...`", "`go test ./...`"]
    return cmds


def build_agents_md(root: Path) -> str:
    files = tracked_files(root)
    exts = Counter(Path(f).suffix for f in files if Path(f).suffix)
    top = Counter(f.split("/")[0] if "/" in f else "(root)" for f in files)
    log = subprocess.run(
        ["git", "log", "--max-count=5", "--pretty=format:- %s"],
        cwd=root, capture_output=True, text=True, check=False,
    ).stdout.strip()

    out = [f"# AGENTS.md — {root.name}", ""]
    out += ["## Structure"]
    out += [f"- `{d}/` — {n} files" if d != "(root)" else f"- repo root — {n} files"
            for d, n in sorted(top.items())]
    out += ["", "## Languages"]
    out += [f"- `{e}`: {n} files" for e, n in exts.most_common(6)]
    cmds = _commands(root)
    out += ["", "## Commands"] + ([f"- {c}" for c in cmds] or ["- No build/test commands detected."])
    out += ["", "## Conventions",
            "- Make minimal, focused changes; match existing style.",
            "- Run the tests above before finishing a change.",
            "- Never claim an operation succeeded unless a tool confirmed it."]

    for rel in find_instruction_files(root):
        if Path(rel).name == "CLAUDE.md":
            body = (root / rel).read_text(encoding="utf-8", errors="replace").strip()
            out += ["", f"## Imported from {rel}", body]
    if log:
        out += ["", "## Recent history", log]
    return "\n".join(out) + "\n"


def generate_agents_md(root: Path, overwrite: bool = False) -> str:
    target = root / "AGENTS.md"
    if target.exists() and not overwrite:
        return "AGENTS.md already exists. Read it, or call again with overwrite=True."
    target.write_text(build_agents_md(root), encoding="utf-8")
    return "Wrote AGENTS.md"