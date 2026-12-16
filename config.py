"""
config.py
=========

Central configuration for the Juniper Interface Error Portal.

Use case
--------
Every other module (Flask app factory, SSH layer, Google Sheets publisher)
reads its settings from ONE place: the `Config` class below. Values are
loaded from environment variables (optionally via a local `.env` file), so
no secret is ever hard-coded in source.

Security rules enforced here
----------------------------
* Passwords for the jumphost / Juniper devices are NOT read from config.
  They arrive per-request (portal form), from an SSH key file, or from a
  running SSH agent. This file only holds non-secret connection metadata.
* `SECRET_KEY` must be set in production; a random fallback is generated
  for development so sessions still work, but sessions will not survive a
  restart.
"""

import os
import secrets
from pathlib import Path

from dotenv import load_dotenv

# Project root = directory containing this file. Used to build absolute
# paths (database file, service-account JSON) independent of the CWD.
BASE_DIR = Path(__file__).resolve().parent

# Load `.env` if present. Existing OS environment variables take precedence
# (override=False), which is what you want in containers / CI.
load_dotenv(BASE_DIR / ".env", override=False)


def _env_bool(name: str, default: bool = False) -> bool:
    """
    Read an environment variable as a boolean.

    Accepts the usual truthy spellings ("1", "true", "yes", "on"),
    case-insensitive. Anything else (or unset) returns `default`.
    """
    value = os.getenv(name)
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def _env_int(name: str, default: int) -> int:
    """
    Read an environment variable as an integer, falling back to `default`
    if it is unset or not a valid integer (avoids crashing on a typo).
    """
    try:
        return int(os.getenv(name, default))
    except (TypeError, ValueError):
        return default


def normalize_database_url(raw_url: str | None, fallback: str) -> str:
    """
    Normalize `DATABASE_URL` for SQLAlchemy 2.0 + psycopg v3 on Render.

    Render and Heroku emit `postgres://...` or `postgresql://...` connection
    strings. SQLAlchemy 2.0 removed the legacy `postgres://` alias and defaults
    bare `postgresql://` to `psycopg2`. Rewriting both prefixes to
    `postgresql+psycopg://` ensures out-of-the-box compatibility with
    `psycopg[binary]` v3 while leaving `sqlite:///` or explicit driver URLs
    untouched.
    """
    url = (raw_url or "").strip()
    if not url:
        return fallback
    if url.startswith("postgres://"):
        return "postgresql+psycopg://" + url[len("postgres://"):]
    if url.startswith("postgresql://"):
        return "postgresql+psycopg://" + url[len("postgresql://"):]
    return url


