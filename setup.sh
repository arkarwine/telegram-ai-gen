#!/usr/bin/env bash
set -euo pipefail

SERVICE_USER="${SERVICE_USER:-botbuilder}"
TARGET_DIR="${TARGET_DIR:-/opt/bot_builder}"
SERVICE_FILE="${SERVICE_FILE:-/etc/systemd/system/bot_builder.service}"
SOURCE_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

if [[ "${EUID}" -ne 0 ]]; then
  echo "Please run this setup script as root."
  exit 1
fi

if ! id "${SERVICE_USER}" >/dev/null 2>&1; then
  useradd --system --create-home --shell /usr/sbin/nologin "${SERVICE_USER}"
fi

mkdir -p "${TARGET_DIR}"
shopt -s dotglob nullglob
for item in "${SOURCE_DIR}"/*; do
  name="$(basename "${item}")"
  case "${name}" in
    .git|.env|venv|__pycache__|registry.db|bots_data|logs|sessions)
      continue
      ;;
  esac
  rm -rf "${TARGET_DIR:?}/${name}"
  cp -a "${item}" "${TARGET_DIR}/"
done

if [[ ! -f "${TARGET_DIR}/.env" ]]; then
  cp "${TARGET_DIR}/.env.example" "${TARGET_DIR}/.env"
fi

PYTHON_BIN="${PYTHON_BIN:-python3.11}"
if ! command -v "${PYTHON_BIN}" >/dev/null 2>&1; then
  PYTHON_BIN="python3"
fi

"${PYTHON_BIN}" -m venv "${TARGET_DIR}/venv"
"${TARGET_DIR}/venv/bin/python" -m pip install --upgrade pip
"${TARGET_DIR}/venv/bin/python" -m pip install -r "${TARGET_DIR}/requirements.txt"

mkdir -p "${TARGET_DIR}/bots_data" "${TARGET_DIR}/logs" "${TARGET_DIR}/sessions"

(
cd "${TARGET_DIR}"
"${TARGET_DIR}/venv/bin/python" - <<PY
import asyncio
from pathlib import Path
from builder.db import RegistryDB

async def main() -> None:
    db = RegistryDB(Path("${TARGET_DIR}") / "registry.db")
    await db.initialize()

asyncio.run(main())
PY
)

cp "${TARGET_DIR}/bot_builder.service" "${SERVICE_FILE}"
chown -R "${SERVICE_USER}:${SERVICE_USER}" "${TARGET_DIR}"
chmod 640 "${TARGET_DIR}/.env"
chmod +x "${TARGET_DIR}/setup.sh"

systemctl daemon-reload
systemctl enable bot_builder.service

cat <<'NEXT_STEPS'
Setup complete.

Next steps:
1. Edit /opt/bot_builder/.env with real Telegram, Gemini, and admin values.
2. Start the service: systemctl start bot_builder
3. Watch logs: journalctl -u bot_builder -f
NEXT_STEPS
