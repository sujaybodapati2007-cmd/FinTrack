"""Configuration settings for the FinTrack Smart Expense Tracker backend."""

from __future__ import annotations

import os
import secrets
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
FRONTEND_DIR = BASE_DIR / "frontend"
DATA_DIR = Path(os.environ.get("FINTRACK_DATA_DIR", BASE_DIR / "data"))
DB_PATH = Path(os.environ.get("FINTRACK_DB_PATH", DATA_DIR / "fintrack.db"))
SECRET_PATH = DATA_DIR / ".session_secret"

HOST = os.environ.get("FINTRACK_HOST", "127.0.0.1")
PORT = int(os.environ.get("FINTRACK_PORT", "8000"))

SESSION_COOKIE_NAME = "fintrack_session"
SESSION_TTL_SECONDS = 60 * 60 * 24 * 14  # 14 days

ALLOWED_STATIC_FILES = {"index.html", "style.css", "action.js"}


def get_session_secret() -> str:
    """Return a persistent secret key for signing/verifying tokens."""
    env_secret = os.environ.get("FINTRACK_SECRET")
    if env_secret:
        return env_secret

    DATA_DIR.mkdir(parents=True, exist_ok=True)
    if SECRET_PATH.exists():
        stored = SECRET_PATH.read_text(encoding="utf-8").strip()
        if stored:
            return stored

    generated = secrets.token_hex(32)
    SECRET_PATH.write_text(generated, encoding="utf-8")
    try:
        os.chmod(SECRET_PATH, 0o600)
    except OSError:
        pass
    return generated
