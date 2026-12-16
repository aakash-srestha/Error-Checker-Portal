"""
app/__init__.py
===============

Application factory.

Use case
--------
`create_app("development")` builds a fully configured Flask app:
    1. loads config.py (selected by name or FLASK_ENV)
    2. binds extensions (SQLAlchemy, Flask-Login, CSRF)
    3. registers blueprints (auth, portal, admin)
    4. creates tables and seeds default settings on first run
    5. registers CLI commands (`flask create-admin`, `flask seed`)

The factory pattern lets tests create isolated apps with TestingConfig.
"""

from __future__ import annotations

import getpass
import logging
import os
from pathlib import Path

import click
from flask import Flask
from sqlalchemy.exc import IntegrityError
from werkzeug.middleware.proxy_fix import ProxyFix

from app.extensions import csrf, db, login_manager
from config import CONFIG_MAP


def create_app(config_name: str | None = None) -> Flask:
    """Build and return the Flask application."""
    config_name = config_name or os.getenv("FLASK_ENV", "development")
    app = Flask(__name__, instance_relative_config=True)
    app.config.from_object(CONFIG_MAP.get(config_name, CONFIG_MAP["development"]))

    # Ensure ./instance exists for the SQLite file.
    Path(app.instance_path).mkdir(parents=True, exist_ok=True)

    _ensure_secret_key(app)
    app.config.setdefault("REMEMBER_COOKIE_HTTPONLY", True)
    app.config.setdefault("REMEMBER_COOKIE_SAMESITE", "Lax")
    app.config["REMEMBER_COOKIE_SECURE"] = app.config.get("SESSION_COOKIE_SECURE", False)

    if app.config.get("TRUST_PROXY_HEADERS"):
        # Honor X-Forwarded-For and X-Forwarded-Proto from Render's reverse
        # proxy so rate limiting and HTTPS redirects see real client IPs/schemes.
        app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)  # type: ignore[assignment]

    _configure_logging(app)

    @app.after_request
    def _security_headers(resp):
        """Basic hardening: no framing (clickjacking), no MIME sniffing, strict CSP."""
        resp.headers.setdefault("X-Frame-Options", "DENY")
        resp.headers.setdefault("X-Content-Type-Options", "nosniff")
        resp.headers.setdefault("Referrer-Policy", "same-origin")
        resp.headers.setdefault(
            "Content-Security-Policy",
            "default-src 'self'; style-src 'self' 'unsafe-inline'; script-src 'self'; frame-ancestors 'none'",
        )
        return resp

    db.init_app(app)
    csrf.init_app(app)
    login_manager.init_app(app)

    from app import models  # noqa: F401  (register models with SQLAlchemy)

    @login_manager.user_loader
    def load_user(user_id: str):
        """Flask-Login: reload the user object from the session id."""
        return db.session.get(models.User, int(user_id))

    _register_blueprints(app)
    _register_cli(app)

    with app.app_context():
        db.create_all()
        try:
            seed_defaults(app)
        except IntegrityError:
            # Guard against concurrent Gunicorn worker startup race conditions.
            db.session.rollback()
        # Dispose any bootstrap DB connections so Gunicorn --preload never
        # shares a parent PostgreSQL socket across forked workers.
        if not app.config.get("TESTING"):
            db.engine.dispose()

    return app


def _ensure_secret_key(app: Flask) -> None:
    """
    Use FLASK_SECRET_KEY if set; otherwise persist a random key in
    instance/secret_key (owner-only file) so sessions and CSRF tokens survive
    restarts. A per-start random key logged users out and caused
    "CSRF session token is missing" errors after every restart.
    """
    if os.getenv("FLASK_SECRET_KEY") or app.config.get("TESTING"):
        return
    key_file = Path(app.instance_path) / "secret_key"
    if not key_file.exists():
        import secrets
        key_file.write_text(secrets.token_hex(32), encoding="utf-8")
    app.config["SECRET_KEY"] = key_file.read_text(encoding="utf-8").strip()


