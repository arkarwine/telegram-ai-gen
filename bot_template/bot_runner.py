"""Runtime entry point for generated Telegram bots."""

from __future__ import annotations

import argparse
import asyncio
import logging
import re
from typing import Any

from pyrogram import Client, StopPropagation, filters, idle
from pyrogram.handlers import CallbackQueryHandler, InlineQueryHandler, MessageHandler
from pyrogram.types import (
    BotCommand,
    CallbackQuery,
    InlineQuery,
    InlineQueryResultArticle,
    InputTextMessageContent,
    Message,
)

from bot_template.feature_handlers.conversations import ConversationEngine, ConversationStore
from bot_template.feature_handlers.responses import send_response
from bot_template.feature_handlers.scheduling import create_schedule_tasks
from builder.config import Settings
from builder.db import RegistryDB
from builder.dsl import assert_valid_dsl
from builder.logging_utils import configure_rotating_logger


class RateLimiter:
    """In-memory per-user fixed-window rate limiter."""

    def __init__(self, limit_per_minute: int) -> None:
        """Initialize the limiter with a positive per-minute limit."""
        self.limit_per_minute = max(1, limit_per_minute)
        self.counters: dict[int, tuple[int, int]] = {}

    def allow(self, user_id: int) -> bool:
        """Return whether a user may perform another action this minute."""
        loop_minute = int(asyncio.get_running_loop().time() // 60)
        minute, count = self.counters.get(user_id, (loop_minute, 0))
        if minute != loop_minute:
            self.counters[user_id] = (loop_minute, 1)
            return True
        if count >= self.limit_per_minute:
            return False
        self.counters[user_id] = (minute, count + 1)
        return True


class GeneratedBotRuntime:
    """Register and execute handlers for one generated bot DSL."""

    def __init__(
        self,
        app: Client,
        db: RegistryDB,
        bot: dict[str, Any],
        dsl: dict[str, Any],
        conversation_engine: ConversationEngine,
        logger: logging.Logger,
    ) -> None:
        """Prepare indexed DSL structures used by handlers."""
        self.app = app
        self.db = db
        self.bot = bot
        self.bot_id = str(bot["id"])
        self.dsl = dsl
        self.conversation_engine = conversation_engine
        self.logger = logger
        settings = dsl.get("settings", {})
        self.rate_limiter = RateLimiter(int(settings.get("rate_limit_per_user_per_minute", 20)))
        self.command_responses = {
            str(command.get("command", "")).lstrip("/"): command
            for command in dsl.get("commands", [])
            if isinstance(command, dict)
        }
        self.polls_by_command = {
            str(poll.get("trigger_command", "")).lstrip("/"): poll
            for poll in dsl.get("polls", [])
            if isinstance(poll, dict)
        }

    def register_handlers(self) -> None:
        """Register all runtime handlers with Pyrogram."""
        known_commands = set(self.command_responses) | set(self.polls_by_command) | set(self.conversation_engine.flows)
        if known_commands:
            self.app.add_handler(
                MessageHandler(self._command_handler, filters.command(list(known_commands))),
                group=0,
            )
        self.app.add_handler(MessageHandler(self._conversation_handler, filters.all), group=1)
        self.app.add_handler(CallbackQueryHandler(self._callback_handler), group=2)
        if self.dsl.get("inline_query", {}).get("enabled", False):
            self.app.add_handler(InlineQueryHandler(self._inline_query_handler), group=3)
        self.app.add_handler(MessageHandler(self._unknown_command_handler, filters.text & filters.regex(r"^/")), group=4)
        self.app.add_handler(MessageHandler(self._activity_handler, filters.all), group=9)

    async def _command_handler(self, _: Client, message: Message) -> None:
        """Handle known commands, poll triggers, and flow triggers."""
        try:
            if not await self._prepare_message(message):
                raise StopPropagation
            command = _command_from_message(message)
            flow = self.conversation_engine.get_flow_for_command(command)
            if flow is not None:
                await self.conversation_engine.start_flow(message, flow)
            elif command in self.polls_by_command:
                await self._send_configured_poll(message, self.polls_by_command[command])
            elif command in self.command_responses:
                await send_response(self.app, message, self.command_responses[command].get("response", {}), self.dsl)
        except StopPropagation:
            raise
        except Exception:
            self.logger.exception("Command handler failed for bot %s", self.bot_id)
            await _safe_reply(message, "Something went wrong while handling that command.")
        raise StopPropagation

    async def _conversation_handler(self, _: Client, message: Message) -> None:
        """Handle messages belonging to active conversation flows."""
        consumed = False
        try:
            if message.from_user is None:
                return
            if await self.conversation_engine.store.get_state(message.from_user.id) is None:
                return
            if not await self._prepare_message(message):
                consumed = True
            else:
                consumed = await self.conversation_engine.handle_message(message)
        except Exception:
            self.logger.exception("Conversation handler failed for bot %s", self.bot_id)
            await _safe_reply(message, "Something went wrong in this conversation. Please try again.")
            consumed = True
        if consumed:
            raise StopPropagation

    async def _callback_handler(self, _: Client, query: CallbackQuery) -> None:
        """Handle callback buttons defined in the DSL."""
        try:
            if query.from_user:
                await self.db.record_bot_user_activity(self.bot_id, query.from_user.id)
                if not self.rate_limiter.allow(query.from_user.id):
                    await query.answer("Rate limit reached. Please slow down.", show_alert=True)
                    return
            data = query.data or ""
            if data.startswith("copy:"):
                await query.answer(data[5:] or "No text configured.", show_alert=True)
                return
            if data == "noop":
                await query.answer()
                return
            for handler in self.dsl.get("callback_handlers", []):
                pattern = str(handler.get("pattern") or "")
                if pattern and re.fullmatch(pattern, data):
                    await query.answer()
                    target: Message | int
                    if query.message:
                        target = query.message
                    elif query.from_user:
                        target = query.from_user.id
                    else:
                        return
                    await send_response(self.app, target, handler.get("response", {}), self.dsl)
                    return
            await query.answer("No action is configured for this button.")
        except Exception:
            self.logger.exception("Callback handler failed for bot %s", self.bot_id)
            await query.answer("Something went wrong.", show_alert=True)

    async def _inline_query_handler(self, _: Client, inline_query: InlineQuery) -> None:
        """Answer inline queries using configured DSL results."""
        try:
            if inline_query.from_user:
                await self.db.record_bot_user_activity(self.bot_id, inline_query.from_user.id)
                if not self.rate_limiter.allow(inline_query.from_user.id):
                    await inline_query.answer([], cache_time=0, is_personal=True)
                    return
            query_text = (inline_query.query or "").lower()
            results = []
            for index, result in enumerate(self.dsl.get("inline_query", {}).get("results", [])):
                keyword = result.get("trigger_keyword")
                if keyword and str(keyword).lower() not in query_text:
                    continue
                results.append(_inline_article_result(index, result))
            await inline_query.answer(results[:50], cache_time=0, is_personal=True)
        except Exception:
            self.logger.exception("Inline query handler failed for bot %s", self.bot_id)
            await inline_query.answer([], cache_time=0, is_personal=True)

    async def _unknown_command_handler(self, _: Client, message: Message) -> None:
        """Reply to unrecognized slash commands."""
        try:
            if not await self._prepare_message(message):
                raise StopPropagation
            unknown = str(self.dsl.get("settings", {}).get("unknown_command_response") or "Unknown command.")
            await message.reply_text(unknown)
        except StopPropagation:
            raise
        except Exception:
            self.logger.exception("Unknown-command handler failed for bot %s", self.bot_id)
            await _safe_reply(message, "Something went wrong while handling that command.")
        raise StopPropagation

    async def _activity_handler(self, _: Client, message: Message) -> None:
        """Record ordinary message activity not consumed by feature handlers."""
        try:
            if message.from_user and not await self._is_message_blocked(message):
                await self.db.record_bot_user_activity(self.bot_id, message.from_user.id)
        except Exception:
            self.logger.exception("Activity handler failed for bot %s", self.bot_id)

    async def _prepare_message(self, message: Message) -> bool:
        """Apply chat permissions, activity tracking, and rate limiting."""
        if await self._is_message_blocked(message):
            return False
        if message.from_user:
            await self.db.record_bot_user_activity(self.bot_id, message.from_user.id)
            if not self.rate_limiter.allow(message.from_user.id):
                await message.reply_text("Rate limit reached. Please slow down.")
                return False
        return True

    async def _is_message_blocked(self, message: Message) -> bool:
        """Return whether the DSL settings disallow the current chat."""
        settings = self.dsl.get("settings", {})
        chat_type = str(getattr(message.chat.type, "value", message.chat.type)).lower()
        if chat_type == "private" and not settings.get("allow_private", True):
            await _safe_reply(message, "This bot is not enabled in private chats.")
            return True
        if chat_type in {"group", "supergroup"} and not settings.get("allow_groups", False):
            await _safe_reply(message, "This bot is not enabled in groups.")
            return True
        if chat_type == "channel" and not settings.get("allow_channels", False):
            return True
        return False

    async def _send_configured_poll(self, message: Message, poll: dict[str, Any]) -> None:
        """Send a poll or quiz configured in the DSL."""
        await self.app.send_poll(
            chat_id=message.chat.id,
            question=str(poll.get("question") or "Poll"),
            options=[str(option) for option in poll.get("options", [])],
            is_anonymous=bool(poll.get("is_anonymous", True)),
            allows_multiple_answers=bool(poll.get("allows_multiple_answers", False)),
            type=str(poll.get("type") or "regular"),
            correct_option_id=poll.get("correct_option_id") if poll.get("type") == "quiz" else None,
            explanation=poll.get("explanation"),
            reply_to_message_id=message.id,
        )


async def run_bot(bot_id: str) -> None:
    """Load one bot from the registry and start polling."""
    settings = Settings.load()
    db = RegistryDB(settings.db_path)
    await db.initialize()
    bot = await db.get_bot(bot_id)
    if bot is None:
        raise RuntimeError(f"Bot {bot_id} is not registered.")
    dsl = assert_valid_dsl(bot["dsl_config"])

    bot_log_dir = settings.logs_dir / "bots"
    logger = configure_rotating_logger(f"bot.{bot_id}", bot_log_dir / f"{bot_id}.log")
    state_store = ConversationStore(settings.bots_data_dir / bot_id / "state.db")
    await state_store.initialize()
    conversation_engine = ConversationEngine(state_store, dsl.get("conversation_flows", []))

    session_dir = settings.sessions_dir / "generated"
    session_dir.mkdir(parents=True, exist_ok=True)
    app = Client(
        f"bot_{bot_id}",
        api_id=settings.telegram_api_id,
        api_hash=settings.telegram_api_hash,
        bot_token=str(bot["bot_token"]),
        workdir=str(session_dir),
    )
    runtime = GeneratedBotRuntime(app, db, bot, dsl, conversation_engine, logger)
    runtime.register_handlers()
    schedule_tasks: list[asyncio.Task[None]] = []

    try:
        await app.start()
        await _set_generated_commands(app, dsl, logger)
        schedule_tasks = create_schedule_tasks(app, db, bot, dsl, send_response, logger)
        logger.info("Generated bot %s started", bot_id)
        await idle()
    finally:
        for task in schedule_tasks:
            task.cancel()
        await asyncio.gather(*schedule_tasks, return_exceptions=True)
        logger.info("Generated bot %s stopping", bot_id)
        if app.is_connected:
            await app.stop()


async def _set_generated_commands(app: Client, dsl: dict[str, Any], logger: logging.Logger) -> None:
    """Publish Telegram command menu entries for a generated bot."""
    command_map: dict[str, str] = {}
    for command in dsl.get("commands", []):
        command_map[str(command.get("command", "")).lstrip("/")] = str(command.get("description") or "Run command")
    for flow in dsl.get("conversation_flows", []):
        command_map.setdefault(str(flow.get("trigger_command", "")).lstrip("/"), "Start conversation")
    for poll in dsl.get("polls", []):
        command_map.setdefault(str(poll.get("trigger_command", "")).lstrip("/"), "Run poll")
    commands = [BotCommand(command, description[:256]) for command, description in command_map.items() if command]
    try:
        await app.set_bot_commands(commands)
    except Exception:
        logger.exception("Failed to set generated bot command menu")


def _command_from_message(message: Message) -> str:
    """Extract a lowercase command name from a Pyrogram message."""
    if message.command:
        return str(message.command[0]).split("@", 1)[0].lstrip("/").lower()
    text = message.text or ""
    return text.split(maxsplit=1)[0].split("@", 1)[0].lstrip("/").lower()


def _inline_article_result(index: int, result: dict[str, Any]) -> InlineQueryResultArticle:
    """Build a reliable inline article result from DSL."""
    title = str(result.get("title") or "Result")
    description = str(result.get("description") or "")
    content = str(result.get("content") or title)
    return InlineQueryResultArticle(
        title=title,
        description=description,
        input_message_content=InputTextMessageContent(content),
        id=f"result-{index}",
    )


async def _safe_reply(message: Message, text: str) -> None:
    """Reply to a message while swallowing Telegram delivery errors."""
    try:
        await message.reply_text(text)
    except Exception:
        return


def parse_args() -> argparse.Namespace:
    """Parse command-line arguments for the generated bot runner."""
    parser = argparse.ArgumentParser(description="Run one generated Telegram bot.")
    parser.add_argument("--bot-id", required=True, help="UUID of the bot in registry.db")
    return parser.parse_args()


if __name__ == "__main__":
    arguments = parse_args()
    asyncio.run(run_bot(str(arguments.bot_id)))
