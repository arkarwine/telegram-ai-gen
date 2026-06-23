"""Create-bot wizard state machine for the builder bot."""

from __future__ import annotations

import asyncio
import json
import re
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Any

from builder.db import RegistryDB


TOKEN_RE = re.compile(r"^\d+:[A-Za-z0-9_-]{30,}$")


@dataclass(frozen=True)
class BotTokenInfo:
    """Public metadata returned by Telegram for a bot token."""

    username: str | None
    first_name: str | None


@dataclass(frozen=True)
class WizardEvent:
    """Result of handling one wizard message."""

    reply: str
    complete: bool = False
    answers: dict[str, Any] | None = None


class CreateWizard:
    """Manual finite-state machine for the /create flow."""

    def __init__(self, db: RegistryDB) -> None:
        """Keep the registry dependency explicit."""
        self.db = db

    async def start(self, telegram_id: int) -> str:
        """Start or restart the wizard for one user."""
        await self.db.clear_edit_session(telegram_id)
        await self.db.set_wizard_state(
            telegram_id,
            {"step": "token", "answers": {"commands": []}},
        )
        return (
            "Let's build a bot. Please send the API token you got from @BotFather.\n\n"
            "You can send /restart to start over or /cancel to leave the wizard."
        )

    async def is_active(self, telegram_id: int) -> bool:
        """Return whether the user has an active wizard session."""
        return await self.db.get_wizard_state(telegram_id) is not None

    async def cancel(self, telegram_id: int) -> str:
        """Cancel the user's active wizard."""
        await self.db.clear_wizard_state(telegram_id)
        return "Creation wizard cancelled."

    async def handle_message(self, telegram_id: int, text: str) -> WizardEvent:
        """Advance the wizard with a text message."""
        state = await self.db.get_wizard_state(telegram_id)
        if state is None:
            return WizardEvent("Send /create when you are ready to build a bot.")

        cleaned = text.strip()
        lowered = cleaned.lower()
        if lowered == "/cancel":
            await self.db.clear_wizard_state(telegram_id)
            return WizardEvent("Creation wizard cancelled.")
        if lowered == "/restart":
            return WizardEvent(await self.start(telegram_id))

        step = str(state.get("step"))
        answers: dict[str, Any] = dict(state.get("answers", {}))

        if step == "token":
            return await self._handle_token(telegram_id, cleaned, answers)
        if step == "name":
            return await self._store_text(telegram_id, answers, "name", cleaned, "purpose", _PURPOSE_PROMPT)
        if step == "purpose":
            return await self._store_text(telegram_id, answers, "purpose", cleaned, "commands", _COMMANDS_PROMPT)
        if step == "commands":
            return await self._handle_commands(telegram_id, cleaned, answers)
        if step == "keyboards":
            return await self._store_optional(telegram_id, answers, "keyboards", cleaned, "conversations", _CONVERSATIONS_PROMPT)
        if step == "conversations":
            return await self._store_optional(telegram_id, answers, "conversations", cleaned, "inline_mode", _INLINE_MODE_PROMPT)
        if step == "inline_mode":
            return await self._store_optional(telegram_id, answers, "inline_mode", cleaned, "polls", _POLLS_PROMPT)
        if step == "polls":
            return await self._store_optional(telegram_id, answers, "polls", cleaned, "scheduled_messages", _SCHEDULED_PROMPT)
        if step == "scheduled_messages":
            return await self._store_optional(telegram_id, answers, "scheduled_messages", cleaned, "groups", _GROUPS_PROMPT)
        if step == "groups":
            return await self._store_text(telegram_id, answers, "groups", cleaned, "language", _LANGUAGE_PROMPT)
        if step == "language":
            return await self._handle_language(telegram_id, cleaned, answers)
        if step == "confirm":
            return await self._handle_confirmation(telegram_id, cleaned, answers)

        await self.db.clear_wizard_state(telegram_id)
        return WizardEvent("The wizard state was invalid, so I reset it. Send /create to try again.")

    async def _handle_token(self, telegram_id: int, token: str, answers: dict[str, Any]) -> WizardEvent:
        """Validate and store a BotFather token."""
        if not TOKEN_RE.fullmatch(token):
            return WizardEvent("That does not look like a BotFather token. Please paste the full token.")
        if await self.db.token_exists(token):
            return WizardEvent("That token is already registered here. Send a different bot token.")
        try:
            token_info = await validate_bot_token(token)
        except ValueError as exc:
            return WizardEvent(str(exc))
        answers.update(
            {
                "bot_token": token,
                "bot_username": token_info.username,
                "bot_first_name": token_info.first_name,
            }
        )
        await self._save_step(telegram_id, "name", answers)
        suggested = token_info.first_name or token_info.username or "your bot"
        return WizardEvent(f"Token verified for {suggested}. What should I call your bot? (display name)")

    async def _handle_commands(self, telegram_id: int, text: str, answers: dict[str, Any]) -> WizardEvent:
        """Collect command definitions until the user sends /done."""
        commands = list(answers.get("commands", []))
        if text.lower() == "/done":
            if not commands:
                return WizardEvent("Add at least one command first, for example: /start - Welcome message")
            answers["commands"] = commands
            await self._save_step(telegram_id, "keyboards", answers)
            return WizardEvent(_KEYBOARDS_PROMPT)

        parsed = _parse_command_lines(text)
        if not parsed:
            return WizardEvent("I could not read those commands. Use lines like /start - Welcome message.")

        existing = {str(item["command"]) for item in commands}
        for item in parsed:
            if item["command"] in existing:
                return WizardEvent(f"/{item['command']} is already listed. Send another command or /done.")
            commands.append(item)
            existing.add(item["command"])
        answers["commands"] = commands
        await self._save_step(telegram_id, "commands", answers)
        return WizardEvent(f"Added {len(parsed)} command(s). Send another command or /done.")

    async def _handle_language(self, telegram_id: int, text: str, answers: dict[str, Any]) -> WizardEvent:
        """Store language preference and show the confirmation summary."""
        if not text:
            return WizardEvent("Please tell me the language, for example English, Arabic, or French.")
        answers["language"] = text
        await self._save_step(telegram_id, "confirm", answers)
        return WizardEvent(_summary(answers))

    async def _handle_confirmation(self, telegram_id: int, text: str, answers: dict[str, Any]) -> WizardEvent:
        """Return a completion event when the user confirms the summary."""
        lowered = text.lower()
        if lowered == "/confirm":
            await self.db.clear_wizard_state(telegram_id)
            return WizardEvent("Building your bot now.", complete=True, answers=answers)
        if lowered == "/restart":
            return WizardEvent(await self.start(telegram_id))
        return WizardEvent("Reply /confirm to build this bot, /restart to start over, or /cancel to exit.")

    async def _store_text(
        self,
        telegram_id: int,
        answers: dict[str, Any],
        key: str,
        text: str,
        next_step: str,
        prompt: str,
    ) -> WizardEvent:
        """Store a required text answer and advance to the next step."""
        if not text:
            return WizardEvent("Please send a non-empty answer.")
        answers[key] = text
        await self._save_step(telegram_id, next_step, answers)
        return WizardEvent(prompt)

    async def _store_optional(
        self,
        telegram_id: int,
        answers: dict[str, Any],
        key: str,
        text: str,
        next_step: str,
        prompt: str,
    ) -> WizardEvent:
        """Store an optional answer, accepting /skip as an empty value."""
        answers[key] = "" if text.lower() == "/skip" else text
        await self._save_step(telegram_id, next_step, answers)
        return WizardEvent(prompt)

    async def _save_step(self, telegram_id: int, step: str, answers: dict[str, Any]) -> None:
        """Persist the current FSM step and answer payload."""
        await self.db.set_wizard_state(telegram_id, {"step": step, "answers": answers})


