"""
app/auth/forms.py
=================

WTForms definitions for portal authentication and account self-service.

Why Flask-WTF is used here
--------------------------
Every POST form automatically validates a per-session CSRF token, preventing
cross-site request forgery against login, password changes, and Admin Panel
updates. Password fields use `PasswordInput(hide_value=True)` so values are
never echoed back in re-rendered HTML on validation failure.
"""

from __future__ import annotations

from flask_wtf import FlaskForm
from wtforms import BooleanField, PasswordField, StringField, SubmitField
from wtforms.validators import DataRequired, EqualTo, Length, Optional


class LoginForm(FlaskForm):
    """
    Portal login form.

    Authenticates the user into the Flask web portal itself (distinct from the
    per-request SSH jumphost credentials entered when querying a device).
    """

    username = StringField(
        "Username",
        validators=[DataRequired(), Length(min=2, max=80)],
    )
    password = PasswordField(
        "Password",
        validators=[DataRequired(), Length(min=1, max=256)],
    )
    remember = BooleanField("Keep me signed in on this workstation")
    submit = SubmitField("Sign In")


class AccountForm(FlaskForm):
    """
    Self-service profile form allowing an authenticated engineer to:
      1. Save their default jumphost username (e.g. `aakash.shrestha1`) so it
         pre-populates the device query form without storing any SSH password.
      2. Optionally rotate their portal login password after verifying their
         current password.
    """

    jumphost_username = StringField(
        "Default Jumphost Username",
        validators=[Optional(), Length(max=80)],
    )
    current_password = PasswordField(
        "Current Portal Password (required to change password)",
        validators=[Optional(), Length(max=256)],
    )
    new_password = PasswordField(
        "New Portal Password (min 10 characters)",
        validators=[Optional(), Length(min=10, max=256)],
    )
    confirm_password = PasswordField(
        "Confirm New Portal Password",
        validators=[
            Optional(),
            EqualTo("new_password", message="New passwords must match."),
        ],
    )
    submit = SubmitField("Save Account Settings")
