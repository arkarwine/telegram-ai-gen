"""Subprocess supervision for generated Telegram bots."""

from __future__ import annotations

import asyncio
import os
import shutil
import signal
from datetime import datetime, timezone

from pyrogram import Client

from builder.config import Settings
from builder.db import RegistryDB
from builder.logging_utils import configure_rotating_logger
from builder.renderer import BotRenderer


class ProcessManager:
    """Launch, stop, restart, and monitor generated bot subprocesses."""

    def __init__(self, db: RegistryDB, settings: Settings, app: Client | None = None) -> None:
        """Keep explicit dependencies and initialize supervisor state."""
        self.db = db
        self.settings = settings
        self.app = app
        self.processes: dict[str, asyncio.subprocess.Process] = {}
        self.monitor_tasks: dict[str, asyncio.Task[None]] = {}
        self.expected_stops: set[str] = set()
        self.started_at: dict[str, datetime] = {}
        self.renderer = BotRenderer(settings.project_root, settings.bots_data_dir)
        self.logger = configure_rotating_logger("builder.process_manager", settings.logs_dir / "builder.log")

    async def start_bot(self, bot_id: str) -> bool:
        """Start a generated bot subprocess and mark it running."""
        existing = self.processes.get(bot_id)
        if existing and existing.returncode is None:
            await self.db.update_bot_status(bot_id, "running", existing.pid)
            return True

        bot = await self.db.get_bot(bot_id)
        if bot is None:
            return False

        try:
            rendered = self.renderer.render(bot_id, bot["dsl_config"])
            env = self._child_environment()
            process = await asyncio.create_subprocess_exec(
                *rendered.command,
                cwd=str(self.settings.project_root),
                env=env,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
            )
        except Exception:
            self.logger.exception("Failed to start bot %s", bot_id)
            await self.db.update_bot_status(bot_id, "error", None)
            await self._notify_owner(
                int(bot["owner_id"]),
                f"Your bot {bot_id} could not be started. Check the builder logs.",
            )
            return False

        self.processes[bot_id] = process
        self.started_at[bot_id] = datetime.now(timezone.utc)
        self.expected_stops.discard(bot_id)
        await self.db.update_bot_status(bot_id, "running", process.pid)
        self.monitor_tasks[bot_id] = asyncio.create_task(self._monitor(bot_id, process))
        return True

    async def stop_bot(self, bot_id: str) -> bool:
        """Stop a generated bot subprocess and mark it stopped."""
        self.expected_stops.add(bot_id)
        process = self.processes.get(bot_id)
        if process and process.returncode is None:
            await self._terminate_process(process)
            self.processes.pop(bot_id, None)
            self.started_at.pop(bot_id, None)
            await self.db.update_bot_status(bot_id, "stopped", None)
            return True

        bot = await self.db.get_bot(bot_id)
        pid = int(bot["pid"]) if bot and bot.get("pid") else None
        if pid:
            try:
                os.kill(pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
            except Exception:
                self.logger.exception("Failed to send SIGTERM to bot %s pid %s", bot_id, pid)
        await self.db.update_bot_status(bot_id, "stopped", None)
        self.started_at.pop(bot_id, None)
        return bot is not None

    async def restart_bot(self, bot_id: str) -> bool:
        """Stop and then start a generated bot."""
        bot = await self.db.get_bot(bot_id)
        if bot is None:
            return False
        await self.stop_bot(bot_id)
        return await self.start_bot(bot_id)

    async def relaunch_running_bots(self) -> None:
        """Relaunch bots that were marked running before builder startup."""
        bots = await self.db.list_running_bots()
        for bot in bots:
            bot_id = str(bot["id"])
            await self.db.update_bot_status(bot_id, "stopped", None)
            started = await self.start_bot(bot_id)
            if not started:
                self.logger.error("Could not relaunch bot %s", bot_id)

    async def stop_all(self) -> None:
        """Stop all subprocesses owned by this builder instance."""
        bot_ids = list(self.processes.keys())
        await asyncio.gather(*(self.stop_bot(bot_id) for bot_id in bot_ids), return_exceptions=True)
        for task in self.monitor_tasks.values():
            if not task.done():
                task.cancel()
        await asyncio.gather(*self.monitor_tasks.values(), return_exceptions=True)
        self.monitor_tasks.clear()

    async def delete_bot_data(self, bot_id: str) -> None:
        """Remove per-bot runtime files after a registry delete."""
        bot_dir = (self.settings.bots_data_dir / bot_id).resolve()
        data_root = self.settings.bots_data_dir.resolve()
        if data_root == bot_dir or data_root not in bot_dir.parents:
            raise ValueError("Refusing to delete a path outside bots_data.")
        await asyncio.to_thread(shutil.rmtree, bot_dir, True)

    def running_count(self) -> int:
        """Return the number of live child processes tracked by this supervisor."""
        return sum(1 for process in self.processes.values() if process.returncode is None)

    def uptime_text(self, bot_id: str) -> str:
        """Return a human-readable uptime string for a tracked process."""
        started = self.started_at.get(bot_id)
        process = self.processes.get(bot_id)
        if started is None or process is None or process.returncode is not None:
            return "not running"
        seconds = int((datetime.now(timezone.utc) - started).total_seconds())
        hours, remainder = divmod(seconds, 3600)
        minutes, seconds = divmod(remainder, 60)
        if hours:
            return f"{hours}h {minutes}m {seconds}s"
        if minutes:
            return f"{minutes}m {seconds}s"
        return f"{seconds}s"

    async def _monitor(self, bot_id: str, process: asyncio.subprocess.Process) -> None:
        """Wait for a child process and update status on unexpected exit."""
        return_code = await process.wait()
        self.processes.pop(bot_id, None)
        self.started_at.pop(bot_id, None)
        if bot_id in self.expected_stops:
            self.expected_stops.discard(bot_id)
            await self.db.update_bot_status(bot_id, "stopped", None)
            return

        await self.db.update_bot_status(bot_id, "error", None)
        self.logger.error("Bot %s exited unexpectedly with code %s", bot_id, return_code)
        bot = await self.db.get_bot(bot_id)
        if bot:
            await self._notify_owner(
                int(bot["owner_id"]),
                f"Your bot {bot_id} stopped unexpectedly. The builder marked it as error.",
            )

    async def _terminate_process(self, process: asyncio.subprocess.Process) -> None:
        """Terminate a subprocess gracefully and kill it after a timeout."""
        if process.returncode is not None:
            return
        process.terminate()
        try:
            await asyncio.wait_for(process.wait(), timeout=12)
        except asyncio.TimeoutError:
            process.kill()
            await process.wait()

    async def _notify_owner(self, owner_id: int, text: str) -> None:
        """Send a clean owner notification if the builder client is running."""
        if self.app is None:
            return
        try:
            await self.app.send_message(owner_id, text)
        except Exception:
            self.logger.exception("Failed to notify owner %s", owner_id)

    def _child_environment(self) -> dict[str, str]:
        """Build a sanitized environment for generated bot subprocesses."""
        env = os.environ.copy()
        root = str(self.settings.project_root)
        env["PYTHONPATH"] = root + os.pathsep + env.get("PYTHONPATH", "")
        env["DB_PATH"] = str(self.settings.db_path)
        env["BOTS_DATA_DIR"] = str(self.settings.bots_data_dir)
        env["LOGS_DIR"] = str(self.settings.logs_dir)
        env["SESSIONS_DIR"] = str(self.settings.sessions_dir)
        env["TELEGRAM_API_ID"] = str(self.settings.telegram_api_id)
        env["TELEGRAM_API_HASH"] = self.settings.telegram_api_hash
        env.pop("BUILDER_BOT_TOKEN", None)
        env.pop("GEMINI_API_KEY", None)
        return env