async def validate_bot_token(token: str) -> BotTokenInfo:
    """Validate a Telegram bot token using the Bot API getMe endpoint."""
    if not TOKEN_RE.fullmatch(token):
        raise ValueError("That does not look like a valid BotFather token.")

    def _request() -> dict[str, Any]:
        url = f"https://api.telegram.org/bot{token}/getMe"
        request = urllib.request.Request(url, method="GET")
        with urllib.request.urlopen(request, timeout=12) as response:
            return json.loads(response.read().decode("utf-8"))

    try:
        payload = await asyncio.to_thread(_request)
    except urllib.error.HTTPError:
        raise ValueError("Telegram rejected that token. Please check it in @BotFather.") from None
    except urllib.error.URLError:
        raise ValueError("I could not reach Telegram to verify the token. Please try again.") from None
    except TimeoutError:
        raise ValueError("Telegram token verification timed out. Please try again.") from None

    if not payload.get("ok"):
        raise ValueError("Telegram rejected that token. Please check it in @BotFather.")
    result = payload.get("result", {})
    if not result.get("is_bot", False):
        raise ValueError("That token belongs to an account that is not a bot.")
    return BotTokenInfo(
        username=result.get("username"),
        first_name=result.get("first_name"),
    )


def _parse_command_lines(text: str) -> list[dict[str, str]]:
    """Parse one or more user-supplied command description lines."""
    parsed: list[dict[str, str]] = []
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        match = re.match(r"^/?([A-Za-z0-9_]{1,32})(?:\s*(?:-|:|\u2014)\s*(.*))?$", line)
        if not match:
            return []
        command = match.group(1).lower()
        if not re.fullmatch(r"[a-z0-9_]{1,32}", command):
            return []
        description = (match.group(2) or f"Run /{command}").strip()
        parsed.append({"command": command, "description": description})
    return parsed


