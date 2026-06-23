"""Runtime configuration for the Telegram bot builder."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv


def _project_root() -> Path:
    """Return the repository root from the location of this module."""
    return Path(__file__).resolve().parent.parent


def _env_int(name: str, default: int = 0) -> int:
    """Read an integer environment variable with a safe default."""
    raw_value = os.getenv(name, "").strip()
    if not raw_value:
        return default
    try:
        return int(raw_value)
    except ValueError:
        return default


@dataclass(frozen=True)
class Settings:
    """Validated application settings loaded from environment variables."""

    project_root: Path
    builder_bot_token: str
    telegram_api_id: int
    telegram_api_hash: str
    gemini_api_key: str
    gemini_model: str
    super_admin_id: int
    db_path: Path
    bots_data_dir: Path
    logs_dir: Path
    sessions_dir: Path

    @classmethod
    def load(cls) -> "Settings":
        """Load settings from .env and the process environment."""
        root = _project_root()
        load_dotenv(root / ".env")

        db_path = Path(os.getenv("DB_PATH", root / "registry.db")).expanduser()
        bots_data_dir = Path(os.getenv("BOTS_DATA_DIR", root / "bots_data")).expanduser()
        logs_dir = Path(os.getenv("LOGS_DIR", root / "logs")).expanduser()
        sessions_dir = Path(os.getenv("SESSIONS_DIR", root / "sessions")).expanduser()

        settings = cls(
            project_root=root,
            builder_bot_token=os.getenv("BUILDER_BOT_TOKEN", "").strip(),
            telegram_api_id=_env_int("TELEGRAM_API_ID"),
            telegram_api_hash=os.getenv("TELEGRAM_API_HASH", "").strip(),
            gemini_api_key=os.getenv("GEMINI_API_KEY", "").strip(),
            gemini_model=os.getenv("GEMINI_MODEL", "gemini-2.0-flash-lite").strip()
            or "gemini-2.0-flash-lite",
            super_admin_id=_env_int("SUPER_ADMIN_ID"),
            db_path=db_path if db_path.is_absolute() else root / db_path,
            bots_data_dir=bots_data_dir
            if bots_data_dir.is_absolute()
            else root / bots_data_dir,
            logs_dir=logs_dir if logs_dir.is_absolute() else root / logs_dir,
            sessions_dir=sessions_dir
            if sessions_dir.is_absolute()
            else root / sessions_dir,
        )
        settings.ensure_directories()
        return settings

    def ensure_directories(self) -> None:
        """Create local runtime directories required by the service."""
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.bots_data_dir.mkdir(parents=True, exist_ok=True)
        self.logs_dir.mkdir(parents=True, exist_ok=True)
        self.sessions_dir.mkdir(parents=True, exist_ok=True)

    def validate_for_builder(self) -> list[str]:
        """Return missing critical settings for running the builder bot."""
        missing: list[str] = []
        if not self.builder_bot_token:
            missing.append("BUILDER_BOT_TOKEN")
        if not self.telegram_api_id:
            missing.append("TELEGRAM_API_ID")
        if not self.telegram_api_hash:
            missing.append("TELEGRAM_API_HASH")
        if not self.gemini_api_key:
            missing.append("GEMINI_API_KEY")
        if not self.super_admin_id:
            missing.append("SUPER_ADMIN_ID")
        return missing
