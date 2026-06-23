"""Conversation-flow runtime for generated bots."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import aiosqlite
from pyrogram.types import Message


class ConversationStore:
    """SQLite-backed per-bot conversation state."""

    def __init__(self, state_db_path: Path) -> None:
        """Store the path to the per-bot state database."""
        self.state_db_path = state_db_path

    async def initialize(self) -> None:
        """Create conversation state tables."""
        self.state_db_path.parent.mkdir(parents=True, exist_ok=True)
        async with aiosqlite.connect(self.state_db_path) as db:
            await db.executescript(
                """
                PRAGMA journal_mode = WAL;
                PRAGMA busy_timeout = 5000;

                CREATE TABLE IF NOT EXISTS active_conversations (
                    telegram_id INTEGER PRIMARY KEY,
                    flow_id     TEXT NOT NULL,
                    step_index  INTEGER NOT NULL,
                    data        TEXT NOT NULL,
                    updated_at  DATETIME DEFAULT CURRENT_TIMESTAMP
                );

                CREATE TABLE IF NOT EXISTS conversation_submissions (
                    id          INTEGER PRIMARY KEY AUTOINCREMENT,
                    telegram_id INTEGER NOT NULL,
                    flow_id     TEXT NOT NULL,
                    data        TEXT NOT NULL,
                    created_at  DATETIME DEFAULT CURRENT_TIMESTAMP
                );
                """
            )
            await db.commit()

    async def get_state(self, telegram_id: int) -> dict[str, Any] | None:
        """Return active conversation state for a Telegram user."""
        async with aiosqlite.connect(self.state_db_path) as db:
            db.row_factory = aiosqlite.Row
            cursor = await db.execute(
                "SELECT flow_id, step_index, data FROM active_conversations WHERE telegram_id = ?",
                (telegram_id,),
            )
            row = await cursor.fetchone()
            if row is None:
                return None
            return {
                "flow_id": row["flow_id"],
                "step_index": int(row["step_index"]),
                "data": json.loads(str(row["data"])),
            }

    async def set_state(self, telegram_id: int, flow_id: str, step_index: int, data: dict[str, Any]) -> None:
        """Create or update active conversation state."""
        async with aiosqlite.connect(self.state_db_path) as db:
            await db.execute(
                """
                INSERT INTO active_conversations (telegram_id, flow_id, step_index, data, updated_at)
                VALUES (?, ?, ?, ?, CURRENT_TIMESTAMP)
                ON CONFLICT(telegram_id) DO UPDATE SET
                    flow_id = excluded.flow_id,
                    step_index = excluded.step_index,
                    data = excluded.data,
                    updated_at = CURRENT_TIMESTAMP
                """,
                (telegram_id, flow_id, step_index, json.dumps(data, ensure_ascii=True)),
            )
            await db.commit()

    async def clear_state(self, telegram_id: int) -> None:
        """Clear active conversation state for a user."""
        async with aiosqlite.connect(self.state_db_path) as db:
            await db.execute("DELETE FROM active_conversations WHERE telegram_id = ?", (telegram_id,))
            await db.commit()

    async def save_submission(self, telegram_id: int, flow_id: str, data: dict[str, Any]) -> None:
        """Persist a completed conversation submission."""
        async with aiosqlite.connect(self.state_db_path) as db:
            await db.execute(
                """
                INSERT INTO conversation_submissions (telegram_id, flow_id, data)
                VALUES (?, ?, ?)
                """,
                (telegram_id, flow_id, json.dumps(data, ensure_ascii=True)),
            )
            await db.commit()


class ConversationEngine:
    """Run DSL conversation flows for one generated bot."""

    def __init__(self, store: ConversationStore, flows: list[dict[str, Any]]) -> None:
        """Index flow definitions by trigger command."""
        self.store = store
        self.flows = {str(flow.get("trigger_command", "")).lstrip("/"): flow for flow in flows}

    def get_flow_for_command(self, command: str) -> dict[str, Any] | None:
        """Return the flow triggered by a command, if any."""
        return self.flows.get(command.lstrip("/"))

    async def start_flow(self, message: Message, flow: dict[str, Any]) -> None:
        """Start a flow and send its first prompt."""
        if message.from_user is None:
            return
        flow_id = str(flow.get("trigger_command", "")).lstrip("/")
        steps = flow.get("steps", [])
        if not steps:
            return
        await self.store.set_state(message.from_user.id, flow_id, 0, {})
        await message.reply_text(str(steps[0].get("prompt") or "Please reply."))

    async def handle_message(self, message: Message) -> bool:
        """Handle a message for an active conversation, returning whether it was consumed."""
        if message.from_user is None:
            return False
        state = await self.store.get_state(message.from_user.id)
        if state is None:
            return False
        flow = self.flows.get(str(state["flow_id"]))
        if flow is None:
            await self.store.clear_state(message.from_user.id)
            return False

        steps = flow.get("steps", [])
        step_index = int(state["step_index"])
        if step_index >= len(steps):
            await self.store.clear_state(message.from_user.id)
            return False

        step = steps[step_index]
        value, error = _extract_and_validate(message, step)
        if error:
            await message.reply_text(error)
            return True

        data = dict(state["data"])
        data[str(step["store_as"])] = value
        next_index = step_index + 1
        if next_index >= len(steps):
            await self._complete_flow(message, flow, data)
            return True

        await self.store.set_state(message.from_user.id, str(state["flow_id"]), next_index, data)
        await message.reply_text(str(steps[next_index].get("prompt") or "Please reply."))
        return True

    async def _complete_flow(self, message: Message, flow: dict[str, Any], data: dict[str, Any]) -> None:
        """Save a completed flow and send its completion message."""
        if message.from_user is None:
            return
        flow_id = str(flow.get("trigger_command", "")).lstrip("/")
        if flow.get("store_results", "db") == "db":
            await self.store.save_submission(message.from_user.id, flow_id, data)
        await self.store.clear_state(message.from_user.id)
        await message.reply_text(_render_placeholders(str(flow.get("completion_message") or "Done."), data))


def _extract_and_validate(message: Message, step: dict[str, Any]) -> tuple[Any, str | None]:
    """Extract a value from a message and validate it against one flow step."""
    value = _extract_value(message, str(step.get("input_type") or "text"))
    validation = step.get("validation") if isinstance(step.get("validation"), dict) else {}
    error_message = str(validation.get("error_message") or "That answer is not valid. Please try again.")

    if validation.get("required", True) and _is_empty(value):
        return None, error_message
    if value is None:
        return value, None

    value_text = str(value)
    min_length = validation.get("min_length")
    max_length = validation.get("max_length")
    if isinstance(min_length, int) and len(value_text) < min_length:
        return None, error_message
    if isinstance(max_length, int) and len(value_text) > max_length:
        return None, error_message
    regex = validation.get("regex")
    if regex and not re.fullmatch(str(regex), value_text):
        return None, error_message
    return value, None


def _extract_value(message: Message, input_type: str) -> Any:
    """Extract a typed value from a Pyrogram message."""
    text = message.text or message.caption or ""
    if input_type == "text":
        return text.strip()
    if input_type == "number":
        stripped = text.strip()
        if not re.fullmatch(r"-?\d+(?:\.\d+)?", stripped):
            return None
        return float(stripped) if "." in stripped else int(stripped)
    if input_type == "phone":
        if message.contact and message.contact.phone_number:
            return message.contact.phone_number
        return text.strip() if re.fullmatch(r"\+?[0-9][0-9\s().-]{5,24}", text.strip()) else None
    if input_type == "email":
        return text.strip() if re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", text.strip()) else None
    if input_type == "location":
        if message.location:
            return {"latitude": message.location.latitude, "longitude": message.location.longitude}
        return None
    if input_type == "photo":
        return message.photo.file_id if message.photo else None
    if input_type == "document":
        return message.document.file_id if message.document else None
    return _extract_any(message)


def _extract_any(message: Message) -> Any:
    """Extract the most useful value from any supported Telegram message."""
    if message.text:
        return message.text
    if message.caption:
        return message.caption
    for attr in ("photo", "document", "video", "audio", "voice", "sticker"):
        media = getattr(message, attr, None)
        if media and getattr(media, "file_id", None):
            return {"type": attr, "file_id": media.file_id}
    if message.location:
        return {"latitude": message.location.latitude, "longitude": message.location.longitude}
    if message.contact:
        return {"phone_number": message.contact.phone_number, "first_name": message.contact.first_name}
    return None


def _render_placeholders(template: str, data: dict[str, Any]) -> str:
    """Replace {{field}} placeholders with collected values."""
    rendered = template
    for key, value in data.items():
        rendered = rendered.replace("{{" + key + "}}", str(value))
    return rendered


def _is_empty(value: Any) -> bool:
    """Return whether a collected value should count as empty."""
    return value is None or value == "" or value == []
