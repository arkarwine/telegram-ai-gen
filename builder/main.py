"""Entry point for the public Telegram bot builder."""

from __future__ import annotations

import asyncio
import logging
import sys

from pyrogram import Client, idle
from pyrogram.types import BotCommand

from builder.config import Settings
from builder.db import RegistryDB
from builder.handlers.admin import register_admin_handlers
from builder.handlers.create import register_create_handlers
from builder.handlers.manage import register_manage_handlers
from builder.logging_utils import configure_rotating_logger
from builder.process_manager import ProcessManager
from builder.refiner import GeminiDSLService
from builder.wizard import CreateWizard


async def main() -> None:
    """Run the builder bot until interrupted."""
    settings = Settings.load()
    logger = configure_rotating_logger("builder", settings.logs_dir / "builder.log")

    missing = settings.validate_for_builder()
    if missing:
        logger.error("Missing required environment variables: %s", ", ".join(missing))
        print("Missing required environment variables: " + ", ".join(missing), file=sys.stderr)
        raise SystemExit(2)

    db = RegistryDB(settings.db_path)
    await db.initialize()

    app = Client(
        "builder",
        api_id=settings.telegram_api_id,
        api_hash=settings.telegram_api_hash,
        bot_token=settings.builder_bot_token,
        workdir=str(settings.sessions_dir),
    )
    process_manager = ProcessManager(db, settings, app)
    wizard = CreateWizard(db)
    refiner = GeminiDSLService(settings)

    register_create_handlers(app, db, wizard, refiner, process_manager, logger)
    register_manage_handlers(app, db, wizard, refiner, process_manager, logger)
    register_admin_handlers(app, db, settings, process_manager, logger)

    try:
        await app.start()
        await _set_builder_commands(app, logger)
        await process_manager.relaunch_running_bots()
        logger.info("Builder bot started")
        await idle()
    finally:
        logger.info("Builder bot shutting down")
        await process_manager.stop_all()
        if app.is_connected:
            await app.stop()


async def _set_builder_commands(app: Client, logger: logging.Logger) -> None:
    """Publish builder bot command menu entries."""
    commands = [
        BotCommand("create", "Create a new bot"),
        BotCommand("mybots", "List your bots"),
        BotCommand("start_bot", "Start one of your bots"),
        BotCommand("stop_bot", "Stop one of your bots"),
        BotCommand("delete_bot", "Delete one of your bots"),
        BotCommand("edit", "Edit a bot with natural language"),
        BotCommand("stats", "Show bot stats"),
        BotCommand("config", "Show raw bot DSL"),
        BotCommand("admin", "Super-admin panel"),
    ]
    try:
        await app.set_bot_commands(commands)
    except Exception:
        logger.exception("Failed to set builder command menu")


if __name__ == "__main__":
    asyncio.run(main())
