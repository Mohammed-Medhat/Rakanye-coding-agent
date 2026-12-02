from contextlib import contextmanager
from pathlib import Path
import sqlite3
from collections.abc import Generator

from planning.task_planner import Task, TaskStatus


class TaskRepository:
    """Persist task records and status history in a local SQLite database."""

    def __init__(self, database_path: Path) -> None:
        self.database_path = database_path.resolve()
        self.database_path.parent.mkdir(parents=True, exist_ok=True)
        with self._connection() as connection:
            connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS tasks (
                    task_id TEXT PRIMARY KEY,
                    task_json TEXT NOT NULL,
                    status TEXT NOT NULL,
                    attempts INTEGER NOT NULL,
                    result TEXT,
                    error TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS task_events (
                    event_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    task_id TEXT NOT NULL REFERENCES tasks(task_id),
                    previous_status TEXT,
                    status TEXT NOT NULL,
                    message TEXT NOT NULL,
                    result TEXT,
                    error TEXT,
                    created_at TEXT NOT NULL
                );

                CREATE INDEX IF NOT EXISTS task_events_task_id_idx
                    ON task_events(task_id, event_id);
                """
            )

    @contextmanager
    def _connection(self) -> Generator[sqlite3.Connection, None, None]:
        connection = sqlite3.connect(self.database_path, timeout=10)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        try:
            yield connection
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()

    def save(
        self,
        task: Task,
        *,
        previous_status: TaskStatus | None = None,
        message: str | None = None,
    ) -> None:
        with self._connection() as connection:
            self._save_in_connection(
                connection,
                task,
                previous_status=previous_status,
                message=message,
            )

    def save_many(self, tasks: list[Task], *, message: str) -> None:
        with self._connection() as connection:
            for task in tasks:
                self._save_in_connection(
                    connection,
                    task,
                    previous_status=None,
                    message=message,
                    insert_only=True,
                )

    def save_replan(
        self,
        parent: Task,
        children: list[Task],
        *,
        previous_status: TaskStatus,
        message: str,
    ) -> None:
        with self._connection() as connection:
            self._save_in_connection(
                connection,
                parent,
                previous_status=previous_status,
                message=message,
            )
            for child in children:
                self._save_in_connection(
                    connection,
                    child,
                    previous_status=None,
                    message=f"Added by re-planning: {parent.id}.",
                    insert_only=True,
                )

    @staticmethod
    def _save_in_connection(
        connection: sqlite3.Connection,
        task: Task,
        *,
        previous_status: TaskStatus | None,
        message: str | None,
        insert_only: bool = False,
    ) -> None:
        conflict_clause = "" if insert_only else (
            """
            ON CONFLICT(task_id) DO UPDATE SET
                task_json = excluded.task_json,
                status = excluded.status,
                attempts = excluded.attempts,
                result = excluded.result,
                error = excluded.error,
                updated_at = excluded.updated_at
            """
        )
        connection.execute(
            f"""
            INSERT INTO tasks (
                task_id, task_json, status, attempts, result, error,
                created_at, updated_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            {conflict_clause}
            """,
            (
                task.id,
                task.model_dump_json(),
                task.status,
                task.attempts,
                task.result,
                task.error,
                task.created_at.isoformat(),
                task.updated_at.isoformat(),
            ),
        )
        if message is not None:
            connection.execute(
                """
                INSERT INTO task_events (
                    task_id, previous_status, status, message, result, error, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    task.id,
                    previous_status,
                    task.status,
                    message,
                    task.result,
                    task.error,
                    task.updated_at.isoformat(),
                ),
            )

    def get(self, task_id: str) -> Task | None:
        with self._connection() as connection:
            row = connection.execute(
                "SELECT task_json FROM tasks WHERE task_id = ?",
                (task_id,),
            ).fetchone()
        return Task.model_validate_json(row["task_json"]) if row else None

    def list(self) -> list[Task]:
        with self._connection() as connection:
            rows = connection.execute(
                "SELECT task_json FROM tasks ORDER BY created_at, task_id"
            ).fetchall()
        return [Task.model_validate_json(row["task_json"]) for row in rows]

    def events(self, task_id: str) -> list[dict[str, object]]:
        with self._connection() as connection:
            rows = connection.execute(
                """
                SELECT event_id, task_id, previous_status, status, message,
                    result, error, created_at
                FROM task_events
                WHERE task_id = ?
                ORDER BY event_id
                """,
                (task_id,),
            ).fetchall()
        return [dict(row) for row in rows]
