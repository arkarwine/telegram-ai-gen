# Telegram Bot Builder Engine

Production-oriented Telegram bot builder written in Python with kurigram/Pyrogram, SQLite, and Gemini DSL generation.

One master builder bot lets Telegram users create, deploy, edit, stop, start, delete, and inspect their own bots. Each generated bot runs as a separate Python subprocess supervised by the builder. The generated bots never receive Python code from Gemini; they only load validated DSL JSON from `registry.db`.

## Features

- Public-facing builder bot with `/create` guided wizard.
- Natural-language bot edits through Gemini using `/edit <bot_id>`.
- SQLite registry for users, bots, bot users, wizard state, and edit sessions.
- Separate polling subprocess for each generated bot.
- Auto-relaunch of bots that were running before builder restart.
- DSL validation before every deploy or edit.
- Commands, inline keyboards, callback handlers, conversation flows, inline query answers, polls/quizzes, scheduled messages, rate limiting, and unknown-command responses.
- Rotating file logs for the builder and each generated bot.
- Ubuntu/systemd deployment without Docker or a web interface.

## Requirements

- Python 3.11 or newer.
- A Telegram bot token for the builder bot from @BotFather.
- Telegram API ID and API hash from `https://my.telegram.org`.
- A Google Gemini API key.
- Ubuntu for the provided systemd setup script.

Install Python packages:

```bash
python3.11 -m venv venv
source venv/bin/activate
pip install -r requirements.txt
```

## Configuration

Copy the example env file and fill real values:

```bash
cp .env.example .env
```

Required variables:

```bash
BUILDER_BOT_TOKEN=your_builder_bot_token_here
TELEGRAM_API_ID=your_telegram_api_id_here
TELEGRAM_API_HASH=your_telegram_api_hash_here
GEMINI_API_KEY=your_gemini_api_key_here
GEMINI_MODEL=gemini-2.0-flash-lite
SUPER_ADMIN_ID=your_telegram_user_id
DB_PATH=./registry.db
BOTS_DATA_DIR=./bots_data
LOGS_DIR=./logs
SESSIONS_DIR=./sessions
```

`TELEGRAM_API_ID` and `TELEGRAM_API_HASH` are required because kurigram/Pyrogram uses Telegram MTProto sessions even when authenticating as a bot.

## Local Run

Initialize the registry and run the builder:

```bash
python - <<'PY'
import asyncio
from pathlib import Path
from builder.db import RegistryDB

async def main():
    await RegistryDB(Path("registry.db")).initialize()

asyncio.run(main())
PY

python builder/main.py
```

The builder stores runtime files in:

- `registry.db`: shared registry.
- `bots_data/<bot_id>/state.db`: per-bot conversation state and submissions.
- `sessions/`: Pyrogram session files.
- `logs/builder.log` and `logs/bots/<bot_id>.log`: rotating logs.

## Builder Commands

- `/create`: start the guided wizard.
- `/mybots`: list your bots and their ids.
- `/start_bot <id>`: show a confirmation dialog and start a stopped bot.
- `/stop_bot <id>`: show a confirmation dialog and stop a running bot.
- `/delete_bot <id>`: show a confirmation dialog and delete a bot plus runtime data.
- `/edit <id>`: enter natural-language refinement mode for a bot.
- `/stats <id>`: show status, PID, uptime, messages, and active users.
- `/config <id>`: show the current validated DSL JSON.
- `/admin`: super-admin aggregate panel.
- `/admin_bots`: super-admin bot inventory.

## Generated Bot Behavior

Generated bots load their token and DSL from `registry.db` at startup. The runtime dynamically registers handlers based on the DSL:

- Commands respond with text or supported media.
- Inline buttons support callback, URL, switch-inline, and copy-style alert actions.
- Callback handlers match regex patterns against callback data.
- Conversation flows persist active user step state in the per-bot SQLite database.
- Inline queries return configured article-style results.
- Poll and quiz commands are sent with Telegram's poll API.
- Scheduled messages use a five-field cron expression and a manual async scheduler.
- Rate limits are enforced per user per minute in memory.

Generated bots never modify their own DSL. Only the builder writes DSL updates after Gemini output passes validation.

## Gemini Role

Gemini is used in two places:

1. Completing wizard answers into DSL JSON.
2. Applying natural-language edits to existing DSL JSON.

The builder strips bot tokens from Gemini prompts. The model is instructed to return only JSON, and the result is retried up to three times when validation fails. Invalid DSL is never deployed.

This project uses Google's current `google-genai` Python SDK. `TgCrypto` is included as a Pyrogram speedup dependency.

## Ubuntu Setup

From the project root on the target server:

```bash
sudo ./setup.sh
```

The script:

1. Creates the `botbuilder` system user if needed.
2. Copies the project to `/opt/bot_builder`.
3. Creates a Python virtual environment.
4. Installs `requirements.txt`.
5. Creates `bots_data/`, `logs/`, and `sessions/`.
6. Initializes `/opt/bot_builder/registry.db`.
7. Installs and enables `bot_builder.service`.

After the script finishes:

```bash
sudo nano /opt/bot_builder/.env
sudo systemctl start bot_builder
journalctl -u bot_builder -f
```

## Service File

The included `bot_builder.service` runs only the builder bot under systemd. Generated bots are child subprocesses supervised by the builder:

```ini
[Service]
User=botbuilder
WorkingDirectory=/opt/bot_builder
EnvironmentFile=/opt/bot_builder/.env
ExecStart=/opt/bot_builder/venv/bin/python builder/main.py
Restart=on-failure
KillMode=process
```

## Security Notes

- Bot tokens are stored only in SQLite and are never logged.
- Bot tokens are never sent to Gemini.
- DSL validation rejects command names outside Telegram limits, unsupported response types, invalid regex patterns, invalid quiz answers, invalid cron expressions, missing keyboard references, and executable-looking content.
- Child bot processes receive registry/API runtime configuration but do not receive the builder bot token through the supervisor environment.
- Deleting bot data is constrained to the configured `bots_data/` directory.

## Project Layout

```text
builder/
  main.py
  config.py
  db.py
  wizard.py
  refiner.py
  dsl.py
  renderer.py
  process_manager.py
  handlers/
    create.py
    manage.py
    admin.py
bot_template/
  bot_runner.py
  feature_handlers/
    responses.py
    conversations.py
    scheduling.py
bots_data/
registry.db
requirements.txt
.env.example
bot_builder.service
setup.sh
```