def _summary(answers: dict[str, Any]) -> str:
    """Build a human-readable confirmation summary."""
    commands = answers.get("commands", [])
    command_lines = "\n".join(
        f"/{item['command']} - {item['description']}" for item in commands
    )
    username = answers.get("bot_username") or "unknown"
    option_status = {
        "Inline buttons": bool(answers.get("keyboards")),
        "Conversations": bool(answers.get("conversations")),
        "Inline mode": bool(answers.get("inline_mode")),
        "Polls/quizzes": bool(answers.get("polls")),
        "Scheduled messages": bool(answers.get("scheduled_messages")),
    }
    feature_lines = "\n".join(
        f"{name}: {'yes' if enabled else 'no'}" for name, enabled in option_status.items()
    )
    return (
        "Here is the bot I will build:\n\n"
        f"Bot: @{username}\n"
        f"Display name: {answers.get('name')}\n"
        f"Purpose: {answers.get('purpose')}\n"
        f"Commands:\n{command_lines}\n\n"
        f"{feature_lines}\n"
        f"Groups/channels: {answers.get('groups')}\n"
        f"Language: {answers.get('language')}\n\n"
        "Reply /confirm to build, /restart to start over, or /cancel to exit."
    )


_PURPOSE_PROMPT = "Describe what your bot does in 1-3 sentences."
_COMMANDS_PROMPT = "List commands one per line, like /start - Welcome message. Send /done when finished."
_KEYBOARDS_PROMPT = "Should any commands show inline buttons? Describe them or send /skip."
_CONVERSATIONS_PROMPT = "Should your bot collect information step by step, like a form? Describe it or send /skip."
_INLINE_MODE_PROMPT = "Should your bot respond to @mentions in other chats with inline results? Describe it or send /skip."
_POLLS_PROMPT = "Should your bot run polls or quizzes? Describe them or send /skip."
_SCHEDULED_PROMPT = "Should your bot send automatic messages on a schedule? Describe it or send /skip."
_GROUPS_PROMPT = "Should this bot work in groups, channels, or only private chats?"
_LANGUAGE_PROMPT = "What language should this bot reply in? For example: English, Arabic, or French."
