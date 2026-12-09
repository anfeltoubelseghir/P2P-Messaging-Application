"""Local user registration and login (SQLite + bcrypt)."""

import os
import re
import sqlite3
from contextlib import closing
from pathlib import Path

import bcrypt

# The location can be overridden (used by the unit tests).
DATABASE = Path(os.environ.get(
    "P2P_DB_PATH", Path(__file__).resolve().parent / "users.db"))

MIN_PASSWORD_LENGTH = 8
MAX_PASSWORD_BYTES = 72          # bcrypt limit (bcrypt 5.x raises above it)
EMAIL_PATTERN = re.compile(r"^[A-Za-z0-9._%+\-]+@[A-Za-z0-9\-]+(\.[A-Za-z0-9\-]+)+$")


def _connect():
    return sqlite3.connect(DATABASE)


def initialize_database():
    """Create the users table if it does not exist."""
    with closing(_connect()) as connection:
        with connection:
            connection.execute("""
                CREATE TABLE IF NOT EXISTS users (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    email TEXT UNIQUE NOT NULL,
                    password_hash BLOB NOT NULL,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                )
            """)


def is_valid_email(email):
    return bool(EMAIL_PATTERN.match(email))


def register_user(email, password):
    """Register a new user. Returns (ok, message)."""
    email = email.strip().lower()

    if not email or not password:
        return False, "Email and password are required."

    if not is_valid_email(email):
        return False, "Enter a valid email address."

    if len(password) < MIN_PASSWORD_LENGTH:
        return False, f"Password must contain at least {MIN_PASSWORD_LENGTH} characters."

    password_bytes = password.encode("utf-8")
    if len(password_bytes) > MAX_PASSWORD_BYTES:
        return False, f"Password is too long (max {MAX_PASSWORD_BYTES} bytes)."

    password_hash = bcrypt.hashpw(password_bytes, bcrypt.gensalt())

    try:
        initialize_database()
        with closing(_connect()) as connection:
            with connection:
                connection.execute(
                    "INSERT INTO users (email, password_hash) VALUES (?, ?)",
                    (email, password_hash))
        return True, "Registration successful!"

    except sqlite3.IntegrityError:
        return False, "This email is already registered."

    except sqlite3.Error as error:
        return False, f"Database error: {error}"


def login_user(email, password):
    """Verify credentials. Returns True/False."""
    email = email.strip().lower()
    password_bytes = password.encode("utf-8")

    if len(password_bytes) > MAX_PASSWORD_BYTES:
        return False

    try:
        initialize_database()
        with closing(_connect()) as connection:
            row = connection.execute(
                "SELECT password_hash FROM users WHERE email = ?",
                (email,)).fetchone()
    except sqlite3.Error:
        return False

    if row is None:
        return False

    try:
        return bcrypt.checkpw(password_bytes, row[0])
    except ValueError:                     # corrupted hash
        return False
