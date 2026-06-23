"""Async SQLite registry for users, generated bots, and builder session state."""

from __future__ import annotations

import json
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, AsyncIterator

import aiosqlite

from builder.dsl import normalize_dsl


class RegistryDB:
    """High-level async interface for the shared registry database."""

    def __init__(self, db_path: Path) -> None:
        """Store the database path used by all query methods."""
        self.db_path = db_path

    async def initialize(self) -> None:
        """Create all registry tables and indexes if they do not exist."""
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        async with self._connect() as db:
            await db.executescript(
                """
                PRAGMA foreign_keys = ON;
                PRAGMA journal_mode = WAL;
                PRAGMA busy_timeout = 5000;

                CREATE TABLE IF NOT EXISTS users (
                    telegram_id     INTEGER PRIMARY KEY,
                    username        TEXT,
                    first_name      TEXT,
                    created_at      DATETIME DEFAULT CURRENT_TIMESTAMP,
                    bot_count       INTEGER DEFAULT 0
                );

                CREATE TABLE IF NOT EXISTS bots (
                    id              TEXT PRIMARY KEY,
                    owner_id        INTEGER REFERENCES users(telegram_id),
                    bot_token       TEXT NOT NULL UNIQUE,
                    bot_username    TEXT,
                    display_name    TEXT,
                    dsl_config      TEXT NOT NULL,
                    status          TEXT DEFAULT 'stopped',
                    pid             INTEGER,
                    created_at      DATETIME DEFAULT CURRENT_TIMESTAMP,
                    updated_at      DATETIME DEFAULT CURRENT_TIMESTAMP,
                    message_count   INTEGER DEFAULT 0,
                    active_users    INTEGER DEFAULT 0
                );

                CREATE TABLE IF NOT EXISTS bot_users (
                    bot_id          TEXT REFERENCES bots(id) ON DELETE CASCADE,
                    telegram_id     INTEGER,
                    first_seen      DATETIME DEFAULT CURRENT_TIMESTAMP,
                    last_seen       DATETIME DEFAULT CURRENT_TIMESTAMP,
                    message_count   INTEGER DEFAULT 0,
                    PRIMARY KEY (bot_id, telegram_id)
                );

                CREATE TABLE IF NOT EXISTS wizard_states (
                    telegram_id     INTEGER PRIMARY KEY,
                    state           TEXT NOT NULL,
                    updated_at      DATETIME DEFAULT CURRENT_TIMESTAMP
                );

                CREATE TABLE IF NOT EXISTS edit_sessions (
                    telegram_id     INTEGER PRIMARY KEY,
                    bot_id          TEXT NOT NULL REFERENCES bots(id) ON DELETE CASCADE,
                    created_at      DATETIME DEFAULT CURRENT_TIMESTAMP
                );

                CREATE INDEX IF NOT EXISTS idx_bots_owner ON bots(owner_id);
                CREATE INDEX IF NOT EXISTS idx_bots_status ON bots(status);
                CREATE INDEX IF NOT EXISTS idx_bot_users_bot_id ON bot_users(bot_id);
                """
            )
            await db.commit()

    async def upsert_user(self, telegram_id: int, username: str | None, first_name: str | None) -> None:
        """Create or refresh a builder user record."""
        async with self._connect() as db:
            await db.execute(
                """
                INSERT INTO users (telegram_id, username, first_name)
                VALUES (?, ?, ?)
                ON CONFLICT(telegram_id) DO UPDATE SET
                    username = excluded.username,
                    first_name = excluded.first_name
                """,
                (telegram_id, username, first_name),
            )
            await db.commit()

    async def token_exists(self, bot_token: str, exclude_bot_id: str | None = None) -> bool:
        """Return whether a bot token is already registered."""
        query = "SELECT id FROM bots WHERE bot_token = ?"
        params: tuple[Any, ...] = (bot_token,)
        if exclude_bot_id:
            query += " AND id != ?"
            params = (bot_token, exclude_bot_id)
        async with self._connect() as db:
            cursor = await db.execute(query, params)
            row = await cursor.fetchone()
            return row is not None

    async def create_bot(
        self,
        bot_id: str,
        owner_id: int,
        bot_token: str,
        bot_username: str | None,
        display_name: str,
        dsl_config: dict[str, Any],
    ) -> None:
        """Insert a generated bot and refresh the owner's bot count."""
        async with self._connect() as db:
            await db.execute("BEGIN")
            await db.execute(
                """
                INSERT INTO bots (
                    id, owner_id, bot_token, bot_username, display_name, dsl_config, status
                )
                VALUES (?, ?, ?, ?, ?, ?, 'stopped')
                """,
                (
                    bot_id,
                    owner_id,
                    bot_token,
                    bot_username,
                    display_name,
                    json.dumps(normalize_dsl(dsl_config), ensure_ascii=True),
                ),
            )
            await db.execute(
                """
                UPDATE users
                SET bot_count = (SELECT COUNT(*) FROM bots WHERE owner_id = ?)
                WHERE telegram_id = ?
                """,
                (owner_id, owner_id),
            )
            await db.commit()

    async def get_bot(self, bot_id: str) -> dict[str, Any] | None:
        """Return one bot record decoded as a dictionary."""
        async with self._connect() as db:
            cursor = await db.execute("SELECT * FROM bots WHERE id = ?", (bot_id,))
            row = await cursor.fetchone()
            return self._decode_bot(row)

    async def get_user_bot(self, owner_id: int, bot_id: str) -> dict[str, Any] | None:
        """Return a bot only if it belongs to the supplied owner."""
        async with self._connect() as db:
            cursor = await db.execute(
                "SELECT * FROM bots WHERE id = ? AND owner_id = ?",
                (bot_id, owner_id),
            )
            row = await cursor.fetchone()
            return self._decode_bot(row)

    async def list_user_bots(self, owner_id: int) -> list[dict[str, Any]]:
        """Return all bots owned by one Telegram user."""
        async with self._connect() as db:
            cursor = await db.execute(
                "SELECT * FROM bots WHERE owner_id = ? ORDER BY created_at DESC",
                (owner_id,),
            )
            rows = await cursor.fetchall()
            return [bot for row in rows if (bot := self._decode_bot(row)) is not None]

    async def list_running_bots(self) -> list[dict[str, Any]]:
        """Return bots that should be relaunched on builder startup."""
        async with self._connect() as db:
            cursor = await db.execute(
                "SELECT * FROM bots WHERE status = 'running' ORDER BY created_at ASC"
            )
            rows = await cursor.fetchall()
            return [bot for row in rows if (bot := self._decode_bot(row)) is not None]

    async def list_all_bots(self) -> list[dict[str, Any]]:
        """Return every registered bot for admin views."""
        async with self._connect() as db:
            cursor = await db.execute("SELECT * FROM bots ORDER BY created_at DESC")
            rows = await cursor.fetchall()
            return [bot for row in rows if (bot := self._decode_bot(row)) is not None]

    async def update_bot_status(self, bot_id: str, status: str, pid: int | None = None) -> None:
        """Update a bot status and its latest supervisor PID."""
        async with self._connect() as db:
            await db.execute(
                """
                UPDATE bots
                SET status = ?, pid = ?, updated_at = CURRENT_TIMESTAMP
                WHERE id = ?
                """,
                (status, pid, bot_id),
            )
            await db.commit()

    async def update_bot_dsl(self, bot_id: str, dsl_config: dict[str, Any], display_name: str | None = None) -> None:
        """Replace a bot DSL after validation by the builder."""
        payload = json.dumps(normalize_dsl(dsl_config), ensure_ascii=True)
        async with self._connect() as db:
            if display_name:
                await db.execute(
                    """
                    UPDATE bots
                    SET dsl_config = ?, display_name = ?, updated_at = CURRENT_TIMESTAMP
                    WHERE id = ?
                    """,
                    (payload, display_name, bot_id),
                )
            else:
                await db.execute(
                    """
                    UPDATE bots
                    SET dsl_config = ?, updated_at = CURRENT_TIMESTAMP
                    WHERE id = ?
                    """,
                    (payload, bot_id),
                )
            await db.commit()

    async def delete_bot(self, owner_id: int, bot_id: str) -> bool:
        """Delete a user-owned bot and return whether a row was removed."""
        async with self._connect() as db:
            await db.execute("BEGIN")
            cursor = await db.execute(
                "DELETE FROM bots WHERE id = ? AND owner_id = ?",
                (bot_id, owner_id),
            )
            removed = cursor.rowcount > 0
            if removed:
                await db.execute("DELETE FROM edit_sessions WHERE bot_id = ?", (bot_id,))
                await db.execute(
                    """
                    UPDATE users
                    SET bot_count = (SELECT COUNT(*) FROM bots WHERE owner_id = ?)
                    WHERE telegram_id = ?
                    """,
                    (owner_id, owner_id),
                )
            await db.commit()
            return removed

    async def increment_message_count(self, bot_id: str) -> None:
        """Increment the total message counter for a bot."""
        async with self._connect() as db:
            await db.execute(
                """
                UPDATE bots
                SET message_count = message_count + 1, updated_at = CURRENT_TIMESTAMP
                WHERE id = ?
                """,
                (bot_id,),
            )
            await db.commit()

    async def record_bot_user_activity(self, bot_id: str, telegram_id: int) -> None:
        """Track a bot user's message count and update active-user totals."""
        async with self._connect() as db:
            await db.execute("BEGIN")
            await db.execute(
                """
                INSERT INTO bot_users (bot_id, telegram_id, message_count)
                VALUES (?, ?, 1)
                ON CONFLICT(bot_id, telegram_id) DO UPDATE SET
                    last_seen = CURRENT_TIMESTAMP,
                    message_count = message_count + 1
                """,
                (bot_id, telegram_id),
            )
            await db.execute(
                """
                UPDATE bots
                SET
                    message_count = message_count + 1,
                    active_users = (SELECT COUNT(*) FROM bot_users WHERE bot_id = ?),
                    updated_at = CURRENT_TIMESTAMP
                WHERE id = ?
                """,
                (bot_id, bot_id),
            )
            await db.commit()

    async def get_bot_user_ids(self, bot_id: str) -> list[int]:
        """Return all Telegram users who have interacted with a generated bot."""
        async with self._connect() as db:
            cursor = await db.execute(
                "SELECT telegram_id FROM bot_users WHERE bot_id = ?",
                (bot_id,),
            )
            rows = await cursor.fetchall()
            return [int(row["telegram_id"]) for row in rows]

    async def get_admin_counts(self) -> dict[str, int]:
        """Return aggregate counts for the super-admin panel."""
        async with self._connect() as db:
            counts: dict[str, int] = {}
            for key, query in {
                "users": "SELECT COUNT(*) AS count FROM users",
                "bots": "SELECT COUNT(*) AS count FROM bots",
                "running": "SELECT COUNT(*) AS count FROM bots WHERE status = 'running'",
                "errors": "SELECT COUNT(*) AS count FROM bots WHERE status = 'error'",
            }.items():
                cursor = await db.execute(query)
                row = await cursor.fetchone()
                counts[key] = int(row["count"] if row else 0)
            return counts

    async def set_wizard_state(self, telegram_id: int, state: dict[str, Any]) -> None:
        """Persist a user's current create-wizard state."""
        async with self._connect() as db:
            await db.execute(
                """
                INSERT INTO wizard_states (telegram_id, state, updated_at)
                VALUES (?, ?, CURRENT_TIMESTAMP)
                ON CONFLICT(telegram_id) DO UPDATE SET
                    state = excluded.state,
                    updated_at = CURRENT_TIMESTAMP
                """,
                (telegram_id, json.dumps(state, ensure_ascii=True)),
            )
            await db.commit()

    async def get_wizard_state(self, telegram_id: int) -> dict[str, Any] | None:
        """Load the user's active create-wizard state, if any."""
        async with self._connect() as db:
            cursor = await db.execute(
                "SELECT state FROM wizard_states WHERE telegram_id = ?",
                (telegram_id,),
            )
            row = await cursor.fetchone()
            if row is None:
                return None
            return json.loads(str(row["state"]))

    async def clear_wizard_state(self, telegram_id: int) -> None:
        """Remove the user's create-wizard state."""
        async with self._connect() as db:
            await db.execute("DELETE FROM wizard_states WHERE telegram_id = ?", (telegram_id,))
            await db.commit()

    async def start_edit_session(self, telegram_id: int, bot_id: str) -> None:
        """Put a user into natural-language refinement mode for a bot."""
        async with self._connect() as db:
            await db.execute(
                """
                INSERT INTO edit_sessions (telegram_id, bot_id, created_at)
                VALUES (?, ?, CURRENT_TIMESTAMP)
                ON CONFLICT(telegram_id) DO UPDATE SET
                    bot_id = excluded.bot_id,
                    created_at = CURRENT_TIMESTAMP
                """,
                (telegram_id, bot_id),
            )
            await db.commit()

    async def get_edit_session(self, telegram_id: int) -> str | None:
        """Return the bot id currently being edited by a user."""
        async with self._connect() as db:
            cursor = await db.execute(
                "SELECT bot_id FROM edit_sessions WHERE telegram_id = ?",
                (telegram_id,),
            )
            row = await cursor.fetchone()
            return str(row["bot_id"]) if row else None

    async def clear_edit_session(self, telegram_id: int) -> None:
        """Exit natural-language refinement mode for a user."""
        async with self._connect() as db:
            await db.execute("DELETE FROM edit_sessions WHERE telegram_id = ?", (telegram_id,))
            await db.commit()

    @asynccontextmanager
    async def _connect(self) -> AsyncIterator[aiosqlite.Connection]:
        """Open a configured SQLite connection."""
        db = await aiosqlite.connect(self.db_path)
        try:
            db.row_factory = aiosqlite.Row
            await db.execute("PRAGMA foreign_keys = ON")
            await db.execute("PRAGMA busy_timeout = 5000")
            yield db
        finally:
            await db.close()

    @staticmethod
    def _decode_bot(row: aiosqlite.Row | None) -> dict[str, Any] | None:
        """Convert a raw SQLite bot row into a plain dictionary."""
        if row is None:
            return None
        data = dict(row)
        data["dsl_config"] = normalize_dsl(json.loads(str(data["dsl_config"])))
        return data