class Config:
    """
    Base configuration shared by all environments.

    Flask reads UPPERCASE attributes of this class via
    `app.config.from_object(Config)`.
    """

    # ------------------------------------------------------------------
    # Flask core
    # ------------------------------------------------------------------
    # Signs session cookies and CSRF tokens. MUST be fixed in production.
    SECRET_KEY = os.getenv("FLASK_SECRET_KEY") or secrets.token_hex(32)

    # Cookie hardening. SESSION_COOKIE_SECURE should be True behind HTTPS.
    SESSION_COOKIE_HTTPONLY = True
    SESSION_COOKIE_SAMESITE = "Lax"
    SESSION_COOKIE_SECURE = _env_bool("SESSION_COOKIE_SECURE", False)

    # ------------------------------------------------------------------
    # Database
    # ------------------------------------------------------------------
    # Default: SQLite file in ./instance. Override with a PostgreSQL URL,
    # e.g. postgres://user:pass@host/dbname (auto-normalized for psycopg v3).
    SQLALCHEMY_DATABASE_URI = normalize_database_url(
        os.getenv("DATABASE_URL"),
        f"sqlite:///{BASE_DIR / 'instance' / 'portal.db'}",
    )
    SQLALCHEMY_TRACK_MODIFICATIONS = False
    # Connection pool health checks prevent stale PostgreSQL socket errors
    # after cloud DB maintenance or idle periods on Render.
    SQLALCHEMY_ENGINE_OPTIONS = {"pool_pre_ping": True}

    # Trust X-Forwarded-For / X-Forwarded-Proto when running behind Render's
    # TLS load balancer (enabled automatically in ProductionConfig or when
    # Render injects RENDER=true).
    TRUST_PROXY_HEADERS = _env_bool("TRUST_PROXY_HEADERS", _env_bool("RENDER", False))

    # ------------------------------------------------------------------
    # Jumphost (non-secret metadata only)
    # ------------------------------------------------------------------
    # Which provider implementation to load. "ssh" = current paramiko
    # jumphost. Later: "oauth" once the OAuth service replaces it.
    JUMPHOST_PROVIDER = os.getenv("JUMPHOST_PROVIDER", "ssh")
    JUMPHOST_ADDR = os.getenv("JUMPHOST_ADDR", "jumphost.wlink.com.np")
    JUMPHOST_PORT = _env_int("JUMPHOST_PORT", 3128)
    # Optional path to a private key; if empty, password/agent is used.
    JUMPHOST_KEY_FILE = os.getenv("JUMPHOST_KEY_FILE", "")
    # Verify jumphost host key against this known_hosts file (recommended).
    SSH_KNOWN_HOSTS = os.getenv("SSH_KNOWN_HOSTS", "")

    # ------------------------------------------------------------------
    # Juniper device defaults
    # ------------------------------------------------------------------
    JUNIPER_PORT = _env_int("JUNIPER_PORT", 22)
    SSH_CONNECT_TIMEOUT = _env_int("SSH_CONNECT_TIMEOUT", 15)   # seconds
    SSH_COMMAND_TIMEOUT = _env_int("SSH_COMMAND_TIMEOUT", 60)   # seconds

    # ------------------------------------------------------------------
    # Google Sheets (initial defaults; Admin Panel overrides at runtime
    # by storing the sheet ID / tab name in the database)
    # ------------------------------------------------------------------
    GSHEET_CREDENTIALS_FILE = str(
        BASE_DIR / os.getenv("GSHEET_CREDENTIALS_FILE", "service_account.json")
    )
    # Cloud-friendly alternative to a file on disk: raw JSON string of the
    # Google Service Account key set in Render's environment variables.
    GSHEET_CREDENTIALS_JSON = os.getenv("GSHEET_CREDENTIALS_JSON", "")
    GSHEET_SPREADSHEET_ID = os.getenv("GSHEET_SPREADSHEET_NAME", "")
    GSHEET_WORKSHEET_NAME = os.getenv("GSHEET_WORKSHEET_NAME", "BNG_Error_Log")
    # Optional alternative publisher (Apps Script web app) - see
    # google_apps_script_bridge.gs
    GOOGLE_APPS_SCRIPT_WEBHOOK_URL = os.getenv("GOOGLE_APPS_SCRIPT_WEBHOOK_URL", "")
    GOOGLE_APPS_SCRIPT_WEBHOOK_TOKEN = os.getenv("GOOGLE_APPS_SCRIPT_WEBHOOK_TOKEN", "")

    # ------------------------------------------------------------------
    # Bootstrap admin (created on first run only if no admin exists).
    # Password is hashed immediately; remove it from .env afterwards.
    # ------------------------------------------------------------------
    ADMIN_BOOTSTRAP_USER = os.getenv("ADMIN_BOOTSTRAP_USER", "admin")
    ADMIN_BOOTSTRAP_PASSWORD = os.getenv("ADMIN_BOOTSTRAP_PASSWORD", "")


class DevelopmentConfig(Config):
    """Local development: debug on, verbose errors."""
    DEBUG = True


class ProductionConfig(Config):
    """Production: debug off, secure cookies and proxy headers behind HTTPS."""
    DEBUG = False
    SESSION_COOKIE_SECURE = True
    TRUST_PROXY_HEADERS = True


class TestingConfig(Config):
    """Pytest: in-memory DB, CSRF off so test clients can POST freely."""
    TESTING = True
    SQLALCHEMY_DATABASE_URI = "sqlite:///:memory:"
    WTF_CSRF_ENABLED = False


# Lookup used by the app factory: create_app(os.getenv("FLASK_ENV", "development"))
CONFIG_MAP = {
    "development": DevelopmentConfig,
    "production": ProductionConfig,
    "testing": TestingConfig,
}
