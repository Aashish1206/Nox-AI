import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = BASE_DIR / "data"
DB_PATH = DATA_DIR / "jarvis.db"


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


@contextmanager
def get_connection():
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH, timeout=10.0, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA foreign_keys=ON;")
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def init_db() -> None:
    """Create data directory and initialize SQLite tables in WAL mode."""
    with get_connection() as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS sessions (
                id TEXT PRIMARY KEY,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                session_id TEXT NOT NULL,
                role TEXT NOT NULL,
                content TEXT NOT NULL,
                created_at TEXT NOT NULL,
                FOREIGN KEY (session_id) REFERENCES sessions(id) ON DELETE CASCADE
            );

            CREATE INDEX IF NOT EXISTS idx_messages_session_id
                ON messages(session_id, id);

            CREATE TABLE IF NOT EXISTS memories (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                key TEXT NOT NULL UNIQUE,
                value TEXT NOT NULL,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS tool_runs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                session_id TEXT NOT NULL,
                tool_name TEXT NOT NULL,
                arguments_json TEXT NOT NULL,
                result_json TEXT NOT NULL,
                success INTEGER NOT NULL,
                created_at TEXT NOT NULL,
                FOREIGN KEY (session_id) REFERENCES sessions(id) ON DELETE CASCADE
            );

            CREATE INDEX IF NOT EXISTS idx_tool_runs_session_id
                ON tool_runs(session_id, id);
            """
        )


def ensure_session(session_id: str) -> None:
    now = _utc_now()
    with get_connection() as conn:
        conn.execute(
            """
            INSERT INTO sessions (id, created_at, updated_at)
            VALUES (?, ?, ?)
            ON CONFLICT(id) DO UPDATE SET updated_at = excluded.updated_at
            """,
            (session_id, now, now),
        )


def add_message(session_id: str, role: str, content: str) -> int:
    ensure_session(session_id)
    now = _utc_now()
    with get_connection() as conn:
        cur = conn.execute(
            """
            INSERT INTO messages (session_id, role, content, created_at)
            VALUES (?, ?, ?, ?)
            """,
            (session_id, role, content, now),
        )
        return int(cur.lastrowid)


def get_recent_messages(session_id: str, limit: int = 10) -> list[dict[str, Any]]:
    with get_connection() as conn:
        rows = conn.execute(
            """
            SELECT id, session_id, role, content, created_at
            FROM messages
            WHERE session_id = ?
            ORDER BY id DESC
            LIMIT ?
            """,
            (session_id, limit),
        ).fetchall()
    return [dict(r) for r in reversed(rows)]


def get_session_messages(session_id: str) -> list[dict[str, Any]]:
    with get_connection() as conn:
        rows = conn.execute(
            """
            SELECT id, session_id, role, content, created_at
            FROM messages
            WHERE session_id = ?
            ORDER BY id ASC
            """,
            (session_id,),
        ).fetchall()
    return [dict(r) for r in rows]


def upsert_memory(key: str, value: str) -> dict[str, Any]:
    now = _utc_now()
    clean_key = key.strip()
    clean_value = value.strip()
    with get_connection() as conn:
        conn.execute(
            """
            INSERT INTO memories (key, value, created_at, updated_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(key) DO UPDATE SET
                value = excluded.value,
                updated_at = excluded.updated_at
            """,
            (clean_key, clean_value, now, now),
        )
        row = conn.execute(
            "SELECT id, key, value, created_at, updated_at FROM memories WHERE key = ?",
            (clean_key,),
        ).fetchone()
    return dict(row)


def search_memories(query: str, limit: int = 10) -> list[dict[str, Any]]:
    q = query.strip()
    with get_connection() as conn:
        if not q:
            rows = conn.execute(
                """
                SELECT id, key, value, created_at, updated_at
                FROM memories
                ORDER BY updated_at DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
        else:
            pattern = f"%{q}%"
            rows = conn.execute(
                """
                SELECT id, key, value, created_at, updated_at
                FROM memories
                WHERE key LIKE ? OR value LIKE ?
                ORDER BY updated_at DESC
                LIMIT ?
                """,
                (pattern, pattern, limit),
            ).fetchall()
    return [dict(r) for r in rows]


def find_relevant_memories(message: str, limit: int = 5) -> list[dict[str, Any]]:
    """Find memories matching keywords in the user message, falling back to recent ones."""
    tokens = [t.strip(".,!?;:\"'()[]{}").lower() for t in message.split()]
    keywords = [t for t in tokens if len(t) >= 3]

    with get_connection() as conn:
        if keywords:
            clauses = []
            params: list[Any] = []
            for kw in keywords[:8]:
                clauses.append("(LOWER(key) LIKE ? OR LOWER(value) LIKE ?)")
                pattern = f"%{kw}%"
                params.extend([pattern, pattern])
            where_sql = " OR ".join(clauses)
            params.append(limit)
            rows = conn.execute(
                f"""
                SELECT id, key, value, created_at, updated_at
                FROM memories
                WHERE {where_sql}
                ORDER BY updated_at DESC
                LIMIT ?
                """,
                params,
            ).fetchall()
            if rows:
                return [dict(r) for r in rows]

        rows = conn.execute(
            """
            SELECT id, key, value, created_at, updated_at
            FROM memories
            ORDER BY updated_at DESC
            LIMIT ?
            """,
            (limit,),
        ).fetchall()
    return [dict(r) for r in rows]


def list_memories() -> list[dict[str, Any]]:
    with get_connection() as conn:
        rows = conn.execute(
            """
            SELECT id, key, value, created_at, updated_at
            FROM memories
            ORDER BY updated_at DESC
            """
        ).fetchall()
    return [dict(r) for r in rows]


def delete_memory(memory_id: int) -> bool:
    with get_connection() as conn:
        cur = conn.execute("DELETE FROM memories WHERE id = ?", (memory_id,))
        return cur.rowcount > 0


def log_tool_run(
    session_id: str,
    tool_name: str,
    arguments: dict[str, Any],
    result: dict[str, Any],
    success: bool,
) -> int:
    ensure_session(session_id)
    now = _utc_now()
    with get_connection() as conn:
        cur = conn.execute(
            """
            INSERT INTO tool_runs (session_id, tool_name, arguments_json, result_json, success, created_at)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                session_id,
                tool_name,
                json.dumps(arguments, ensure_ascii=False),
                json.dumps(result, ensure_ascii=False),
                1 if success else 0,
                now,
            ),
        )
        return int(cur.lastrowid)
