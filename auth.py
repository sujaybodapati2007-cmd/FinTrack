"""Authentication, password hashing, and session management."""

from __future__ import annotations

import hashlib
import hmac
import re
import secrets
import sqlite3
from datetime import datetime, timedelta, timezone

from backend.config import SESSION_TTL_SECONDS, get_session_secret
from backend.db import get_default_workspace_user_id

EMAIL_REGEX = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
PBKDF2_ITERATIONS = 200_000


class AuthError(Exception):
    """Base error for authentication failures."""

    def __init__(self, message: str, status_code: int = 400) -> None:
        super().__init__(message)
        self.message = message
        self.status_code = status_code


def hash_password(password: str) -> str:
    """Hash a plaintext password using PBKDF2-HMAC-SHA256 with a random salt."""
    salt = secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac(
        "sha256",
        password.encode("utf-8"),
        salt.encode("utf-8"),
        PBKDF2_ITERATIONS,
    ).hex()
    return f"pbkdf2_sha256${PBKDF2_ITERATIONS}${salt}${digest}"


def verify_password(password: str, stored_hash: str | None) -> bool:
    """Verify a plaintext password against a stored PBKDF2 hash."""
    if not stored_hash:
        return False
    parts = stored_hash.split("$")
    if len(parts) != 4 or parts[0] != "pbkdf2_sha256":
        return False
    try:
        iterations = int(parts[1])
    except ValueError:
        return False
    salt = parts[2]
    expected_digest = parts[3]
    actual_digest = hashlib.pbkdf2_hmac(
        "sha256",
        password.encode("utf-8"),
        salt.encode("utf-8"),
        iterations,
    ).hex()
    return hmac.compare_digest(actual_digest, expected_digest)


def hash_token(raw_token: str) -> str:
    """Derive a keyed SHA-256 hash of a session token for database storage."""
    secret = get_session_secret().encode("utf-8")
    return hmac.new(secret, raw_token.encode("utf-8"), hashlib.sha256).hexdigest()


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def create_session(conn: sqlite3.Connection, user_id: int) -> tuple[str, str]:
    """Create a new persisted session for a user and return (raw_token, expires_at_iso)."""
    raw_token = secrets.token_urlsafe(32)
    token_hash = hash_token(raw_token)
    expires_at = (_utc_now() + timedelta(seconds=SESSION_TTL_SECONDS)).isoformat()
    conn.execute(
        """
        INSERT INTO sessions (user_id, token_hash, expires_at)
        VALUES (?, ?, ?)
        """,
        (user_id, token_hash, expires_at),
    )
    return raw_token, expires_at


def delete_session(conn: sqlite3.Connection, raw_token: str | None) -> None:
    """Invalidate a session token if present."""
    if not raw_token:
        return
    conn.execute("DELETE FROM sessions WHERE token_hash = ?", (hash_token(raw_token),))


def _serialize_user(row: sqlite3.Row) -> dict:
    return {
        "id": int(row["id"]),
        "name": row["name"],
        "email": row["email"],
        "isDefaultWorkspace": bool(row["is_workspace_default"]),
    }


def resolve_user(conn: sqlite3.Connection, raw_token: str | None) -> dict:
    """Resolve the active user from a session token, falling back to default workspace."""
    if raw_token:
        token_hash = hash_token(raw_token)
        row = conn.execute(
            """
            SELECT u.id, u.name, u.email, u.is_workspace_default, s.expires_at
            FROM sessions s
            JOIN users u ON u.id = s.user_id
            WHERE s.token_hash = ?
            """,
            (token_hash,),
        ).fetchone()
        if row is not None:
            try:
                expires_at = datetime.fromisoformat(row["expires_at"])
                if expires_at.tzinfo is None:
                    expires_at = expires_at.replace(tzinfo=timezone.utc)
                if expires_at > _utc_now():
                    return _serialize_user(row)
            except ValueError:
                pass
            conn.execute("DELETE FROM sessions WHERE token_hash = ?", (token_hash,))

    default_id = get_default_workspace_user_id(conn)
    row = conn.execute(
        "SELECT id, name, email, is_workspace_default FROM users WHERE id = ?",
        (default_id,),
    ).fetchone()
    return _serialize_user(row)


def register_user(conn: sqlite3.Connection, name: str, email: str, password: str) -> dict:
    """Register a new user account and return its serialized representation."""
    clean_name = " ".join(str(name).strip().split())
    clean_email = str(email).strip().lower()
    raw_password = str(password)

    if not clean_name or len(clean_name) > 80:
        raise AuthError("Name is required and must be 80 characters or fewer.", 400)
    if not EMAIL_REGEX.match(clean_email) or len(clean_email) > 160:
        raise AuthError("Please provide a valid email address.", 400)
    if len(raw_password) < 6:
        raise AuthError("Password must be at least 6 characters long.", 400)

    existing = conn.execute(
        "SELECT id FROM users WHERE email = ?", (clean_email,)
    ).fetchone()
    if existing is not None:
        raise AuthError("An account with this email already exists.", 409)

    pw_hash = hash_password(raw_password)
    cursor = conn.execute(
        """
        INSERT INTO users (name, email, password_hash, is_workspace_default)
        VALUES (?, ?, ?, 0)
        """,
        (clean_name, clean_email, pw_hash),
    )
    row = conn.execute(
        "SELECT id, name, email, is_workspace_default FROM users WHERE id = ?",
        (cursor.lastrowid,),
    ).fetchone()
    return _serialize_user(row)


def authenticate_user(conn: sqlite3.Connection, email: str, password: str) -> dict:
    """Authenticate an existing user by email and password."""
    clean_email = str(email).strip().lower()
    raw_password = str(password)

    if not clean_email or not raw_password:
        raise AuthError("Email and password are required.", 400)

    row = conn.execute(
        """
        SELECT id, name, email, password_hash, is_workspace_default
        FROM users
        WHERE email = ? AND is_workspace_default = 0
        """,
        (clean_email,),
    ).fetchone()

    if row is None or not verify_password(raw_password, row["password_hash"]):
        raise AuthError("Invalid email or password.", 401)

    return _serialize_user(row)
