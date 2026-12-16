"""
app/auth/__init__.py
====================

Authentication and authorization helpers shared across blueprints.

Exports `admin_required`, the decorator that enforces Admin-only access on
every route in the separate Admin Panel (`app/admin/routes.py`).
"""

from __future__ import annotations

from functools import wraps
from typing import Callable

from flask import abort, redirect, request, url_for
from flask_login import current_user

from app.extensions import db
from app.models import audit


def admin_required(view_func: Callable) -> Callable:
    """
    Route decorator enforcing that the caller is both logged in AND flagged as
    an administrator (`User.is_admin == True`).

    Use case:
        Applied to Admin Panel views (or registered inside `bp.before_request`
        on the admin blueprint) so non-admin portal operators receive HTTP 403
        Forbidden and the attempt is recorded in `AuditLog`.
    """

    @wraps(view_func)
    def wrapped(*args, **kwargs):
        if not current_user.is_authenticated:
            return redirect(url_for("auth.login", next=request.full_path))
        if not current_user.is_admin:
            audit(current_user, "admin.denied", f"path={request.path}")
            db.session.commit()
            abort(403)
        return view_func(*args, **kwargs)

    return wrapped
