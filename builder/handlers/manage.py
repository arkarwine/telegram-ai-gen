"""Handlers for owner bot management and natural-language edits."""

from __future__ import annotations

import json
import logging
from typing import Any

from pyrogram import Client, StopPropagation, filters
from pyrogram.handlers import CallbackQueryHandler, MessageHandler
from pyrogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message, User

from builder.db import RegistryDB
from builder.process_manager import ProcessManager
from builder.refiner import DSLGenerationError, GeminiDSLService
from builder.wizard import CreateWizard


def register_manage_handlers(
    app: Client,
    db: RegistryDB,
    wizard: CreateWizard,
    refiner: GeminiDSLService,
    process_manager: ProcessManager,
    logger: logging.Logger,
) -> None:
    """Register owner management handlers on the builder client."""

    async def mybots(_: Client, message: Message) -> None:
        """List bots owned by the caller."""
        try:
            user = message.from_user
            if user is None:
                return
            await _upsert_user(db, user)
            bots = await db.list_user_bots(user.id)
            if not bots:
                await message.reply_text("You do not have any bots yet. Send /create to build one.")
            else:
                await message.reply_text(_format_bot_list(bots))
        except Exception:
            logger.exception("Unhandled error in /mybots")
            await message.reply_text("I could not list your bots right now.")
        raise StopPropagation

    async def start_bot_command(_: Client, message: Message) -> None:
        """Ask for confirmation before starting a bot."""
        await _confirm_command(db, message, "start", "Start this bot?", logger)
        raise StopPropagation

    async def stop_bot_command(_: Client, message: Message) -> None:
        """Ask for confirmation before stopping a bot."""
        await _confirm_command(db, message, "stop", "Stop this bot?", logger)
        raise StopPropagation

    async def delete_bot_command(_: Client, message: Message) -> None:
        """Ask for confirmation before deleting a bot."""
        await _confirm_command(db, message, "delete", "Permanently delete this bot and its data?", logger)
        raise StopPropagation

    async def stats_command(_: Client, message: Message) -> None:
        """Show runtime and usage statistics for a bot."""
        try:
            bot = await _get_owned_bot_from_message(db, message)
            if bot is None:
                return
            await message.reply_text(_format_stats(bot, process_manager.uptime_text(str(bot["id"]))))
        except Exception:
            logger.exception("Unhandled error in /stats")
            await message.reply_text("I could not load stats for that bot.")
        raise StopPropagation

    async def config_command(_: Client, message: Message) -> None:
        """Show the current raw DSL config for a bot."""
        try:
            bot = await _get_owned_bot_from_message(db, message)
            if bot is None:
                return
            formatted = json.dumps(bot["dsl_config"], indent=2, ensure_ascii=True)
            await _send_long(message, f"Current DSL config for {bot['id']}:\n{formatted}")
        except Exception:
            logger.exception("Unhandled error in /config")
            await message.reply_text("I could not load that bot config.")
        raise StopPropagation

    async def edit_command(_: Client, message: Message) -> None:
        """Enter natural-language refinement mode for a bot."""
        try:
            bot = await _get_owned_bot_from_message(db, message)
            if bot is None:
                return
            user = message.from_user
            if user is None:
                return
            await db.clear_wizard_state(user.id)
            await db.start_edit_session(user.id, str(bot["id"]))
            await message.reply_text(
                f"Editing {bot['display_name']} ({bot['id']}).\n\n"
                "Send the change in plain language, or /cancel to leave edit mode."
            )
        except Exception:
            logger.exception("Unhandled error in /edit")
            await message.reply_text("I could not open edit mode for that bot.")
        raise StopPropagation

    async def edit_text(_: Client, message: Message) -> None:
        """Apply natural-language edits when the user is in edit mode."""
        user = message.from_user
        if user is None or message.text is None:
            return
        if await wizard.is_active(user.id):
            return
        bot_id = await db.get_edit_session(user.id)
        if bot_id is None:
            return
        try:
            if message.text.strip().lower() == "/cancel":
                await db.clear_edit_session(user.id)
                await message.reply_text("Edit mode closed.")
            else:
                bot = await db.get_user_bot(user.id, bot_id)
                if bot is None:
                    await db.clear_edit_session(user.id)
                    await message.reply_text("I could not find that bot anymore, so edit mode is closed.")
                else:
                    await message.reply_text("Refining the DSL and validating the result...")
                    updated_dsl = await refiner.refine_dsl(bot["dsl_config"], message.text.strip())
                    display_name = str(updated_dsl.get("meta", {}).get("name") or bot["display_name"])
                    was_running = bot["status"] == "running"
                    await db.update_bot_dsl(bot_id, updated_dsl, display_name=display_name)
                    if was_running:
                        await process_manager.restart_bot(bot_id)
                    await db.clear_edit_session(user.id)
                    await message.reply_text(
                        f"Updated {display_name}. "
                        + ("It was restarted with the new config." if was_running else "Start it with /start_bot when ready.")
                    )
        except DSLGenerationError as exc:
            logger.warning("DSL refinement failed: %s", exc.errors)
            await message.reply_text(
                "I could not apply that change cleanly.\n\n"
                + "\n".join(f"- {error}" for error in exc.errors[:8])
                + "\n\nPlease rephrase the change, or send /cancel."
            )
        except Exception:
            logger.exception("Unhandled error during natural-language edit")
            await message.reply_text("Something went wrong while editing that bot. Please try again or send /cancel.")
        raise StopPropagation

    async def manage_callback(_: Client, query: CallbackQuery) -> None:
        """Handle start, stop, and delete confirmation callbacks."""
        try:
            await _handle_manage_callback(db, process_manager, query)
        except Exception:
            logger.exception("Unhandled management callback error")
            await query.answer("I could not complete that action.", show_alert=True)

    app.add_handler(MessageHandler(mybots, filters.private & filters.command("mybots")), group=0)
    app.add_handler(MessageHandler(start_bot_command, filters.private & filters.command("start_bot")), group=0)
    app.add_handler(MessageHandler(stop_bot_command, filters.private & filters.command("stop_bot")), group=0)
    app.add_handler(MessageHandler(delete_bot_command, filters.private & filters.command("delete_bot")), group=0)
    app.add_handler(MessageHandler(stats_command, filters.private & filters.command("stats")), group=0)
    app.add_handler(MessageHandler(config_command, filters.private & filters.command("config")), group=0)
    app.add_handler(MessageHandler(edit_command, filters.private & filters.command("edit")), group=0)
    app.add_handler(MessageHandler(edit_text, filters.private & filters.text), group=2)
    app.add_handler(CallbackQueryHandler(manage_callback, filters.regex(r"^manage:(start|stop|delete):[^:]+:(yes|no)$")), group=0)


