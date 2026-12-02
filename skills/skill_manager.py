import re
from dataclasses import dataclass
from pathlib import Path

STOP = {"the", "a", "an", "to", "of", "in", "and", "or", "for", "my", "this", "that",
        "is", "it", "on", "with", "use", "when", "existing", "please", "me", "i"}


@dataclass
class Skill:
    name: str
    description: str
    path: Path


def _words(text: str) -> set[str]:
    out = set()
    for w in re.findall(r"[a-z0-9]+", text.lower()):
        if w in STOP:
            continue
        for suffix in ("ing", "ed", "s"):
            if w.endswith(suffix) and len(w) > len(suffix) + 2:
                w = w[: -len(suffix)]
                break
        out.add(w)
    return out


def _parse(text: str) -> tuple[dict[str, str], str]:
    m = re.match(r"^---\r?\n(.*?)\r?\n---\r?\n?(.*)", text, re.S)
    if not m:
        return {}, text
    meta = {}
    for line in m.group(1).splitlines():
        key, _, value = line.partition(":")
        if value.strip():
            meta[key.strip()] = value.strip()
    return meta, m.group(2)


class SkillManager:
    def __init__(self, *roots: Path) -> None:
        self.skills: dict[str, Skill] = {}
        for root in roots:
            self.discover(root)

    def discover(self, root: Path) -> None:
        """Read only frontmatter (name + description). Bodies load on demand."""
        for path in sorted(root.glob("*/SKILL.md")):
            try:
                meta, _ = _parse(path.read_text(encoding="utf-8"))
            except OSError:
                continue
            name, desc = meta.get("name"), meta.get("description")
            if name and desc:  # malformed skills are skipped, never crash
                self.skills[name] = Skill(name, desc, path)

    def select(self, task: str, limit: int = 2, min_score: int = 1) -> list[Skill]:
        task_words = _words(task)
        scored = []
        for skill in self.skills.values():
            score = len(task_words & _words(skill.description)) \
                  + 2 * len(task_words & _words(skill.name))
            if score >= min_score:
                scored.append((score, skill))
        scored.sort(key=lambda x: -x[0])
        return [s for _, s in scored[:limit]]

    def load(self, name: str, max_chars: int = 4000) -> str:
        skill = self.skills.get(name)
        if skill is None:
            return f"Unknown skill '{name}'. Available: {', '.join(self.skills) or 'none'}"
        _, body = _parse(skill.path.read_text(encoding="utf-8"))
        return body.strip()[:max_chars]

    def block_for(self, task: str) -> str:
        """Text to inject for this task: only the selected skills' instructions."""
        picked = self.select(task)
        return "\n\n".join(f"## Skill: {s.name}\n{self.load(s.name)}" for s in picked)