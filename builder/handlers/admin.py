"""Super-admin handlers for the builder bot."""

from __future__ import annotations

import logging

from pyrogram import Client, StopPropagation, filters
from pyrogram.handlers import MessageHandler
from pyrogram.types import Message

from builder.config import Settings
from builder.db import RegistryDB
from builder.process_manager import ProcessManager


def register_admin_handlers(
    app: Client,
    db: RegistryDB,
    settings: Settings,
    process_manager: ProcessManager,
    logger: logging.Logger,
) -> None:
    """Register super-admin commands on the builder client."""

    async def admin_panel(_: Client, message: Message) -> None:
        """Show aggregate system status to the super-admin."""
        try:
            if not _is_admin(message, settings):
                await message.reply_text("This command is only available to the super-admin.")
            else:
                counts = await db.get_admin_counts()
                await message.reply_text(
                    "Builder admin panel:\n\n"
                    f"Users: {counts['users']}\n"
                    f"Bots: {counts['bots']}\n"
                    f"Running in registry: {counts['running']}\n"
                    f"Tracked live processes: {process_manager.running_count()}\n"
                    f"Error state: {counts['errors']}\n\n"
                    "Use /admin_bots to list registered bots."
                )
        except Exception:
            logger.exception("Unhandled error in /admin")
            await message.reply_text("I could not load the admin panel.")
        raise StopPropagation

    async def admin_bots(_: Client, message: Message) -> None:
        """List all registered bots for the super-admin."""
        try:
            if not _is_admin(message, settings):
                await message.reply_text("This command is only available to the super-admin.")
            else:
                bots = await db.list_all_bots()
                if not bots:
                    await message.reply_text("No bots are registered.")
                else:
                    lines = ["Registered bots:"]
                    for bot in bots[:50]:
                        username = f"@{bot['bot_username']}" if bot.get("bot_username") else "(unknown)"
                        lines.append(
                            f"\n{bot['display_name']} {username}\n"
                            f"id: {bot['id']} | owner: {bot['owner_id']} | status: {bot['status']}"
                        )
                    if len(bots) > 50:
                        lines.append(f"\nShowing 50 of {len(bots)} bots.")
                    await message.reply_text("\n".join(lines))
        except Exception:
            logger.exception("Unhandled error in /admin_bots")
            await message.reply_text("I could not list registered bots.")
        raise StopPropagation

    app.add_handler(MessageHandler(admin_panel, filters.private & filters.command("admin")), group=0)
    app.add_handler(MessageHandler(admin_bots, filters.private & filters.command("admin_bots")), group=0)


def _is_admin(message: Message, settings: Settings) -> bool:
    """Return whether a message sender is the configured super-admin."""
    return bool(message.from_user and message.from_user.id == settings.super_admin_id)
