"""Handlers for the /create guided bot-building flow."""

from __future__ import annotations

import logging
from typing import Any
from uuid import uuid4

from pyrogram import Client, StopPropagation, filters
from pyrogram.handlers import MessageHandler
from pyrogram.types import Message, User

from builder.db import RegistryDB
from builder.process_manager import ProcessManager
from builder.refiner import DSLGenerationError, GeminiDSLService
from builder.wizard import CreateWizard


def register_create_handlers(
    app: Client,
    db: RegistryDB,
    wizard: CreateWizard,
    refiner: GeminiDSLService,
    process_manager: ProcessManager,
    logger: logging.Logger,
) -> None:
    """Register create-wizard handlers on the builder client."""

    async def start_create(_: Client, message: Message) -> None:
        """Begin the create wizard for a Telegram user."""
        try:
            user = message.from_user
            if user is None:
                return
            await _upsert_user(db, user)
            await message.reply_text(await wizard.start(user.id))
        except Exception:
            logger.exception("Unhandled error in /create")
            await message.reply_text("I could not start the create wizard. Please try again later.")
        raise StopPropagation

    async def wizard_text(_: Client, message: Message) -> None:
        """Route private text messages into the active create wizard."""
        user = message.from_user
        if user is None or message.text is None:
            return
        if not await wizard.is_active(user.id):
            return
        try:
            event = await wizard.handle_message(user.id, message.text)
            if not event.complete:
                await message.reply_text(event.reply)
            else:
                await message.reply_text("Generating and validating the bot configuration...")
                answers = event.answers or {}
                dsl_config = await refiner.generate_from_wizard(answers)
                bot_id = str(uuid4())
                display_name = str(dsl_config.get("meta", {}).get("name") or answers.get("name") or "Generated Bot")
                await db.create_bot(
                    bot_id=bot_id,
                    owner_id=user.id,
                    bot_token=str(answers["bot_token"]),
                    bot_username=answers.get("bot_username"),
                    display_name=display_name,
                    dsl_config=dsl_config,
                )
                started = await process_manager.start_bot(bot_id)
                status_text = "started and is polling" if started else "created but could not be started"
                await message.reply_text(
                    f"Done. Your bot {display_name} was {status_text}.\n\n"
                    f"Bot id: `{bot_id}`\n"
                    "Use /mybots to manage it."
                )
        except DSLGenerationError as exc:
            logger.warning("Gemini DSL generation failed: %s", exc.errors)
            await message.reply_text(
                "I could not turn those answers into a valid bot config.\n\n"
                + "\n".join(f"- {error}" for error in exc.errors[:8])
                + "\n\nPlease send /create to try again with a bit more detail."
            )
        except Exception:
            logger.exception("Unhandled error while building bot")
            await message.reply_text("Something went wrong while building the bot. Please try again later.")
        raise StopPropagation

    app.add_handler(MessageHandler(start_create, filters.private & filters.command("create")), group=0)
    app.add_handler(MessageHandler(wizard_text, filters.private & filters.text), group=1)


async def _upsert_user(db: RegistryDB, user: User) -> None:
    """Refresh a user row from a Pyrogram user object."""
    await db.upsert_user(user.id, user.username, user.first_name)
