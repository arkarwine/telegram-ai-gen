"""Render validated DSL into per-bot runtime launch artifacts."""

from __future__ import annotations

import json
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from builder.dsl import assert_valid_dsl


@dataclass(frozen=True)
class RenderedBot:
    """Filesystem artifacts and command needed to run a generated bot."""

    bot_id: str
    bot_dir: Path
    launcher_path: Path
    manifest_path: Path
    command: list[str]


class BotRenderer:
    """Render a bot DSL into launchable files for the generic runtime."""

    def __init__(self, project_root: Path, bots_data_dir: Path) -> None:
        """Store base paths used during rendering."""
        self.project_root = project_root
        self.bots_data_dir = bots_data_dir

    def render(self, bot_id: str, dsl_config: dict[str, Any]) -> RenderedBot:
        """Validate DSL and write per-bot launcher and manifest files."""
        dsl = assert_valid_dsl(dsl_config)
        bot_dir = self.bots_data_dir / bot_id
        bot_dir.mkdir(parents=True, exist_ok=True)

        manifest_path = bot_dir / "manifest.json"
        manifest_path.write_text(
            json.dumps(_manifest(bot_id, dsl), indent=2, ensure_ascii=True),
            encoding="utf-8",
        )

        launcher_path = bot_dir / "run_bot.py"
        launcher_path.write_text(_launcher_source(bot_id), encoding="utf-8")

        return RenderedBot(
            bot_id=bot_id,
            bot_dir=bot_dir,
            launcher_path=launcher_path,
            manifest_path=manifest_path,
            command=[sys.executable, str(launcher_path)],
        )


def _manifest(bot_id: str, dsl: dict[str, Any]) -> dict[str, Any]:
    """Build a token-free manifest describing rendered bot features."""
    return {
        "bot_id": bot_id,
        "runtime": "bot_template.bot_runner",
        "meta": dsl.get("meta", {}),
        "commands": [command.get("command") for command in dsl.get("commands", [])],
        "conversation_flows": [
            flow.get("trigger_command") for flow in dsl.get("conversation_flows", [])
        ],
        "polls": [poll.get("trigger_command") for poll in dsl.get("polls", [])],
        "inline_query_enabled": bool(dsl.get("inline_query", {}).get("enabled", False)),
        "scheduled_message_count": len(dsl.get("scheduled_messages", [])),
    }


def _launcher_source(bot_id: str) -> str:
    """Return Python source for a minimal generated bot launcher."""
    return (
        '"""Generated launcher for one Telegram bot."""\n\n'
        "from __future__ import annotations\n\n"
        "import asyncio\n\n"
        "from bot_template.bot_runner import run_bot\n\n\n"
        'if __name__ == "__main__":\n'
        f"    asyncio.run(run_bot({json.dumps(bot_id)}))\n"
    )
