"""
app/portal/forms.py
===================

Flask-WTF form used by operators to trigger an on-demand Juniper interface
error extraction through their jumphost.

Credential design
-----------------
* `jumphost_password` and `device_password` are optional because an operator
  may authenticate using an SSH private key (`JUMPHOST_KEY_FILE`) or a local
  SSH agent (`use_agent=True`).
* WTForms `PasswordField` never renders submitted values back into HTML, and
  the route handler converts them into `collector.jumphost_provider.Credentials`
  objects that are wiped immediately after the SSH session closes.
"""

from __future__ import annotations

from flask_wtf import FlaskForm
from wtforms import BooleanField, PasswordField, StringField, SubmitField
from wtforms.validators import DataRequired, Length, Optional


class DeviceQueryForm(FlaskForm):
    """
    Portal form for querying a Juniper device over SSH via the user's jumphost.
    """

    device_name = StringField(
        "Juniper Device (Hostname or IP)",
        validators=[DataRequired(), Length(min=2, max=126)],
    )
    jumphost_username = StringField(
        "Jumphost Username",
        validators=[DataRequired(), Length(min=1, max=80)],
    )
    jumphost_password = PasswordField(
        "Jumphost / TACACS Password (leave blank for SSH key / agent)",
        validators=[Optional(), Length(max=256)],
    )
    device_username = StringField(
        "Router Username (optional - blank reuses jumphost user)",
        validators=[Optional(), Length(max=80)],
    )
    device_password = PasswordField(
        "Router Password (optional - blank reuses jumphost password)",
        validators=[Optional(), Length(max=256)],
    )
    only_interfaces = StringField(
        "Interface Filter (optional, comma-separated, e.g. ae21,et-0/0/0)",
        validators=[Optional(), Length(max=500)],
    )
    bulk_mode = BooleanField(
        "Bulk command mode (single 'show interfaces extensive' call)"
    )
    demo_mode = BooleanField(
        "Demo / Sample mode (offline test without SSH)"
    )
    submit = SubmitField("Extract Interface Errors")
