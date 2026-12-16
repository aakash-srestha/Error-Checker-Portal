"""
app/auth/routes.py
==================

Authentication blueprint (`/auth/login`, `/auth/logout`, `/auth/account`).

Security behaviors
------------------
* Open-redirect prevention: `_safe_next_url()` inspects `?next=` and rejects
  any URL containing an external scheme or hostname.
* Generic error message on login failure ("Invalid username or password") so
  usernames cannot be enumerated.
* Failed and successful logins are written to `AuditLog` with the username and
  client IP only (never passwords).
"""

from __future__ import annotations

from collections import defaultdict
import time
from typing import Dict, List
from urllib.parse import urlsplit

from flask import Blueprint, flash, redirect, render_template, request, url_for
from flask_login import current_user, login_required, login_user, logout_user

from app.auth.forms import AccountForm, LoginForm
from app.extensions import db
from app.models import User, audit, utcnow

bp = Blueprint("auth", __name__, url_prefix="/auth")

# Sliding-window brute-force login limiter: max 5 failures per 60s per client IP.
_LOGIN_WINDOW_SEC = 60.0
_LOGIN_MAX_FAILURES = 5
_failed_logins: Dict[str, List[float]] = defaultdict(list)


def _is_login_rate_limited(client_ip: str) -> bool:
    """Prune expired timestamps and return True if `client_ip` exceeded limit."""
    now = time.monotonic()
    recent = [t for t in _failed_logins[client_ip] if now - t < _LOGIN_WINDOW_SEC]
    _failed_logins[client_ip] = recent
    return len(recent) >= _LOGIN_MAX_FAILURES


def _record_login_failure(client_ip: str) -> None:
    """Record a failed login timestamp for `client_ip`."""
    _failed_logins[client_ip].append(time.monotonic())


def _safe_next_url(fallback_endpoint: str = "portal.index") -> str:
    r"""
    Validate the `?next=` query parameter to prevent open-redirect attacks,
    including browser backslash normalization bypasses (`/\evil.com`).

    Only relative paths without a scheme, netloc, leading `//`, or `\\`
    are honored; anything else falls back to the portal home page.
    """
    target = request.args.get("next", "")
    if target and "\\" not in target and not target.startswith("//"):
        parsed = urlsplit(target)
        if not parsed.scheme and not parsed.netloc and target.startswith("/"):
            return target
    return url_for(fallback_endpoint)


@bp.route("/login", methods=["GET", "POST"])
def login():
    """
    Render and process the portal sign-in form.

    Active users have `last_login` updated and an audit log entry written on
    success. Disabled users (`active=False`) are rejected identically to bad
    passwords.
    """
    if current_user.is_authenticated:
        return redirect(url_for("portal.index"))

    form = LoginForm()
    if form.validate_on_submit():
        client_ip = request.remote_addr or "unknown"
        if _is_login_rate_limited(client_ip):
            audit(None, "auth.rate_limited", f"ip={client_ip}")
            db.session.commit()
            flash("Too many failed login attempts. Please wait 60 seconds.", "danger")
            return render_template("auth/login.html", form=form), 429

        username = form.username.data.strip()
        user = User.query.filter_by(username=username).first()

        if user is not None and user.is_active and user.check_password(form.password.data):
            _failed_logins.pop(client_ip, None)
            login_user(user, remember=bool(form.remember.data))
            user.last_login = utcnow()
            audit(user, "auth.login", f"ip={client_ip}")
            db.session.commit()
            return redirect(_safe_next_url())

        # Log failure without ever recording the submitted password.
        _record_login_failure(client_ip)
        audit(
            user if user else None,
            "auth.login_failed",
            f"username={username} ip={client_ip}",
        )
        db.session.commit()
        flash("Invalid username or password.", "danger")

    return render_template("auth/login.html", form=form)


@bp.post("/logout")
@login_required
def logout():
    """
    Terminate the user's portal session via POST (CSRF-protected so malicious
    third-party pages cannot force-logout an operator).
    """
    audit(current_user, "auth.logout", f"ip={request.remote_addr}")
    db.session.commit()
    logout_user()
    flash("You have been signed out.", "info")
    return redirect(url_for("auth.login"))


@bp.route("/account", methods=["GET", "POST"])
@login_required
def account():
    """
    Allow the logged-in user to configure their default jumphost username and
    optionally change their portal login password.
    """
    form = AccountForm()
    if request.method == "GET":
        form.jumphost_username.data = current_user.jumphost_username or ""

    if form.validate_on_submit():
        current_user.jumphost_username = (form.jumphost_username.data or "").strip() or None

        if form.new_password.data:
            if not form.current_password.data or not current_user.check_password(
                form.current_password.data
            ):
                flash("Current password is incorrect.", "danger")
                return render_template("auth/account.html", form=form)
            current_user.set_password(form.new_password.data)
            audit(current_user, "auth.password_changed", "")

        audit(current_user, "auth.account_updated", "")
        db.session.commit()
        flash("Account settings updated.", "success")
        return redirect(url_for("auth.account"))

    return render_template("auth/account.html", form=form)