async def _confirm_command(
    db: RegistryDB,
    message: Message,
    action: str,
    prompt: str,
    logger: logging.Logger,
) -> None:
    """Load the target bot and send an inline confirmation prompt."""
    try:
        bot = await _get_owned_bot_from_message(db, message)
        if bot is None:
            return
        await message.reply_text(
            f"{prompt}\n\n{bot['display_name']} ({bot['id']})",
            reply_markup=_confirm_keyboard(action, str(bot["id"])),
        )
    except Exception:
        logger.exception("Unhandled error in /%s_bot", action)
        await message.reply_text("I could not prepare that action.")


async def _handle_manage_callback(
    db: RegistryDB,
    process_manager: ProcessManager,
    query: CallbackQuery,
) -> None:
    """Authorize and execute a management callback."""
    if query.from_user is None or query.data is None:
        await query.answer("Invalid action.", show_alert=True)
        return
    _, action, bot_id, decision = query.data.split(":", 3)
    bot = await db.get_user_bot(query.from_user.id, bot_id)
    if bot is None:
        await query.answer("That bot was not found.", show_alert=True)
        return
    if decision == "no":
        await query.answer("Cancelled.")
        if query.message:
            await query.message.edit_text("Cancelled.")
        return

    if action == "start":
        ok = await process_manager.start_bot(bot_id)
        text = "Bot started." if ok else "I could not start that bot."
    elif action == "stop":
        ok = await process_manager.stop_bot(bot_id)
        text = "Bot stopped." if ok else "I could not stop that bot."
    elif action == "delete":
        await process_manager.stop_bot(bot_id)
        deleted = await db.delete_bot(query.from_user.id, bot_id)
        if deleted:
            await process_manager.delete_bot_data(bot_id)
        text = "Bot deleted." if deleted else "I could not delete that bot."
    else:
        text = "Unknown action."

    await query.answer(text)
    if query.message:
        await query.message.edit_text(text)


async def _get_owned_bot_from_message(db: RegistryDB, message: Message) -> dict[str, Any] | None:
    """Read the bot id from a command message and verify ownership."""
    user = message.from_user
    if user is None:
        return None
    await _upsert_user(db, user)
    command = message.command or []
    if len(command) < 2:
        await message.reply_text("Please include a bot id. Example: /stats 00000000-0000-0000-0000-000000000000")
        return None
    bot_id = command[1].strip()
    bot = await db.get_user_bot(user.id, bot_id)
    if bot is None:
        await message.reply_text("I could not find a bot with that id in your account.")
        return None
    return bot


async def _upsert_user(db: RegistryDB, user: User) -> None:
    """Refresh a user row from a Pyrogram user object."""
    await db.upsert_user(user.id, user.username, user.first_name)


def _format_bot_list(bots: list[dict[str, Any]]) -> str:
    """Format the user's bot list for Telegram."""
    lines = ["Your bots:"]
    for bot in bots:
        username = f"@{bot['bot_username']}" if bot.get("bot_username") else "(username unknown)"
        lines.append(
            f"\n{bot['display_name']} {username}\n"
            f"id: {bot['id']}\n"
            f"status: {bot['status']} | messages: {bot['message_count']} | users: {bot['active_users']}"
        )
    return "\n".join(lines)


def _confirm_keyboard(action: str, bot_id: str) -> InlineKeyboardMarkup:
    """Build a yes/no inline keyboard for a management action."""
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton("Yes", callback_data=f"manage:{action}:{bot_id}:yes"),
                InlineKeyboardButton("No", callback_data=f"manage:{action}:{bot_id}:no"),
            ]
        ]
    )


def _format_stats(bot: dict[str, Any], uptime: str) -> str:
    """Format bot statistics for the owner."""
    return (
        f"Stats for {bot['display_name']} ({bot['id']}):\n\n"
        f"Status: {bot['status']}\n"
        f"PID: {bot['pid'] or 'none'}\n"
        f"Uptime: {uptime}\n"
        f"Messages: {bot['message_count']}\n"
        f"Active users: {bot['active_users']}\n"
        f"Updated: {bot['updated_at']}"
    )


async def _send_long(message: Message, text: str) -> None:
    """Send a long Telegram message in safe chunks."""
    chunk_size = 3900
    for start in range(0, len(text), chunk_size):
        await message.reply_text(text[start : start + chunk_size])