def _configure_logging(app: Flask) -> None:
    """
    Plain-text logging to stderr. Secrets are never passed to loggers by
    design (see Credentials.__repr__), so no redaction filter is needed here.
    """
    level = logging.DEBUG if app.debug else logging.INFO
    logging.basicConfig(
        level=level,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    # Paramiko is very chatty at DEBUG; keep it at WARNING.
    logging.getLogger("paramiko").setLevel(logging.WARNING)


def _register_blueprints(app: Flask) -> None:
    """
    Attach feature blueprints. Each is imported lazily so the app still
    starts while blueprints are being built step by step.
    """
    import importlib

    for module_path, attr in (
        ("app.auth.routes", "bp"),
        ("app.portal.routes", "bp"),
        ("app.admin.routes", "bp"),
    ):
        try:
            module = importlib.import_module(module_path)
        except ModuleNotFoundError as exc:
            if exc.name and exc.name.startswith(module_path.rsplit(".", 1)[0]):
                app.logger.warning("Blueprint %s not available yet", module_path)
                continue
            raise
        app.register_blueprint(getattr(module, attr))

    @app.get("/healthz")
    def healthz():
        """Liveness probe for load balancers / monitoring."""
        return {"status": "ok"}


def seed_defaults(app: Flask) -> None:
    """
    Insert default settings ONLY where missing (idempotent).

    * ColumnConfig      <- normalizer.all_columns() (all visible, default order)
    * ThresholdSetting  <- normalizer.DEFAULT_THRESHOLDS
    * SheetTarget       <- values from .env
    * Admin user        <- ADMIN_BOOTSTRAP_USER/PASSWORD, only if no admin exists

    New counters added to FIELD_GROUPS later are appended automatically
    (hidden by default so the portal layout does not change unexpectedly).
    """
    from app.models import ColumnConfig, SheetTarget, ThresholdSetting, User
    from collector.normalizer import DEFAULT_THRESHOLDS, all_columns

    existing = {c.key for c in ColumnConfig.query.all()}
    first_seed = not existing
    for pos, col in enumerate(all_columns()):
        if col["key"] not in existing:
            db.session.add(ColumnConfig(
                key=col["key"], label=col["label"], group=col["group"],
                position=pos * 10, visible=first_seed,
            ))

    if ThresholdSetting.query.count() == 0:
        for rule in DEFAULT_THRESHOLDS:
            db.session.add(ThresholdSetting(
                key=rule.key, warn=rule.warn, alert=rule.alert, enabled=rule.enabled))

    if db.session.get(SheetTarget, 1) is None:
        db.session.add(SheetTarget(
            id=1,
            spreadsheet_id=app.config.get("GSHEET_SPREADSHEET_ID", ""),
            worksheet_name=app.config.get("GSHEET_WORKSHEET_NAME", "BNG_Error_Log"),
            publisher="webhook" if app.config.get("GOOGLE_APPS_SCRIPT_WEBHOOK_URL") else "gspread",
        ))

    if not User.query.filter_by(is_admin=True).first():
        pwd = app.config.get("ADMIN_BOOTSTRAP_PASSWORD")
        if pwd:
            admin = User(username=app.config["ADMIN_BOOTSTRAP_USER"], is_admin=True)
            admin.set_password(pwd)
            db.session.add(admin)
            app.logger.warning(
                "Bootstrap admin '%s' created - remove ADMIN_BOOTSTRAP_PASSWORD from .env",
                admin.username)
        else:
            app.logger.warning("No admin user exists. Run: flask --app run create-admin")

    db.session.commit()


def _register_cli(app: Flask) -> None:
    """Management commands available via `flask --app run <command>`."""

    @app.cli.command("create-admin")
    @click.argument("username")
    def create_admin(username: str) -> None:
        """Create (or promote) an admin user; password is prompted, never echoed."""
        from app.models import User

        pwd = getpass.getpass("Password: ")
        if len(pwd) < 10 or pwd != getpass.getpass("Repeat: "):
            raise click.ClickException("Passwords must match and be at least 10 characters")
        user = User.query.filter_by(username=username).first() or User(username=username)
        user.is_admin = True
        user.set_password(pwd)
        db.session.add(user)
        db.session.commit()
        click.echo(f"Admin '{username}' saved.")

    @app.cli.command("seed")
    def seed() -> None:
        """Re-run idempotent default seeding (adds new columns/thresholds)."""
        seed_defaults(app)
        click.echo("Defaults ensured.")
