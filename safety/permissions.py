from pathlib import Path


class WorkspacePermissions:
    SECRET_FILE_NAMES = {
        ".netrc",
        ".npmrc",
        ".pypirc",
        "credentials",
        "credentials.json",
        "id_dsa",
        "id_ecdsa",
        "id_ed25519",
        "id_rsa",
        "secrets",
        "secrets.json",
    }
    SECRET_SUFFIXES = {".jks", ".key", ".keystore", ".p12", ".pem", ".pfx", ".secret"}

    def __init__(self, workspace_root: Path) -> None:
        self.workspace_root = workspace_root.resolve()

    def resolve(self, path: str) -> Path:
        normalized = path.replace("\\", "/")
        return (self.workspace_root / normalized).resolve()

    def contains(self, path: Path) -> bool:
        try:
            path.resolve().relative_to(self.workspace_root)
            return True
        except (OSError, RuntimeError, ValueError):
            return False

    BLOCKED_PARTS = {".git", ".env", ".ssh"}

    def is_blocked(self, path: Path) -> bool:
        try:
            relative = path.resolve().relative_to(self.workspace_root)
        except (OSError, RuntimeError, ValueError):
            return True
        return bool(self.BLOCKED_PARTS & {part.casefold() for part in relative.parts})

    def is_secret(self, path: Path) -> bool:
        try:
            relative = path.resolve().relative_to(self.workspace_root)
        except (OSError, RuntimeError, ValueError):
            return True
        return any(
            name.startswith(".env")
            or name in self.SECRET_FILE_NAMES
            or Path(name).suffix in self.SECRET_SUFFIXES
            for name in (part.casefold() for part in relative.parts)
        )
