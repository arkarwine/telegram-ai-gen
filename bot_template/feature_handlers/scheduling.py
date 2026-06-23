"""Scheduled message support for generated bots."""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta, timezone
from typing import Any, Awaitable, Callable

from pyrogram import Client

from builder.db import RegistryDB


SendResponse = Callable[[Client, int, dict[str, Any], dict[str, Any]], Awaitable[None]]


def create_schedule_tasks(
    client: Client,
    db: RegistryDB,
    bot: dict[str, Any],
    dsl: dict[str, Any],
    send_response: SendResponse,
    logger: logging.Logger,
) -> list[asyncio.Task[None]]:
    """Create asyncio tasks for every scheduled message in the DSL."""
    tasks: list[asyncio.Task[None]] = []
    for schedule in dsl.get("scheduled_messages", []):
        if isinstance(schedule, dict):
            tasks.append(
                asyncio.create_task(
                    _schedule_loop(client, db, bot, dsl, schedule, send_response, logger)
                )
            )
    return tasks


async def _schedule_loop(
    client: Client,
    db: RegistryDB,
    bot: dict[str, Any],
    dsl: dict[str, Any],
    schedule: dict[str, Any],
    send_response: SendResponse,
    logger: logging.Logger,
) -> None:
    """Run one scheduled-message loop forever until cancelled."""
    expression = str(schedule.get("cron"))
    while True:
        try:
            await asyncio.sleep(_seconds_until_next_run(expression))
            chat_ids = await _resolve_chat_ids(db, bot, str(schedule.get("chat_id_source")))
            for chat_id in chat_ids:
                try:
                    await send_response(client, chat_id, schedule.get("message", {}), dsl)
                except Exception:
                    logger.exception("Failed to send scheduled message for bot %s to %s", bot["id"], chat_id)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Scheduled loop failed for bot %s", bot["id"])
            await asyncio.sleep(60)


async def _resolve_chat_ids(db: RegistryDB, bot: dict[str, Any], source: str) -> list[int]:
    """Resolve a scheduled-message chat source to concrete Telegram chat ids."""
    if source == "owner":
        return [int(bot["owner_id"])]
    if source == "all_users":
        return await db.get_bot_user_ids(str(bot["id"]))
    return []


def _seconds_until_next_run(expression: str) -> float:
    """Return seconds until the next UTC minute matching the cron expression."""
    now = datetime.now(timezone.utc)
    candidate = now.replace(second=0, microsecond=0) + timedelta(minutes=1)
    for _ in range(366 * 24 * 60):
        if _matches_cron(candidate, expression):
            return max(1.0, (candidate - now).total_seconds())
        candidate += timedelta(minutes=1)
    return 3600.0


def _matches_cron(moment: datetime, expression: str) -> bool:
    """Return whether a UTC datetime matches a five-field cron expression."""
    fields = expression.split()
    if len(fields) != 5:
        return False
    cron_weekday = (moment.weekday() + 1) % 7
    checks = [
        (moment.minute, fields[0], 0, 59),
        (moment.hour, fields[1], 0, 23),
        (moment.day, fields[2], 1, 31),
        (moment.month, fields[3], 1, 12),
        (cron_weekday, fields[4], 0, 6),
    ]
    return all(_field_matches(value, field, minimum, maximum) for value, field, minimum, maximum in checks)


def _field_matches(value: int, field: str, minimum: int, maximum: int) -> bool:
    """Return whether a single cron field matches a numeric value."""
    for part in field.split(","):
        if _field_part_matches(value, part, minimum, maximum):
            return True
    return False


def _field_part_matches(value: int, part: str, minimum: int, maximum: int) -> bool:
    """Return whether a cron list part matches a numeric value."""
    if "/" in part:
        base, step_text = part.split("/", 1)
        if not step_text.isdigit() or int(step_text) <= 0:
            return False
        step = int(step_text)
    else:
        base = part
        step = 1

    if base == "*":
        return (value - minimum) % step == 0
    if "-" in base:
        start_text, end_text = base.split("-", 1)
        if not start_text.isdigit() or not end_text.isdigit():
            return False
        start = int(start_text)
        end = int(end_text)
        return minimum <= start <= value <= end <= maximum and (value - start) % step == 0
    if not base.isdigit():
        return False
    number = int(base)
    return minimum <= number <= maximum and value == number
